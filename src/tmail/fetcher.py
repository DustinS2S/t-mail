"""Zero-dependency IMAP fetcher, reader, triage actions, index cache, and watcher for t-mail."""

from __future__ import annotations

import email
import imaplib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from email import policy
from email.message import Message
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from tmail.config import AccountConfig, get_config_dir, resolve_password
from tmail.mailer import create_ssl_context
from tmail.markdown_lite import html_to_plain
from tmail.oauth import OAuthError, build_xoauth2_string, get_valid_access_token
from tmail.secrets_store import write_private_text
from tmail.ui import sanitize_terminal_text

_WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


class FetchError(Exception):
    """Raised when connecting to IMAP or fetching/triaging messages fails."""


@dataclass
class AttachmentMeta:
    filename: str
    content_type: str
    size: int

    def to_dict(self) -> Dict[str, object]:
        return asdict(self)


@dataclass
class EmailSummary:
    uid: str
    sender: str
    subject: str
    date: str
    seen: bool = True
    flagged: bool = False
    size: int = 0
    to: str = ""
    cc: str = ""
    reply_to: Optional[str] = None
    message_id: Optional[str] = None
    references: Optional[str] = None
    body_text: Optional[str] = None
    body_html: Optional[str] = None
    preview: Optional[str] = None
    attachments: Optional[List[Dict[str, object]]] = None

    def to_dict(self) -> Dict[str, object]:
        data: Dict[str, object] = {
            "uid": self.uid,
            "sender": self.sender,
            "subject": self.subject,
            "date": self.date,
            "seen": self.seen,
            "flagged": self.flagged,
            "size": self.size,
            "to": self.to,
            "cc": self.cc,
        }
        for key in ("reply_to", "message_id", "references", "body_text", "body_html", "preview", "attachments"):
            val = getattr(self, key)
            if val is not None:
                data[key] = val
        return data


@dataclass
class FetchedEmail:
    uid: str
    sender: str
    to: str
    cc: str
    subject: str
    date: str
    seen: bool = True
    flagged: bool = False
    message_id: str = ""
    references: str = ""
    reply_to: str = ""
    body_text: str = ""
    body_html: str = ""
    attachments: List[str] = field(default_factory=list)
    _attachment_payloads: List[Tuple[str, bytes]] = field(default_factory=list, repr=False)

    def attachment_payloads(self) -> List[Tuple[str, bytes]]:
        return list(self._attachment_payloads)

    def to_dict(self) -> Dict[str, object]:
        return {
            "uid": self.uid,
            "sender": self.sender,
            "to": self.to,
            "cc": self.cc,
            "reply_to": self.reply_to,
            "subject": self.subject,
            "date": self.date,
            "message_id": self.message_id,
            "references": self.references,
            "seen": self.seen,
            "flagged": self.flagged,
            "body_text": self.body_text,
            "attachments": list(self.attachments),
        }

    def save_attachments(self, output_dir: Path) -> List[Path]:
        """Write all message attachments safely into output_dir."""
        dest = output_dir.expanduser().resolve()
        dest.mkdir(parents=True, exist_ok=True)
        saved: List[Path] = []
        for idx, (filename, data) in enumerate(self._attachment_payloads, start=1):
            raw_name = re.split(r"[/\\]", filename)[-1] if filename else ""
            safe_name = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', "_", raw_name).strip().rstrip(".")
            while safe_name.startswith("."):
                safe_name = "_" + safe_name[1:]
            if not safe_name:
                safe_name = f"attachment-{idx}.bin"
            if safe_name.split(".", 1)[0].upper() in _WINDOWS_RESERVED_NAMES:
                safe_name = f"_{safe_name}"

            target = dest / safe_name
            if target.exists():
                stem, suffix = target.stem, target.suffix
                counter = 1
                while target.exists():
                    target = dest / f"{stem}_{counter}{suffix}"
                    counter += 1
            try:
                target.resolve().relative_to(dest)
            except ValueError as exc:
                raise FetchError(f"Unsafe attachment filename: {filename!r}") from exc
            target.write_bytes(data)
            saved.append(target)
        return saved


# ---------------------------------------------------------------------------
# Short index cache (#1..#N -> UID) from the latest `tmail fetch`
# ---------------------------------------------------------------------------

def _cache_path(config_dir: Optional[Path] = None) -> Path:
    return (config_dir or get_config_dir()).expanduser() / "last_fetch.json"


