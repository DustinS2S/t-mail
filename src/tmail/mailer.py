"""MIME message builder (threading, inline images, globs, auto-zip) and SMTP/XOAUTH2 engine."""

from __future__ import annotations

import glob
import html
import io
import mimetypes
import smtplib
import ssl
import zipfile
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

from tmail import __version__
from tmail.config import AccountConfig, get_config_dir, get_termux_ca_bundle, resolve_password
from tmail.markdown_lite import html_to_plain, markdown_to_html
from tmail.oauth import OAuthError, build_xoauth2_b64, get_valid_access_token
from tmail.ui import bold, cyan, dim, format_size

DEFAULT_MAX_ATTACHMENT_BYTES = 25 * 1024 * 1024  # 25 MB


class MailError(Exception):
    """Raised when building or sending an email fails."""


@dataclass(frozen=True)
class AttachmentInfo:
    path: Optional[Path]
    filename: str
    size: int
    mime_type: str
    data: Optional[bytes] = None  # Used for in-memory zip archives or forwarded attachments


def _zip_paths_in_memory(paths: Sequence[Path], archive_name: str = "attachments.zip") -> AttachmentInfo:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for p in paths:
            if p.is_dir():
                base = p.parent
                for child in sorted(p.rglob("*")):
                    if child.is_file():
                        zf.write(child, arcname=str(child.relative_to(base)))
            elif p.is_file():
                zf.write(p, arcname=p.name)
    raw = buf.getvalue()
    name = archive_name if archive_name.lower().endswith(".zip") else f"{archive_name}.zip"
    return AttachmentInfo(
        path=None,
        filename=name,
        size=len(raw),
        mime_type="application/zip",
        data=raw,
    )


def _expand_attachment_inputs(raw_paths: Sequence[str]) -> List[Path]:
    """Expand user ~ paths and cross-platform globs (e.g. '*.pdf' on Windows)."""
    expanded: List[Path] = []
    for raw in raw_paths:
        candidate = str(Path(raw).expanduser())
        if any(ch in candidate for ch in ("*", "?", "[")):
            matches = sorted(glob.glob(candidate, recursive=True))
            if not matches:
                raise MailError(f"Attachment pattern matched no files: {raw}")
            for m in matches:
                p = Path(m)
                if p.is_file():
                    expanded.append(p)
        else:
            p = Path(candidate)
            if not p.exists():
                raise MailError(f"Attachment not found: {raw}")
            expanded.append(p)
    return expanded


def inspect_attachments(
    paths: Sequence[str],
    *,
    max_total_bytes: Optional[int] = DEFAULT_MAX_ATTACHMENT_BYTES,
    zip_name: Optional[str] = None,
    extra_attachments: Optional[Sequence[Tuple[str, bytes]]] = None,
) -> List[AttachmentInfo]:
    """Validate attachments, expand globs, zip directories/bundles if requested, and enforce size cap."""
    infos: List[AttachmentInfo] = []
    resolved_paths = _expand_attachment_inputs(paths)

    if zip_name is not None and resolved_paths:
        infos.append(_zip_paths_in_memory(resolved_paths, archive_name=zip_name or "attachments.zip"))
    else:
        for p in resolved_paths:
            if p.is_dir():
                infos.append(_zip_paths_in_memory([p], archive_name=f"{p.name}.zip"))
                continue
            if not p.is_file():
                raise MailError(f"Attachment is not a regular file: {p}")
            size = p.stat().st_size
            ctype, encoding = mimetypes.guess_type(str(p))
            if ctype is None or encoding is not None:
                ctype = "application/octet-stream"
            infos.append(
                AttachmentInfo(
                    path=p.resolve(),
                    filename=p.name,
                    size=size,
                    mime_type=ctype,
                )
            )

    for fname, raw_bytes in (extra_attachments or ()):
        ctype, encoding = mimetypes.guess_type(fname)
        if ctype is None or encoding is not None:
            ctype = "application/octet-stream"
        infos.append(
            AttachmentInfo(
                path=None,
                filename=Path(fname).name or "attachment.bin",
                size=len(raw_bytes),
                mime_type=ctype,
                data=raw_bytes,
            )
        )

    total_bytes = sum(i.size for i in infos)
    if max_total_bytes is not None and total_bytes > max_total_bytes:
        raise MailError(
            f"Total attachment size ({format_size(total_bytes)}) exceeds limit "
            f"({format_size(max_total_bytes)}). Pass --max-size-mb to override."
        )
    return infos


