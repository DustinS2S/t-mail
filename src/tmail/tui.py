"""Strictly opt-in, zero-dependency mini TUI (`tmail tui` / `tmail ui`).

Never launched automatically — CLI commands remain 100% stateless and scriptable
so users can build their own wrappers or invoke `tmail tui` only when desired.
Uses Python's built-in `curses` on macOS/Linux/Termux and falls back gracefully
to an interactive keyboard loop on Windows (where stdlib curses is not bundled).
"""

from __future__ import annotations

from pathlib import Path
from typing import List, Optional

from tmail.config import AccountConfig, ConfigStore
from tmail.editor import compose_in_editor
from tmail.fetcher import (
    EmailSummary,
    FetchError,
    archive_emails,
    delete_emails,
    fetch_emails,
    mark_emails,
    read_email,
    save_fetch_cache,
)
from tmail.mailer import MailError, build_message, send_email
from tmail.ui import bold, cyan, dim, err, format_size, format_table, info, ok, sanitize_terminal_text


def _truncate(text: str, width: int) -> str:
    if width <= 1:
        return text[:1]
    return text if len(text) <= width else text[: width - 1] + "…"


def _reply_in_editor(account: AccountConfig, uid: str, folder: str, cfg_store: ConfigStore) -> str:
    orig = read_email(account, uid, folder=folder)
    target = orig.reply_to or orig.sender
    subj = orig.subject if orig.subject.lower().startswith("re:") else f"Re: {orig.subject}"
    quoted = "\n".join(f"> {line}" for line in orig.body_text.splitlines())
    initial_body = f"\n\nOn {orig.date}, {orig.sender} wrote:\n{quoted}"
    composed = compose_in_editor(to=[target], subject=subj, body=initial_body)
    if not composed.to or not composed.body.strip():
        return "Reply cancelled (empty recipient or body)."
    refs = " ".join(x for x in (orig.references, orig.message_id) if x).strip()
    msg, _ = build_message(
        from_addr=account.formatted_from(),
        to=composed.to,
        cc=composed.cc,
        subject=composed.subject,
        body=composed.body,
        in_reply_to=orig.message_id,
        references=refs,
        signature=cfg_store.get_signature(account.name),
        attachments=composed.attachments,
    )
    send_email(account=account, message=msg, envelope_recipients=[*composed.to, *composed.cc, *composed.bcc])
    return f"Replied to {', '.join(composed.to)}."


def _compose_new_in_editor(account: AccountConfig, cfg_store: ConfigStore) -> str:
    composed = compose_in_editor()
    if not composed.to or (not composed.subject.strip() and not composed.body.strip()):
        return "Compose cancelled."
    msg, _ = build_message(
        from_addr=account.formatted_from(),
        to=composed.to,
        cc=composed.cc,
        subject=composed.subject,
        body=composed.body,
        signature=cfg_store.get_signature(account.name),
        attachments=composed.attachments,
    )
    send_email(account=account, message=msg, envelope_recipients=[*composed.to, *composed.cc, *composed.bcc])
    return f"Sent to {', '.join(composed.to)}."