def save_fetch_cache(
    account_name: str,
    folder: str,
    emails: Sequence[EmailSummary],
    config_dir: Optional[Path] = None,
) -> None:
    path = _cache_path(config_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "account": account_name,
        "folder": folder,
        "items": [
            {"index": idx, "uid": item.uid, "subject": item.subject, "sender": item.sender}
            for idx, item in enumerate(emails, start=1)
        ],
    }
    write_private_text(path, json.dumps(payload, indent=2) + "\n")


def load_fetch_cache(config_dir: Optional[Path] = None) -> Dict[str, object]:
    path = _cache_path(config_dir)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def resolve_message_ref(
    ref: str,
    *,
    account_name: str = "",
    folder: Optional[str] = None,
    config_dir: Optional[Path] = None,
) -> Tuple[str, str]:
    """Resolve a short index (`1` or `#1`) or literal IMAP UID into `(uid, folder)`.

    Rules:
    - `#N` strictly looks up index N in the last fetch cache.
    - If `ref` matches an exact UID in the last fetch cache, uses that UID.
    - Otherwise if `ref` is `1..len(items)` for the matching account, resolves to that item's UID.
    - Otherwise treats `ref` as a literal numeric IMAP UID.
    """
    raw = str(ref).strip()
    cache = load_fetch_cache(config_dir)
    cache_items = cache.get("items") if isinstance(cache.get("items"), list) else []
    cache_acct = str(cache.get("account", ""))
    cache_folder = str(cache.get("folder", "INBOX"))
    acct_matches = not account_name or not cache_acct or cache_acct == account_name

    if raw.startswith("#"):
        num_str = raw[1:]
        if not num_str.isdigit():
            raise FetchError(f"Invalid message index '{ref}'. Use e.g. `#1` or a numeric UID.")
        idx = int(num_str)
        if not cache_items or not acct_matches or not (1 <= idx <= len(cache_items)):
            raise FetchError(
                f"Message index {ref} not in last fetch cache (found {len(cache_items)} cached). "
                "Run `tmail fetch` first."
            )
        chosen = cache_items[idx - 1]
        return str(chosen["uid"]), folder or cache_folder

    if not raw.isdigit():
        raise FetchError(f"Invalid message ID '{ref}'. Use a fetch index (e.g. 1 or #1) or numeric UID.")

    if cache_items and acct_matches:
        for item in cache_items:
            if str(item.get("uid")) == raw:
                return raw, folder or cache_folder
        idx = int(raw)
        if 1 <= idx <= len(cache_items):
            chosen = cache_items[idx - 1]
            return str(chosen["uid"]), folder or cache_folder

    return raw, folder or "INBOX"


# ---------------------------------------------------------------------------
# IMAP connection & parsing helpers
# ---------------------------------------------------------------------------

def _safe_logout(client) -> None:
    try:
        client.logout()
    except (imaplib.IMAP4.error, OSError):
        pass


def _quote_mailbox(folder: str) -> str:
    if any(ch in folder for ch in ("\r", "\n", "\x00")):
        raise FetchError("Invalid IMAP folder name.")
    cleaned = folder.strip()
    if not cleaned:
        raise FetchError("IMAP folder name cannot be empty.")
    if len(cleaned) >= 2 and cleaned[0] == '"' and cleaned[-1] == '"':
        inner = cleaned[1:-1].replace("\\\\", "\\").replace('\\"', '"')
        escaped = inner.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    if any(ch in cleaned for ch in (" ", "[", "]", "(", ")", "{", "}", "%", "*", '"', "\\")):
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
    """Resolve credentials first, then connect to IMAP over SSL/STARTTLS and login (password or XOAUTH2)."""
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
    is_oauth = account.password_mode.lower() == "oauth2" and password is None
    if is_oauth:
        try:
            secret = get_valid_access_token(
                account.secret_key(),
                get_config_dir(),
                allow_prompt=allow_prompt,
            )
        except OAuthError as exc:
            raise FetchError(str(exc)) from exc
    else:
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
        if is_oauth:
            auth_bytes = build_xoauth2_string(username, secret).encode("utf-8")
            client.authenticate("XOAUTH2", lambda _: auth_bytes)
        else:
            client.login(username, secret)
    except imaplib.IMAP4.error as exc:
        _safe_logout(client)
        hint = ""
        if is_oauth:
            hint = " Run `tmail oauth login` to refresh OAuth2 authorization."
        elif "gmail" in imap_host.lower():
            hint = " Ensure IMAP is enabled and you are using a 16-character Google App Password."
        raise FetchError(f"IMAP login failed for {username} on {imap_host}.{hint}") from exc
    except OSError as exc:
        _safe_logout(client)
        raise FetchError(f"IMAP connection error during login: {exc}") from exc

    return client