def build_message(
    *,
    from_addr: str,
    to: Sequence[str],
    subject: str,
    body: str,
    cc: Optional[Sequence[str]] = None,
    reply_to: str = "",
    in_reply_to: str = "",
    references: str = "",
    content_type: str = "plain",  # "plain" | "markdown" | "html"
    signature: str = "",
    attachments: Optional[Sequence[str]] = None,
    inline_images: Optional[Sequence[str]] = None,
    zip_attachments: Optional[str] = None,
    extra_attachments: Optional[Sequence[Tuple[str, bytes]]] = None,
    max_attachment_bytes: Optional[int] = DEFAULT_MAX_ATTACHMENT_BYTES,
) -> Tuple[EmailMessage, List[AttachmentInfo]]:
    """Construct a standards-compliant EmailMessage with threading, HTML/Markdown, CID images & attachments."""
    if not to:
        raise MailError("At least one recipient (--to) is required.")

    attachment_infos = inspect_attachments(
        attachments or [],
        max_total_bytes=max_attachment_bytes,
        zip_name=zip_attachments,
        extra_attachments=extra_attachments,
    )

    inline_paths: List[Path] = []
    for raw_img in (inline_images or ()):
        img_p = Path(raw_img).expanduser()
        if not img_p.is_file():
            raise MailError(f"Inline image not found: {raw_img}")
        inline_paths.append(img_p.resolve())

    msg = EmailMessage()
    msg["From"] = from_addr
    msg["To"] = ", ".join(to)
    if cc:
        msg["Cc"] = ", ".join(cc)
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid()
    msg["User-Agent"] = f"t-mail/{__version__}"
    if reply_to:
        msg["Reply-To"] = reply_to
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
    if references:
        msg["References"] = references

    full_body = body
    if signature.strip():
        if content_type == "html":
            sig_html = signature.strip().replace("\n", "<br>")
            full_body = f'{body}\n<br><p style="color:#666;">-- <br>{sig_html}</p>'
        else:
            sep = "\n\n-- \n" if body.strip() else "-- \n"
            full_body = f"{body.rstrip()}{sep}{signature.strip()}\n"

    html_part = None
    if content_type == "markdown":
        msg.set_content(full_body)
        msg.add_alternative(markdown_to_html(full_body), subtype="html")
        html_part = msg.get_body(preferencelist=("html",))
    elif content_type == "html":
        plain_fallback = html_to_plain(full_body)
        msg.set_content(plain_fallback or "(HTML email)")
        msg.add_alternative(full_body, subtype="html")
        html_part = msg.get_body(preferencelist=("html",))
    else:
        if inline_paths:
            # Upgrade to multipart HTML so inline CID images render cleanly
            msg.set_content(full_body)
            img_tags = "\n".join(
                f'<p><img src="cid:{html.escape(p.name, quote=True)}" '
                f'alt="{html.escape(p.name, quote=True)}"></p>'
                for p in inline_paths
            )
            msg.add_alternative(f"{markdown_to_html(full_body)}\n{img_tags}", subtype="html")
            html_part = msg.get_body(preferencelist=("html",))
        else:
            msg.set_content(full_body)

    if inline_paths and html_part is not None:
        for img_p in inline_paths:
            ctype, _ = mimetypes.guess_type(str(img_p))
            maintype, subtype = (ctype or "image/png").split("/", 1)
            html_part.add_related(
                img_p.read_bytes(),
                maintype=maintype,
                subtype=subtype,
                cid=f"<{img_p.name}>",
                filename=img_p.name,
            )

    for item in attachment_infos:
        maintype, subtype = item.mime_type.split("/", 1)
        data = item.data if item.data is not None else item.path.read_bytes()  # type: ignore[union-attr]
        msg.add_attachment(
            data,
            maintype=maintype,
            subtype=subtype,
            filename=item.filename,
        )

    return msg, attachment_infos


def create_ssl_context() -> ssl.SSLContext:
    """Create a hardened SSL context with Termux CA bundle fallback."""
    ctx = ssl.create_default_context()
    termux_bundle = get_termux_ca_bundle()
    if termux_bundle is not None:
        stats = ctx.cert_store_stats()
        if stats.get("x509_ca", 0) == 0:
            ctx.load_verify_locations(cafile=str(termux_bundle))
    return ctx


def _safe_quit(server) -> None:
    """Best-effort SMTP quit/close without masking prior errors."""
    try:
        server.quit()
    except (smtplib.SMTPException, OSError):
        try:
            server.close()
        except OSError:
            pass


