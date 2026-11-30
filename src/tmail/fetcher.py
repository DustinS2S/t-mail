"""Zero-dependency IMAP email fetcher and reader for t-mail."""

from __future__ import annotations

import email
import imaplib
import re
from dataclasses import asdict, dataclass, field
from email import policy
from email.message import Message
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from tmail.config import AccountConfig, resolve_password
from tmail.mailer import create_ssl_context
from tmail.markdown_lite import html_to_plain


class FetchError(Exception):
    """Raised when connecting to IMAP or fetching messages fails."""


@dataclass
class EmailSummary:
    uid: str
    sender: str
    subject: str
    date: str
    seen: bool = True
    size: int = 0
    to: str = ""
    cc: str = ""

    def to_dict(self) -> Dict[str, object]:
        return asdict(self)


@dataclass
class FetchedEmail:
    uid: str
    sender: str
    to: str
    cc: str
    subject: str
    date: str
    seen: bool = True
    body_text: str = ""
    body_html: str = ""
    attachments: List[str] = field(default_factory=list)
    _attachment_payloads: List[Tuple[str, bytes]] = field(default_factory=list, repr=False)

    def to_dict(self) -> Dict[str, object]:
        return {
            "uid": self.uid,
            "sender": self.sender,
            "to": self.to,
            "cc": self.cc,
            "subject": self.subject,
            "date": self.date,
            "seen": self.seen,
            "body_text": self.body_text,
            "attachments": list(self.attachments),
        }

    def save_attachments(self, output_dir: Path) -> List[Path]:
        """Write all message attachments safely into output_dir."""
        dest = output_dir.expanduser().resolve()
        dest.mkdir(parents=True, exist_ok=True)
        saved: List[Path] = []
        for idx, (filename, data) in enumerate(self._attachment_payloads, start=1):
            safe_name = Path(filename).name if filename else f"attachment-{idx}.bin"
            safe_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", safe_name) or f"attachment-{idx}.bin"
            target = dest / safe_name
            if target.exists():
                stem, suffix = target.stem, target.suffix
                counter = 1
                while target.exists():
                    target = dest / f"{stem}_{counter}{suffix}"
                    counter += 1
            target.write_bytes(data)
            saved.append(target)
        return saved


def _safe_logout(client) -> None:
    try:
        client.logout()
    except (imaplib.IMAP4.error, OSError):
        pass


def _quote_mailbox(folder: str) -> str:
    """Quote an IMAP mailbox name safely if it contains spaces or special characters."""
    cleaned = folder.strip()
    if cleaned.startswith('"') and cleaned.endswith('"'):
        return cleaned
    if any(ch in cleaned for ch in (" ", "[", "]", "(", ")", "{", "}", "%", "*")):
        escaped = cleaned.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return cleaned


def _format_date(raw_date: str) -> str:
    if not raw_date:
        return ""
    try:
        dt = parsedate_to_datetime(raw_date)
        if dt.tzinfo is not None:
            dt = dt.astimezone()
        return dt.strftime("%Y-%m-%d %H:%M")
    except Exception:
        return raw_date[:16]


def _clean_header(value: object) -> str:
    if value is None:
        return ""
    return " ".join(str(value).replace("\r", " ").replace("\n", " ").split())


def _open_imap(
    account: AccountConfig,
    password: Optional[str] = None,
    allow_prompt: bool = True,
):
    """Resolve credentials first, then connect to IMAP over SSL/STARTTLS and login."""
    imap_host, imap_port, imap_sec = account.effective_imap()
    if not imap_host:
        raise FetchError(
            f"No IMAP host configured for account '{account.name}'. "
            "Re-run `tmail init` or add `imap_host` to config.json."
        )
    sec = imap_sec.lower()
    if sec not in ("ssl", "starttls", "none"):
        raise FetchError(f"Unsupported IMAP security mode '{imap_sec}'. Use ssl, starttls, or none.")

    username = account.effective_username()
    secret = password if password is not None else resolve_password(account, allow_prompt=allow_prompt)

    ctx = create_ssl_context() if sec in ("ssl", "starttls") else None
    try:
        if sec == "ssl":
            client = imaplib.IMAP4_SSL(imap_host, imap_port, ssl_context=ctx, timeout=account.timeout)
        else:
            client = imaplib.IMAP4(imap_host, imap_port, timeout=account.timeout)
            if sec == "starttls":
                client.starttls(ssl_context=ctx)
    except (OSError, imaplib.IMAP4.error) as exc:
        raise FetchError(f"Could not connect to IMAP {imap_host}:{imap_port} ({sec}): {exc}") from exc

    try:
        client.login(username, secret)
    except imaplib.IMAP4.error as exc:
        _safe_logout(client)
        hint = ""
        if "gmail" in imap_host.lower():
            hint = " Ensure IMAP is enabled and you are using a 16-character Google App Password."
        raise FetchError(f"IMAP login failed for {username} on {imap_host}.{hint}") from exc
    except OSError as exc:
        _safe_logout(client)
        raise FetchError(f"IMAP connection error during login: {exc}") from exc

    return client