def _parse_uid_flags_size(meta_bytes: bytes) -> Tuple[str, bool, bool, int]:
    meta = meta_bytes.decode("utf-8", errors="replace")
    uid_match = re.search(r"UID\s+(\d+)", meta)
    uid = uid_match.group(1) if uid_match else ""
    flags_match = re.search(r"FLAGS\s+\(([^)]*)\)", meta)
    flags = flags_match.group(1) if flags_match else ""
    seen = "\\Seen" in flags
    flagged = "\\Flagged" in flags
    size_match = re.search(r"RFC822\.SIZE\s+(\d+)", meta)
    size = int(size_match.group(1)) if size_match else 0
    return uid, seen, flagged, size


def _imap_quoted(value: str, label: str) -> str:
    if any(ch in value for ch in ("\r", "\n", "\x00")):
        raise FetchError(f"Invalid {label}: control characters are not allowed.")
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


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
        criteria.extend(["FROM", _imap_quoted(from_filter, "from filter")])
    if search_query:
        criteria.extend(["TEXT", _imap_quoted(search_query, "search query")])
    if not criteria:
        criteria.append("ALL")
    return criteria


def _parse_folder_list(data: Sequence[object]) -> List[Tuple[str, str]]:
    """Return list of (flags_str, folder_name) parsed from IMAP LIST responses."""
    results: List[Tuple[str, str]] = []
    for row in data:
        if not isinstance(row, bytes):
            continue
        text = row.decode("utf-8", errors="replace")
        match = re.search(r'^\(([^)]*)\)\s+(?:"[^"]*"|NIL)\s+(.+)$', text)
        if match:
            flags = match.group(1)
            name = match.group(2).strip()
            if len(name) >= 2 and name[0] == '"' and name[-1] == '"':
                name = name[1:-1]
            results.append((flags, name))
    return results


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
        return [name for _, name in _parse_folder_list(data)]
    except (imaplib.IMAP4.error, OSError) as exc:
        raise FetchError(f"Failed to list folders: {exc}") from exc
    finally:
        _safe_logout(client)


def _find_special_folder(client, *, special_flags: Sequence[str], fallback_names: Sequence[str]) -> Optional[str]:
    status, data = client.list()
    if status != "OK" or not data:
        return None
    parsed = _parse_folder_list(data)
    for flags, name in parsed:
        lower_flags = flags.lower()
        for sf in special_flags:
            if sf.lower() in lower_flags:
                return name
    lower_fallbacks = [n.lower() for n in fallback_names]
    for _, name in parsed:
        if name.lower() in lower_fallbacks:
            return name
    return None


def _make_preview(text: str, max_chars: int) -> str:
    collapsed = " ".join(text.split())
    if len(collapsed) <= max_chars:
        return collapsed
    if max_chars <= 1:
        return collapsed[:max_chars]
    return collapsed[: max_chars - 1].rstrip() + "…"