def _run_curses_tui(account: AccountConfig, folder: str, count: int, cfg_store: ConfigStore) -> int:
    import curses

    def _app(stdscr) -> int:
        curses.curs_set(0)
        stdscr.keypad(True)

        emails: List[EmailSummary] = fetch_emails(account, count=count, folder=folder)
        save_fetch_cache(account.name, folder, emails, cfg_store.config_dir)
        idx = 0
        status_msg = "j/k:move  Enter:read  r:reply  c:compose  a:archive  d:delete  u:unread  R:refresh  q:quit"

        while True:
            stdscr.erase()
            height, width = stdscr.getmaxyx()
            header = f" t-mail TUI | {account.email} | {folder} ({len(emails)}) "
            stdscr.addnstr(0, 0, header.ljust(max(1, width - 1)), width - 1, curses.A_REVERSE)

            list_height = max(1, height - 3)
            if emails:
                idx = max(0, min(idx, len(emails) - 1))
                start = max(0, idx - list_height + 1)
                for row_offset, item in enumerate(emails[start : start + list_height]):
                    abs_idx = start + row_offset
                    flag = "*" if not item.seen else " "
                    star = "!" if item.flagged else " "
                    line = (
                        f"{abs_idx + 1:>2} {flag}{star} {sanitize_terminal_text(item.date):<16} "
                        f"{_truncate(sanitize_terminal_text(item.sender), 24):<24}  "
                        f"{sanitize_terminal_text(item.subject)}"
                    )
                    attr = curses.A_REVERSE if abs_idx == idx else (curses.A_BOLD if not item.seen else curses.A_NORMAL)
                    stdscr.addnstr(1 + row_offset, 0, line.ljust(max(1, width - 1)), width - 1, attr)
            else:
                stdscr.addnstr(2, 2, "(No messages in this folder)", width - 4)

            stdscr.addnstr(height - 1, 0, status_msg[: max(1, width - 1)], width - 1, curses.A_DIM)
            stdscr.refresh()

            ch = stdscr.getch()
            if ch in (ord("q"), ord("Q")):
                return 0
            if ch in (curses.KEY_DOWN, ord("j")) and emails:
                idx = min(len(emails) - 1, idx + 1)
            elif ch in (curses.KEY_UP, ord("k")) and emails:
                idx = max(0, idx - 1)
            elif ch in (ord("R"),):
                status_msg = "Refreshing..."
                stdscr.addnstr(height - 1, 0, status_msg, width - 1)
                stdscr.refresh()
                emails = fetch_emails(account, count=count, folder=folder)
                save_fetch_cache(account.name, folder, emails, cfg_store.config_dir)
                idx = 0
                status_msg = f"Refreshed ({len(emails)} messages)."
            elif ch in (curses.KEY_ENTER, 10, 13) and emails:
                selected = emails[idx]
                try:
                    full = read_email(account, selected.uid, folder=folder, mark_read=True)
                    selected.seen = True
                except FetchError as exc:
                    status_msg = f"Error: {exc}"
                    continue

                lines = [
                    f"From:    {sanitize_terminal_text(full.sender)}",
                    f"To:      {sanitize_terminal_text(full.to)}",
                    f"Date:    {sanitize_terminal_text(full.date)}",
                    f"Subject: {sanitize_terminal_text(full.subject)}",
                ]
                if full.attachments:
                    safe_atts = ", ".join(sanitize_terminal_text(a) for a in full.attachments)
                    lines.append(f"Attach:  {safe_atts}")
                lines.append("-" * max(10, width - 2))
                safe_body = sanitize_terminal_text(full.body_text, allow_newlines=True)
                lines.extend(safe_body.splitlines() or ["(empty body)"])

                scroll = 0
                while True:
                    stdscr.erase()
                    stdscr.addnstr(
                        0,
                        0,
                        f" Reading UID {full.uid} | j/k:scroll  r:reply  s:save-attach  q/Esc:back ".ljust(width - 1),
                        width - 1,
                        curses.A_REVERSE,
                    )
                    body_rows = max(1, height - 2)
                    for i, text_line in enumerate(lines[scroll : scroll + body_rows]):
                        stdscr.addnstr(1 + i, 0, text_line, width - 1)
                    stdscr.refresh()
                    rch = stdscr.getch()
                    if rch in (ord("q"), 27, curses.KEY_LEFT):
                        break
                    if rch in (curses.KEY_DOWN, ord("j")):
                        scroll = min(max(0, len(lines) - body_rows), scroll + 1)
                    elif rch in (curses.KEY_UP, ord("k")):
                        scroll = max(0, scroll - 1)
                    elif rch == ord("s") and full.attachments:
                        saved = full.save_attachments(Path.cwd())
                        status_msg = f"Saved {len(saved)} attachment(s) to current directory."
                        break
                    elif rch == ord("r"):
                        curses.endwin()
                        try:
                            status_msg = _reply_in_editor(account, selected.uid, folder, cfg_store)
                        except (MailError, FetchError, RuntimeError) as exc:
                            status_msg = f"Reply failed: {exc}"
                        stdscr.refresh()
                        break
            elif ch == ord("u") and emails:
                selected = emails[idx]
                try:
                    mark_emails(account, [selected.uid], folder=folder, read=not selected.seen)
                    selected.seen = not selected.seen
                    status_msg = f"Marked UID {selected.uid} as {'read' if selected.seen else 'unread'}."
                except FetchError as exc:
                    status_msg = f"Error: {exc}"
            elif ch == ord("a") and emails:
                selected = emails[idx]
                try:
                    _, dest = archive_emails(account, [selected.uid], folder=folder)
                    emails.pop(idx)
                    status_msg = f"Archived UID {selected.uid} -> {dest}."
                except FetchError as exc:
                    status_msg = f"Archive failed: {exc}"
            elif ch == ord("d") and emails:
                selected = emails[idx]
                try:
                    _, dest = delete_emails(account, [selected.uid], folder=folder)
                    emails.pop(idx)
                    status_msg = f"Deleted UID {selected.uid} -> {dest}."
                except FetchError as exc:
                    status_msg = f"Delete failed: {exc}"
            elif ch == ord("r") and emails:
                selected = emails[idx]
                curses.endwin()
                try:
                    status_msg = _reply_in_editor(account, selected.uid, folder, cfg_store)
                except (MailError, FetchError, RuntimeError) as exc:
                    status_msg = f"Reply failed: {exc}"
                stdscr.refresh()
            elif ch == ord("c"):
                curses.endwin()
                try:
                    status_msg = _compose_new_in_editor(account, cfg_store)
                except (MailError, RuntimeError) as exc:
                    status_msg = f"Compose failed: {exc}"
                stdscr.refresh()

    return curses.wrapper(_app)