def _parse_uid_flags_size(meta_bytes: bytes) -> Tuple[str, bool, int]:
    meta = meta_bytes.decode("utf-8", errors="replace")
    uid_match = re.search(r"UID\s+(\d+)", meta)
    uid = uid_match.group(1) if uid_match else ""
    flags_match = re.search(r"FLAGS\s+\(([^)]*)\)", meta)
    flags = flags_match.group(1) if flags_match else ""
    seen = "\\Seen" in flags
    size_match = re.search(r"RFC822\.SIZE\s+(\d+)", meta)
    size = int(size_match.group(1)) if size_match else 0
    return uid, seen, size


def _build_search_criteria(
    *,
    unread: bool = False,
    from_filter: str = "",
    search_query: str = "",
) -> List[str]:
    criteria: List[str] = []
    if unread:
        criteria.append("UNSEEN")
    if from_filter:
        escaped = from_filter.replace('"', '\\"')
        criteria.extend(["FROM", f'"{escaped}"'])
    if search_query:
        escaped = search_query.replace('"', '\\"')
        criteria.extend(["TEXT", f'"{escaped}"'])
    if not criteria:
        criteria.append("ALL")
    return criteria


def list_folders(
    account: AccountConfig,
    password: Optional[str] = None,
    allow_prompt: bool = True,
) -> List[str]:
    """List available IMAP mailboxes/folders."""
    client = _open_imap(account, password=password, allow_prompt=allow_prompt)
    try:
        status, data = client.list()
        if status != "OK" or not data:
            return []
        folders: List[str] = []
        for row in data:
            if not isinstance(row, bytes):
                continue
            text = row.decode("utf-8", errors="replace")
            # Typical IMAP LIST line: (\HasNoChildren) "/" "INBOX"
            match = re.search(r'\)\s+(?:"[^"]*"|NIL)\s+(.+)$', text)
            if match:
                name = match.group(1).strip()
                if len(name) >= 2 and name[0] == '"' and name[-1] == '"':
                    name = name[1:-1]
                folders.append(name)
        return folders
    except (imaplib.IMAP4.error, OSError) as exc:
        raise FetchError(f"Failed to list folders: {exc}") from exc
    finally:
        _safe_logout(client)


def fetch_emails(
    account: AccountConfig,
    *,
    count: int = 20,
    folder: str = "INBOX",
    unread: bool = False,
    from_filter: str = "",
    search_query: str = "",
    password: Optional[str] = None,
    allow_prompt: bool = True,
) -> List[EmailSummary]:
    """Fetch headers for the latest `count` messages from an IMAP mailbox (newest first)."""
    if count <= 0:
        raise FetchError("Fetch count must be a positive integer.")

    client = _open_imap(account, password=password, allow_prompt=allow_prompt)
    try:
        status, _ = client.select(_quote_mailbox(folder), readonly=True)
        if status != "OK":
            raise FetchError(f"Could not open folder '{folder}'. Run `tmail fetch --folders` to list folders.")

        criteria = _build_search_criteria(
            unread=unread,
            from_filter=from_filter,
            search_query=search_query,
        )
        status, data = client.uid("search", None, *criteria)
        if status != "OK":
            raise FetchError(f"IMAP search failed in folder '{folder}'.")

        raw_uids = data[0].decode("utf-8", errors="replace").split() if data and data[0] else []
        if not raw_uids:
            return []

        selected_uids = raw_uids[-count:]
        uid_set = ",".join(selected_uids)

        status, fetched = client.uid(
            "fetch",
            uid_set,
            "(UID FLAGS RFC822.SIZE BODY.PEEK[HEADER.FIELDS (FROM TO CC SUBJECT DATE)])",
        )
        if status != "OK" or not fetched:
            raise FetchError("Failed to fetch message headers from IMAP server.")

        by_uid: Dict[str, EmailSummary] = {}
        for item in fetched:
            if not isinstance(item, tuple) or len(item) < 2:
                continue
            meta_bytes, header_bytes = item[0], item[1]
            uid, seen, size = _parse_uid_flags_size(meta_bytes)
            msg = email.message_from_bytes(header_bytes, policy=policy.default)
            summary = EmailSummary(
                uid=uid,
                sender=_clean_header(msg.get("From", "")),
                to=_clean_header(msg.get("To", "")),
                cc=_clean_header(msg.get("Cc", "")),
                subject=_clean_header(msg.get("Subject", "")) or "(no subject)",
                date=_format_date(_clean_header(msg.get("Date", ""))),
                seen=seen,
                size=size,
            )
            if uid:
                by_uid[uid] = summary

        # Return newest first (reverse UID order)
        ordered: List[EmailSummary] = []
        for uid in reversed(selected_uids):
            if uid in by_uid:
                ordered.append(by_uid[uid])
        return ordered
    except FetchError:
        raise
    except (imaplib.IMAP4.error, OSError) as exc:
        raise FetchError(f"IMAP fetch failed: {exc}") from exc
    finally:
        _safe_logout(client)