def fetch_emails(
    account: AccountConfig,
    *,
    count: int = 20,
    folder: str = "INBOX",
    unread: bool = False,
    from_filter: str = "",
    search_query: str = "",
    with_body: bool = False,
    preview_chars: Optional[int] = None,
    password: Optional[str] = None,
    allow_prompt: bool = True,
) -> List[EmailSummary]:
    """Fetch headers (and optionally bodies/previews) for the latest `count` messages from an IMAP mailbox."""
    if count <= 0:
        raise FetchError("Fetch count must be a positive integer.")
    if preview_chars is not None and preview_chars <= 0:
        raise FetchError("Preview length must be a positive integer.")

    include_full = with_body or (preview_chars is not None)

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

        fetch_spec = (
            "(UID FLAGS RFC822.SIZE BODY.PEEK[])"
            if include_full
            else "(UID FLAGS RFC822.SIZE BODY.PEEK[HEADER.FIELDS (FROM TO CC SUBJECT DATE)])"
        )
        status, fetched = client.uid("fetch", uid_set, fetch_spec)
        if status != "OK" or not fetched:
            raise FetchError(
                "Failed to fetch messages from IMAP server."
                if include_full
                else "Failed to fetch message headers from IMAP server."
            )

        by_uid: Dict[str, EmailSummary] = {}
        for item in fetched:
            if not isinstance(item, tuple) or len(item) < 2:
                continue
            meta_bytes, raw_bytes = item[0], item[1]
            uid, seen, flagged, size = _parse_uid_flags_size(meta_bytes)
            msg = email.message_from_bytes(raw_bytes, policy=policy.default)

            extra_fields: Dict[str, object] = {}
            resolved_size = size
            if include_full:
                resolved_size = size or len(raw_bytes)
                body_text, body_html, _, _, att_meta = _extract_message_content(msg)
                att_dicts = [meta.to_dict() for meta in att_meta]
                extra_fields["attachments"] = att_dicts
                if with_body:
                    extra_fields["reply_to"] = _clean_header(msg.get("Reply-To", ""))
                    extra_fields["message_id"] = _clean_header(msg.get("Message-ID", ""))
                    extra_fields["references"] = _clean_header(msg.get("References", ""))
                    extra_fields["body_text"] = body_text
                    extra_fields["body_html"] = body_html
                if preview_chars is not None:
                    extra_fields["preview"] = _make_preview(body_text, preview_chars)

            summary = EmailSummary(
                uid=uid,
                sender=_clean_header(msg.get("From", "")),
                to=_clean_header(msg.get("To", "")),
                cc=_clean_header(msg.get("Cc", "")),
                subject=_clean_header(msg.get("Subject", "")) or "(no subject)",
                date=_format_date(_clean_header(msg.get("Date", ""))),
                seen=seen,
                flagged=flagged,
                size=resolved_size,
                **extra_fields,
            )
            if uid:
                by_uid[uid] = summary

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


def _extract_message_content(
    msg: Message,
) -> Tuple[str, str, List[str], List[Tuple[str, bytes]], List[AttachmentMeta]]:
    plain_parts: List[str] = []
    html_parts: List[str] = []
    att_names: List[str] = []
    att_payloads: List[Tuple[str, bytes]] = []
    att_meta: List[AttachmentMeta] = []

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
                att_meta.append(
                    AttachmentMeta(
                        filename=name,
                        content_type=ctype or "application/octet-stream",
                        size=len(raw),
                    )
                )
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
    return plain_text, html_text, att_names, att_payloads, att_meta


def _extract_body_and_attachments(msg: Message) -> Tuple[str, str, List[str], List[Tuple[str, bytes]]]:
    plain_text, html_text, att_names, att_payloads, _ = _extract_message_content(msg)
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
        flagged = False
        for item in data:
            if isinstance(item, tuple) and len(item) >= 2:
                _, seen, flagged, _ = _parse_uid_flags_size(item[0])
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
            reply_to=_clean_header(msg.get("Reply-To", "")),
            subject=_clean_header(msg.get("Subject", "")) or "(no subject)",
            date=_format_date(_clean_header(msg.get("Date", ""))),
            message_id=_clean_header(msg.get("Message-ID", "")),
            references=_clean_header(msg.get("References", "")),
            seen=True if mark_read else seen,
            flagged=flagged,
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


# ---------------------------------------------------------------------------
# Inbox triage actions: mark, move, archive, delete
# ---------------------------------------------------------------------------

def mark_emails(
    account: AccountConfig,
    uids: Sequence[str],
    *,
    folder: str = "INBOX",
    read: Optional[bool] = None,
    star: Optional[bool] = None,
    password: Optional[str] = None,
    allow_prompt: bool = True,
) -> int:
    """Update \\Seen and/or \\Flagged IMAP flags on one or more UIDs."""
    clean_uids = [str(u).strip() for u in uids if str(u).strip().isdigit()]
    if not clean_uids:
        raise FetchError("Provide at least one valid message UID or fetch index.")
    if read is None and star is None:
        raise FetchError("Specify at least one flag action (--read, --unread, --star, or --unstar).")

    uid_set = ",".join(clean_uids)
    client = _open_imap(account, password=password, allow_prompt=allow_prompt)
    try:
        status, _ = client.select(_quote_mailbox(folder), readonly=False)
        if status != "OK":
            raise FetchError(f"Could not open folder '{folder}' for writing.")

        if read is True:
            client.uid("store", uid_set, "+FLAGS.SILENT", r"(\Seen)")
        elif read is False:
            client.uid("store", uid_set, "-FLAGS.SILENT", r"(\Seen)")

        if star is True:
            client.uid("store", uid_set, "+FLAGS.SILENT", r"(\Flagged)")
        elif star is False:
            client.uid("store", uid_set, "-FLAGS.SILENT", r"(\Flagged)")

        return len(clean_uids)
    except FetchError:
        raise
    except (imaplib.IMAP4.error, OSError) as exc:
        raise FetchError(f"Failed to update message flags: {exc}") from exc
    finally:
        _safe_logout(client)