def _run_fallback_tui(account: AccountConfig, folder: str, count: int, cfg_store: ConfigStore) -> int:
    """Zero-dependency interactive prompt loop fallback (used on Windows without curses)."""
    emails = fetch_emails(account, count=count, folder=folder)
    save_fetch_cache(account.name, folder, emails, cfg_store.config_dir)

    while True:
        print()
        print(bold(f"t-mail Interactive Mode — {account.email} ({folder}, {len(emails)} msgs)"))
        if emails:
            rows = [
                [
                    str(i),
                    e.uid,
                    "U" if not e.seen else " ",
                    sanitize_terminal_text(e.date) or "-",
                    _truncate(sanitize_terminal_text(e.sender), 26),
                    _truncate(sanitize_terminal_text(e.subject), 42),
                    format_size(e.size) if e.size else "-",
                ]
                for i, e in enumerate(emails, start=1)
            ]
            print(format_table(["#", "UID", "S", "DATE", "FROM", "SUBJECT", "SIZE"], rows))
        else:
            info("Folder is empty.")

        print(dim("Commands: <#> read | r <#> reply | a <#> archive | d <#> delete | c compose | R refresh | q quit"))
        raw = input(cyan("tmail> ")).strip()
        if not raw:
            continue
        parts = raw.split()
        cmd = parts[0].lower()

        if cmd in ("q", "quit", "exit"):
            return 0
        if cmd in ("refresh",) or raw == "R":
            emails = fetch_emails(account, count=count, folder=folder)
            save_fetch_cache(account.name, folder, emails, cfg_store.config_dir)
            continue
        if cmd == "c":
            try:
                ok(_compose_new_in_editor(account, cfg_store))
            except (MailError, RuntimeError) as exc:
                err(str(exc))
            continue

        def _pick(token: str) -> Optional[EmailSummary]:
            if token.isdigit() and 1 <= int(token) <= len(emails):
                return emails[int(token) - 1]
            err(f"Invalid message number '{token}'.")
            return None

        if cmd.isdigit():
            item = _pick(cmd)
            if item:
                full = read_email(account, item.uid, folder=folder, mark_read=True)
                item.seen = True
                print(bold(f"\nSubject: {sanitize_terminal_text(full.subject)}"))
                print(
                    f"From: {sanitize_terminal_text(full.sender)} | "
                    f"Date: {sanitize_terminal_text(full.date)}"
                )
                if full.attachments:
                    safe_atts = ", ".join(sanitize_terminal_text(a) for a in full.attachments)
                    print(f"Attachments: {safe_atts}")
                print(dim("-" * 50))
                print(sanitize_terminal_text(full.body_text, allow_newlines=True) or "(empty body)")
                print(dim("-" * 50))
        elif cmd == "r" and len(parts) >= 2:
            item = _pick(parts[1])
            if item:
                try:
                    ok(_reply_in_editor(account, item.uid, folder, cfg_store))
                except (MailError, FetchError, RuntimeError) as exc:
                    err(str(exc))
        elif cmd == "a" and len(parts) >= 2:
            item = _pick(parts[1])
            if item:
                _, dest = archive_emails(account, [item.uid], folder=folder)
                emails.remove(item)
                ok(f"Archived -> {dest}")
        elif cmd == "d" and len(parts) >= 2:
            item = _pick(parts[1])
            if item:
                _, dest = delete_emails(account, [item.uid], folder=folder)
                emails.remove(item)
                ok(f"Deleted -> {dest}")
        else:
            info("Unknown command. Type a number to read, r <#>, a <#>, d <#>, c, R, or q.")


def launch_tui(
    account: AccountConfig,
    *,
    folder: str = "INBOX",
    count: int = 20,
    cfg_store: Optional[ConfigStore] = None,
) -> int:
    """Launch the opt-in TUI (curses on POSIX/Termux, clean interactive fallback on Windows)."""
    store = cfg_store or ConfigStore()
    try:
        import curses  # noqa: F401
    except ImportError:
        return _run_fallback_tui(account, folder, count, store)
    return _run_curses_tui(account, folder, count, store)