def _extract_body_and_attachments(msg: Message) -> Tuple[str, str, List[str], List[Tuple[str, bytes]]]:
    plain_parts: List[str] = []
    html_parts: List[str] = []
    att_names: List[str] = []
    att_payloads: List[Tuple[str, bytes]] = []

    if msg.is_multipart():
        for part in msg.walk():
            if part.is_multipart():
                continue
            disp = (part.get_content_disposition() or "").lower()
            ctype = (part.get_content_type() or "").lower()
            filename = part.get_filename()

            if disp == "attachment" or filename:
                raw = part.get_payload(decode=True) or b""
                name = _clean_header(filename) or f"attachment-{len(att_names) + 1}"
                att_names.append(name)
                att_payloads.append((name, raw))
                continue

            if ctype == "text/plain":
                try:
                    plain_parts.append(part.get_content())
                except Exception:
                    raw = part.get_payload(decode=True) or b""
                    plain_parts.append(raw.decode(part.get_content_charset() or "utf-8", errors="replace"))
            elif ctype == "text/html":
                try:
                    html_parts.append(part.get_content())
                except Exception:
                    raw = part.get_payload(decode=True) or b""
                    html_parts.append(raw.decode(part.get_content_charset() or "utf-8", errors="replace"))
    else:
        ctype = (msg.get_content_type() or "text/plain").lower()
        try:
            content = msg.get_content()
        except Exception:
            raw = msg.get_payload(decode=True) or b""
            content = raw.decode(msg.get_content_charset() or "utf-8", errors="replace")
        if ctype == "text/html":
            html_parts.append(str(content))
        else:
            plain_parts.append(str(content))

    html_text = "\n".join(html_parts).strip()
    plain_text = "\n".join(plain_parts).strip()
    if not plain_text and html_text:
        plain_text = html_to_plain(html_text)
    return plain_text, html_text, att_names, att_payloads


def read_email(
    account: AccountConfig,
    uid: str,
    *,
    folder: str = "INBOX",
    mark_read: bool = False,
    password: Optional[str] = None,
    allow_prompt: bool = True,
) -> FetchedEmail:
    """Fetch and parse a full email by IMAP UID."""
    cleaned_uid = str(uid).strip()
    if not cleaned_uid.isdigit():
        raise FetchError(f"Invalid message UID '{uid}'. Run `tmail fetch` to see numeric UIDs.")

    client = _open_imap(account, password=password, allow_prompt=allow_prompt)
    try:
        status, _ = client.select(_quote_mailbox(folder), readonly=not mark_read)
        if status != "OK":
            raise FetchError(f"Could not open folder '{folder}'.")

        fetch_spec = "(FLAGS BODY[])" if mark_read else "(FLAGS BODY.PEEK[])"
        status, data = client.uid("fetch", cleaned_uid, fetch_spec)
        if status != "OK" or not data:
            raise FetchError(f"Message UID {cleaned_uid} not found in '{folder}'.")

        raw_msg: Optional[bytes] = None
        seen = True
        for item in data:
            if isinstance(item, tuple) and len(item) >= 2:
                _, seen, _ = _parse_uid_flags_size(item[0])
                raw_msg = item[1]
                break

        if raw_msg is None:
            raise FetchError(f"Message UID {cleaned_uid} not found in '{folder}'.")

        msg = email.message_from_bytes(raw_msg, policy=policy.default)
        body_text, body_html, att_names, att_payloads = _extract_body_and_attachments(msg)

        return FetchedEmail(
            uid=cleaned_uid,
            sender=_clean_header(msg.get("From", "")),
            to=_clean_header(msg.get("To", "")),
            cc=_clean_header(msg.get("Cc", "")),
            subject=_clean_header(msg.get("Subject", "")) or "(no subject)",
            date=_format_date(_clean_header(msg.get("Date", ""))),
            seen=True if mark_read else seen,
            body_text=body_text,
            body_html=body_html,
            attachments=att_names,
            _attachment_payloads=att_payloads,
        )
    except FetchError:
        raise
    except (imaplib.IMAP4.error, OSError) as exc:
        raise FetchError(f"Failed to read message {cleaned_uid}: {exc}") from exc
    finally:
        _safe_logout(client)