def _move_uids_on_client(client, uid_set: str, dest_folder: str) -> None:
    quoted_dest = _quote_mailbox(dest_folder)
    # Try native RFC 6851 MOVE if available, fall back to COPY + \Deleted + EXPUNGE
    try:
        status, _ = client.uid("move", uid_set, quoted_dest)
        if status == "OK":
            return
    except imaplib.IMAP4.error:
        pass

    status, _ = client.uid("copy", uid_set, quoted_dest)
    if status != "OK":
        raise FetchError(f"Could not move messages to folder '{dest_folder}'.")
    client.uid("store", uid_set, "+FLAGS.SILENT", r"(\Deleted)")
    client.expunge()


def move_emails(
    account: AccountConfig,
    uids: Sequence[str],
    dest_folder: str,
    *,
    folder: str = "INBOX",
    password: Optional[str] = None,
    allow_prompt: bool = True,
) -> int:
    """Move messages from `folder` to `dest_folder`."""
    clean_uids = [str(u).strip() for u in uids if str(u).strip().isdigit()]
    if not clean_uids:
        raise FetchError("Provide at least one valid message UID or fetch index.")

    uid_set = ",".join(clean_uids)
    client = _open_imap(account, password=password, allow_prompt=allow_prompt)
    try:
        status, _ = client.select(_quote_mailbox(folder), readonly=False)
        if status != "OK":
            raise FetchError(f"Could not open folder '{folder}'.")
        _move_uids_on_client(client, uid_set, dest_folder)
        return len(clean_uids)
    except FetchError:
        raise
    except (imaplib.IMAP4.error, OSError) as exc:
        raise FetchError(f"Failed to move messages to '{dest_folder}': {exc}") from exc
    finally:
        _safe_logout(client)


def archive_emails(
    account: AccountConfig,
    uids: Sequence[str],
    *,
    folder: str = "INBOX",
    archive_folder: Optional[str] = None,
    password: Optional[str] = None,
    allow_prompt: bool = True,
) -> Tuple[int, str]:
    """Archive messages by moving to Archive / [Gmail]/All Mail (or removing from Gmail INBOX)."""
    clean_uids = [str(u).strip() for u in uids if str(u).strip().isdigit()]
    if not clean_uids:
        raise FetchError("Provide at least one valid message UID or fetch index.")

    uid_set = ",".join(clean_uids)
    client = _open_imap(account, password=password, allow_prompt=allow_prompt)
    try:
        dest = archive_folder or _find_special_folder(
            client,
            special_flags=(r"\Archive", r"\All"),
            fallback_names=("Archive", "Archives", "[Gmail]/All Mail"),
        )
        status, _ = client.select(_quote_mailbox(folder), readonly=False)
        if status != "OK":
            raise FetchError(f"Could not open folder '{folder}'.")

        imap_host, _, _ = account.effective_imap()
        if not dest and "gmail" in imap_host.lower():
            # On Gmail, deleting from INBOX removes the Inbox label while keeping mail in All Mail
            client.uid("store", uid_set, "+FLAGS.SILENT", r"(\Deleted)")
            client.expunge()
            return len(clean_uids), "All Mail"

        if not dest:
            raise FetchError(
                "Could not auto-detect an Archive folder. Pass `--dest <Folder>` or run `tmail fetch --folders`."
            )

        _move_uids_on_client(client, uid_set, dest)
        return len(clean_uids), dest
    except FetchError:
        raise
    except (imaplib.IMAP4.error, OSError) as exc:
        raise FetchError(f"Failed to archive messages: {exc}") from exc
    finally:
        _safe_logout(client)