def _open_smtp(account: AccountConfig, password: Optional[str] = None, allow_prompt: bool = True):
    """Resolve credentials first, then connect, negotiate TLS, and authenticate (password or XOAUTH2)."""
    sec = account.security.lower()
    if sec not in ("ssl", "starttls", "none"):
        raise MailError(f"Unsupported security mode '{account.security}'. Use ssl, starttls, or none.")

    username = account.effective_username()
    is_oauth = account.password_mode.lower() == "oauth2" and password is None
    secret: Optional[str] = None

    if username and account.password_mode != "none":
        if is_oauth:
            try:
                secret = get_valid_access_token(
                    account.secret_key(),
                    get_config_dir(),
                    allow_prompt=allow_prompt,
                )
            except OAuthError as exc:
                raise MailError(str(exc)) from exc
        else:
            secret = password if password is not None else resolve_password(account, allow_prompt=allow_prompt)

    ctx = create_ssl_context() if sec in ("ssl", "starttls") else None
    try:
        if sec == "ssl":
            server = smtplib.SMTP_SSL(
                account.smtp_host,
                account.smtp_port,
                timeout=account.timeout,
                context=ctx,
            )
            server.ehlo()
        else:
            server = smtplib.SMTP(
                account.smtp_host,
                account.smtp_port,
                timeout=account.timeout,
            )
            server.ehlo()
            if sec == "starttls":
                server.starttls(context=ctx)
                server.ehlo()
    except (OSError, smtplib.SMTPException) as exc:
        raise MailError(
            f"Could not connect to {account.smtp_host}:{account.smtp_port} ({sec}): {exc}"
        ) from exc

    if username and account.password_mode != "none" and secret is not None:
        try:
            if is_oauth:
                code, resp = server.docmd("AUTH", f"XOAUTH2 {build_xoauth2_b64(username, secret)}")
                if code != 235:
                    detail = resp.decode("utf-8", errors="replace") if isinstance(resp, bytes) else str(resp)
                    raise smtplib.SMTPAuthenticationError(code, detail)
            else:
                server.login(username, secret)
        except smtplib.SMTPAuthenticationError as exc:
            _safe_quit(server)
            hint = ""
            if is_oauth:
                hint = " Run `tmail oauth login` to refresh OAuth2 authorization."
            elif "gmail" in account.smtp_host.lower():
                hint = " Gmail requires a 16-character App Password (with 2-Step Verification enabled)."
            raise MailError(
                f"SMTP authentication failed for {username} on {account.smtp_host}. "
                f"Check your credentials.{hint} ({exc.smtp_code})"
            ) from exc
        except smtplib.SMTPServerDisconnected as exc:
            _safe_quit(server)
            raise MailError(
                f"SMTP server {account.smtp_host} disconnected unexpectedly during login: {exc}"
            ) from exc
        except (smtplib.SMTPException, OSError) as exc:
            _safe_quit(server)
            raise MailError(f"SMTP login error: {exc}") from exc

    return server


def send_email(
    *,
    account: AccountConfig,
    message: EmailMessage,
    envelope_recipients: Sequence[str],
    password: Optional[str] = None,
    allow_prompt: bool = True,
) -> None:
    """Send an EmailMessage through the configured SMTP server."""
    if not envelope_recipients:
        raise MailError("No envelope recipients specified.")

    server = _open_smtp(account, password=password, allow_prompt=allow_prompt)
    try:
        server.send_message(
            message,
            from_addr=account.email,
            to_addrs=list(envelope_recipients),
        )
    except (smtplib.SMTPException, OSError) as exc:
        raise MailError(f"SMTP send failed: {exc}") from exc
    finally:
        _safe_quit(server)


def test_smtp_connection(
    account: AccountConfig,
    password: Optional[str] = None,
    allow_prompt: bool = True,
) -> str:
    """Verify SMTP connectivity, TLS negotiation, and authentication."""
    server = _open_smtp(account, password=password, allow_prompt=allow_prompt)
    try:
        code, resp = server.noop()
        detail = resp.decode("utf-8", errors="replace") if isinstance(resp, bytes) else str(resp)
        return f"SMTP {code} {detail}".strip()
    except (smtplib.SMTPException, OSError) as exc:
        raise MailError(f"SMTP NOOP failed: {exc}") from exc
    finally:
        _safe_quit(server)


def format_preview(
    *,
    account: AccountConfig,
    to: Sequence[str],
    cc: Sequence[str],
    bcc: Sequence[str],
    subject: str,
    body: str,
    content_type: str,
    attachments: Sequence[AttachmentInfo],
    signature: str = "",
) -> str:
    """Render a clean terminal preview of an outgoing message."""
    lines = [
        bold("─── Message Preview ─────────────────────────────"),
        f"{cyan('Account:')}  {account.name} ({account.smtp_host}:{account.smtp_port} [{account.security}])",
        f"{cyan('From:')}     {account.formatted_from()}",
        f"{cyan('To:')}       {', '.join(to)}",
    ]
    if cc:
        lines.append(f"{cyan('Cc:')}       {', '.join(cc)}")
    if bcc:
        lines.append(f"{cyan('Bcc:')}      {', '.join(bcc)} {dim('(hidden in headers)')}")
    lines.append(f"{cyan('Subject:')}  {subject}")
    lines.append(f"{cyan('Format:')}   {content_type}")
    if attachments:
        total = sum(a.size for a in attachments)
        att_list = ", ".join(f"{a.filename} ({format_size(a.size)}, {a.mime_type})" for a in attachments)
        lines.append(f"{cyan('Attach:')}   {att_list} [total {format_size(total)}]")
    lines.append(dim("─────────────────────────────────────────────────"))
    lines.append(body.rstrip() if body.strip() else dim("(empty body)"))
    if signature.strip():
        lines.append(dim("\n-- \n" + signature.strip()))
    lines.append(bold("─────────────────────────────────────────────────"))
    return "\n".join(lines)