def delete_emails(
    account: AccountConfig,
    uids: Sequence[str],
    *,
    folder: str = "INBOX",
    permanent: bool = False,
    trash_folder: Optional[str] = None,
    password: Optional[str] = None,
    allow_prompt: bool = True,
) -> Tuple[int, str]:
    """Move messages to Trash safely (or permanently expunge if permanent=True)."""
    clean_uids = [str(u).strip() for u in uids if str(u).strip().isdigit()]
    if not clean_uids:
        raise FetchError("Provide at least one valid message UID or fetch index.")

    uid_set = ",".join(clean_uids)
    client = _open_imap(account, password=password, allow_prompt=allow_prompt)
    try:
        dest: Optional[str] = None
        if not permanent:
            dest = trash_folder or _find_special_folder(
                client,
                special_flags=(r"\Trash",),
                fallback_names=("[Gmail]/Trash", "Trash", "Deleted Items", "Deleted Messages", "Bin"),
            )

        status, _ = client.select(_quote_mailbox(folder), readonly=False)
        if status != "OK":
            raise FetchError(f"Could not open folder '{folder}'.")

        if permanent or not dest or dest.lower() == folder.lower():
            client.uid("store", uid_set, "+FLAGS.SILENT", r"(\Deleted)")
            client.expunge()
            return len(clean_uids), "permanently deleted"

        _move_uids_on_client(client, uid_set, dest)
        return len(clean_uids), dest
    except FetchError:
        raise
    except (imaplib.IMAP4.error, OSError) as exc:
        raise FetchError(f"Failed to delete messages: {exc}") from exc
    finally:
        _safe_logout(client)


# ---------------------------------------------------------------------------
# Watch & native desktop/Termux notifications
# ---------------------------------------------------------------------------

def send_local_notification(title: str, body: str) -> bool:
    """Best-effort native notification on Termux, macOS, or Linux (zero dependencies)."""
    safe_t = sanitize_terminal_text(title)
    safe_b = sanitize_terminal_text(body)
    try:
        if shutil.which("termux-notification"):
            subprocess.run(
                ["termux-notification", "--title", safe_t, "--content", safe_b],
                check=False,
                timeout=5,
            )
            return True
        if sys.platform == "darwin" and shutil.which("osascript"):
            subprocess.run(
                [
                    "osascript",
                    "-e",
                    "on run argv\n  display notification (item 1 of argv) with title (item 2 of argv)\nend run",
                    "--",
                    safe_b,
                    safe_t,
                ],
                check=False,
                timeout=5,
            )
            return True
        if sys.platform.startswith("linux") and shutil.which("notify-send"):
            subprocess.run(["notify-send", "--", safe_t, safe_b], check=False, timeout=5)
            return True
    except OSError:
        pass
    return False


def watch_inbox(
    account: AccountConfig,
    *,
    folder: str = "INBOX",
    interval: int = 30,
    once: bool = False,
    notify: bool = False,
    exec_cmd: str = "",
    as_json: bool = False,
    on_message=None,
) -> int:
    """Watch an IMAP folder for newly arriving emails, optionally notifying or running a hook."""
    initial = fetch_emails(account, count=20, folder=folder)
    seen_uids = {e.uid for e in initial}

    if once:
        if on_message:
            for item in initial:
                on_message(item)
        return 0

    while True:
        time.sleep(max(5, interval))
        latest = fetch_emails(account, count=20, folder=folder)
        new_items = [e for e in reversed(latest) if e.uid not in seen_uids]
        for item in new_items:
            seen_uids.add(item.uid)
            if on_message:
                on_message(item)
            elif as_json:
                print(json.dumps(item.to_dict()), flush=True)
            else:
                print(
                    f"[new] UID {item.uid} | {sanitize_terminal_text(item.sender)} | "
                    f"{sanitize_terminal_text(item.subject)}",
                    flush=True,
                )

            if notify:
                send_local_notification(f"New mail: {item.sender}", item.subject)

            if exec_cmd:
                env = {
                    k: v
                    for k, v in os.environ.items()
                    if k not in ("TMAIL_PASSWORD", "TMAIL_VAULT_PASS", "TMAIL_OAUTH_CLIENT_SECRET")
                    and not k.startswith("TMAIL_PASSWORD_")
                }
                env["TMAIL_NEW_UID"] = item.uid
                env["TMAIL_NEW_FROM"] = item.sender
                env["TMAIL_NEW_SUBJECT"] = item.subject
                env["TMAIL_NEW_DATE"] = item.date
                subprocess.run(exec_cmd, shell=True, env=env, check=False)
