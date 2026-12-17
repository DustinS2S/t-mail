"""Command-line interface for t-mail."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
from email.utils import getaddresses
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

from tmail import __version__
from tmail.completion import generate_completion
from tmail.config import (
    PROVIDER_PRESETS,
    AccountConfig,
    ConfigError,
    ConfigStore,
    check_file_permissions,
    get_env_file,
    get_termux_ca_bundle,
    is_termux,
    load_env_file,
    normalize_secret,
    remove_env_var,
    validate_account_name,
)
from tmail.contacts import ContactStore
from tmail.drafts import DraftStore
from tmail.editor import compose_in_editor, compose_interactive, open_text_in_editor
from tmail.fetcher import (
    FetchError,
    archive_emails,
    delete_emails,
    fetch_emails,
    list_folders,
    mark_emails,
    move_emails,
    read_email,
    resolve_message_ref,
    save_fetch_cache,
    watch_inbox,
)
from tmail.help_docs import COMMAND_EPILOGS, MAIN_DESCRIPTION, MAIN_EPILOG, TOPIC_GUIDES
from tmail.history import HistoryStore
from tmail.mailer import (
    MailError,
    build_message,
    format_preview,
    send_email,
    test_smtp_connection,
)
from tmail.oauth import (
    OAUTH_PRESETS,
    OAuthError,
    load_oauth_bundle,
    oauth_secret_key,
    run_oauth_login,
    save_oauth_bundle,
)
from tmail.secrets_store import (
    SecretStoreError,
    detect_os_keyring_backend,
    os_keyring_label,
    purge_all_stored_secrets,
    store_keyring_secret,
    store_vault_secret,
    vault_file_path,
)
from tmail.templates import TemplateStore, parse_var_pairs
from tmail.tui import launch_tui
from tmail.ui import bold, cyan, dim, err, format_size, format_table, info, ok, sanitize_terminal_text, warn


def _read_piped_stdin() -> Optional[str]:
    if not sys.stdin.isatty():
        data = sys.stdin.read()
        if data:
            return data
    return None


def _prompt(label: str, default: str = "", required: bool = False) -> str:
    suffix = f" [{default}]" if default else ""
    while True:
        val = input(f"{label}{suffix}: ").strip()
        if val:
            return val
        if default:
            return default
        if not required:
            return ""
        print(f"{label} is required.")


def _prompt_new_vault_passphrase() -> str:
    while True:
        p1 = getpass.getpass("Create vault passphrase (hidden): ")
        if len(p1) < 8:
            warn("Use at least 8 characters for your vault passphrase.")
            continue
        p2 = getpass.getpass("Confirm vault passphrase (hidden): ")
        if p1 != p2:
            warn("Passphrases did not match. Try again.")
            continue
        return p1


def _truncate(text: str, width: int) -> str:
    if len(text) <= width:
        return text
    return text[: max(1, width - 1)] + "…"


# ---------------------------------------------------------------------------
# init wizard
# ---------------------------------------------------------------------------

def cmd_init(args: argparse.Namespace) -> int:
    store = ConfigStore()
    print(bold("t-mail setup wizard"))
    print(dim(f"Config directory: {store.config_dir}"))
    print()

    preset_keys = list(PROVIDER_PRESETS.keys())
    print("Choose an email provider preset:")
    for idx, key in enumerate(preset_keys, start=1):
        preset = PROVIDER_PRESETS[key]
        print(f"  {idx}) {preset.key:<9} - {preset.label}")

    choice = _prompt("Provider (name or number)", default="gmail").lower()
    if choice.isdigit() and 1 <= int(choice) <= len(preset_keys):
        preset = PROVIDER_PRESETS[preset_keys[int(choice) - 1]]
    elif choice in PROVIDER_PRESETS:
        preset = PROVIDER_PRESETS[choice]
    else:
        preset = PROVIDER_PRESETS["custom"]

    if preset.note:
        info(preset.note)

    if args.account:
        account_name = validate_account_name(args.account)
    else:
        default_profile = preset.key if preset.key != "custom" else "default"
        while True:
            raw_name = _prompt("Account profile nickname (e.g. gmail, work)", default=default_profile, required=True)
            try:
                account_name = validate_account_name(raw_name)
                break
            except ConfigError as exc:
                warn(str(exc))

    email_addr = _prompt("Your email address", required=True)
    display_name = _prompt("Display name (optional)", default="")
    smtp_host = _prompt("SMTP host", default=preset.smtp_host, required=True)
    smtp_port = int(_prompt("SMTP port", default=str(preset.smtp_port), required=True))
    security = _prompt("SMTP security (ssl / starttls / none)", default=preset.security).lower()

    imap_host = _prompt("IMAP host (for `tmail fetch`, optional)", default=preset.imap_host)
    imap_port = int(_prompt("IMAP port", default=str(preset.imap_port))) if imap_host else preset.imap_port
    imap_security = (
        _prompt("IMAP security (ssl / starttls / none)", default=preset.imap_security).lower()
        if imap_host
        else preset.imap_security
    )

    username = _prompt("Username", default=email_addr, required=True)

    keyring_backend = detect_os_keyring_backend()
    print("\nHow should t-mail store your password / app password?")
    if keyring_backend:
        print(f"  1) keyring - {os_keyring_label(keyring_backend)} (recommended, zero plaintext on disk)")
        print("  2) vault   - Passphrase-encrypted vault (PBKDF2-SHA256 600k + HMAC, chmod 600)")
        print("  3) cmd     - External password manager (`pass`, `op`, `bw`, `gpg`)")
        print("  4) env     - Process environment variable only (no password saved to disk)")
        print("  5) prompt  - Never store; ask interactively every time")
        mode_map = {"1": "keyring", "2": "vault", "3": "cmd", "4": "env", "5": "prompt"}
        valid_modes = ("keyring", "vault", "cmd", "env", "prompt")
        default_mode = "keyring"
        prompt_label = "Choose password mode (1-5 or keyring/vault/cmd/env/prompt)"
    else:
        print("  1) vault   - Passphrase-encrypted vault (recommended, PBKDF2-SHA256 600k + HMAC, chmod 600)")
        print("  2) cmd     - External password manager (`pass`, `op`, `bw`, `gpg`)")
        print("  3) env     - Process environment variable only (no password saved to disk)")
        print("  4) prompt  - Never store; ask interactively every time")
        mode_map = {"1": "vault", "2": "cmd", "3": "env", "4": "prompt"}
        valid_modes = ("vault", "cmd", "env", "prompt")
        default_mode = "vault"
        prompt_label = "Choose password mode (1-4 or vault/cmd/env/prompt)"

    while True:
        raw_mode = _prompt(prompt_label, default=default_mode).lower()
        password_mode = mode_map.get(raw_mode, raw_mode)
        if password_mode in valid_modes:
            break
        warn(f"Invalid choice. Enter one of: {', '.join(valid_modes)} (do not type your password here).")

    password_env = ""
    password_cmd = ""
    just_entered_secret: Optional[str] = None
    temp_acct = AccountConfig(name=account_name, email=email_addr, smtp_host=smtp_host)

    if password_mode == "keyring":
        entered_secret = getpass.getpass(f"App password / password for {email_addr} (hidden): ")
        cleaned_secret = normalize_secret(entered_secret, smtp_host)
        if not cleaned_secret:
            raise ConfigError("Password cannot be empty for keyring mode.")
        backend_used = store_keyring_secret(temp_acct.secret_key(), cleaned_secret, store.config_dir)
        just_entered_secret = cleaned_secret
        ok(f"Stored password securely in {os_keyring_label(backend_used)} (zero plaintext on disk).")
    elif password_mode == "vault":
        entered_secret = getpass.getpass(f"App password / password for {email_addr} (hidden): ")
        cleaned_secret = normalize_secret(entered_secret, smtp_host)
        if not cleaned_secret:
            raise ConfigError("Password cannot be empty for vault mode.")
        vault_pass = _prompt_new_vault_passphrase()
        vpath = store_vault_secret(temp_acct.secret_key(), cleaned_secret, vault_pass, store.config_dir)
        just_entered_secret = cleaned_secret
        ok(f"Encrypted password saved to {vpath} (PBKDF2-HMAC-SHA256 600k + Encrypt-then-MAC).")
        info("Tip: export TMAIL_VAULT_PASS in a shell session if you want to skip the unlock prompt.")
    elif password_mode == "cmd":
        password_cmd = _prompt("Command that prints password to stdout", required=True)
    elif password_mode == "env":
        password_env = _prompt("Environment variable name", default=temp_acct.effective_env_var())
        if sys.platform == "win32":
            info(f"Set it in PowerShell: $env:{password_env}='your-app-password'")
        else:
            info(f"Export it in your shell: export {password_env}='your-app-password'")

    account = AccountConfig(
        name=account_name,
        email=email_addr,
        smtp_host=smtp_host,
        smtp_port=smtp_port,
        security=security,
        imap_host=imap_host,
        imap_port=imap_port,
        imap_security=imap_security,
        username=username,
        display_name=display_name,
        password_mode=password_mode,
        password_env=password_env,
        password_cmd=password_cmd,
        password="",
    )

    make_default = args.default or not store.list_accounts()
    if not make_default:
        ans = _prompt("Set as default account? (y/N)", default="n").lower()
        make_default = ans in ("y", "yes")

    store.save_account(account, set_default=make_default)
    ok(f"Saved account '{account.name}' ({account.email}) to {store.config_file}")

    if not args.no_test:
        run_test = _prompt("Test SMTP connection now? (y/N)", default="y").lower()
        if run_test in ("y", "yes"):
            try:
                res = test_smtp_connection(account, password=just_entered_secret)
                ok(f"Connection succeeded: {res}")
            except (MailError, ConfigError) as exc:
                err(str(exc))
                return 1
    return 0


# ---------------------------------------------------------------------------
# send & compose
# ---------------------------------------------------------------------------

def _execute_send(
    *,
    account_name: Optional[str],
    to_raw: Sequence[str],
    cc_raw: Sequence[str],
    bcc_raw: Sequence[str],
    subject: str,
    body: str,
    attachments: Sequence[str],
    content_type: str,
    reply_to: str,
    no_signature: bool,
    dry_run: bool,
    save_draft: bool,
    max_size_mb: Optional[float],
    confirm: bool = False,
    in_reply_to: str = "",
    references: str = "",
    inline_images: Optional[Sequence[str]] = None,
    zip_attachments: Optional[str] = None,
    extra_attachments: Optional[Sequence[Tuple[str, bytes]]] = None,
) -> int:
    cfg_store = ConfigStore()
    contact_store = ContactStore(cfg_store.config_dir)
    draft_store = DraftStore(cfg_store.config_dir)
    history_store = HistoryStore(cfg_store.config_dir)

    account = cfg_store.get_account(account_name)
    to = contact_store.resolve_recipients(to_raw)
    cc = contact_store.resolve_recipients(cc_raw)
    bcc = contact_store.resolve_recipients(bcc_raw)

    if save_draft:
        draft = draft_store.save(
            to=to,
            cc=cc,
            bcc=bcc,
            subject=subject,
            body=body,
            attachments=list(attachments),
            account=account.name,
            content_type=content_type,
            reply_to=reply_to,
            use_signature=not no_signature,
        )
        ok(f"Saved draft {bold(draft.id)} (send later with `tmail draft send {draft.id}`)")
        return 0

    signature = "" if no_signature else cfg_store.get_signature(account.name)
    max_bytes = int(max_size_mb * 1024 * 1024) if max_size_mb is not None else None

    msg, att_infos = build_message(
        from_addr=account.formatted_from(),
        to=to,
        cc=cc,
        subject=subject,
        body=body,
        reply_to=reply_to,
        in_reply_to=in_reply_to,
        references=references,
        content_type=content_type,
        signature=signature,
        attachments=attachments,
        inline_images=inline_images,
        zip_attachments=zip_attachments,
        extra_attachments=extra_attachments,
        max_attachment_bytes=max_bytes,
    )

    if dry_run or confirm:
        print(
            format_preview(
                account=account,
                to=to,
                cc=cc,
                bcc=bcc,
                subject=subject,
                body=body,
                content_type=content_type,
                attachments=att_infos,
                signature=signature,
            )
        )

    if dry_run:
        info("Dry run enabled — email was NOT sent.")
        return 0

    if confirm:
        choice = input("Send this message? [Y]es / [d]raft / [n]o: ").strip().lower()
        if choice in ("d", "draft"):
            draft = draft_store.save(
                to=to,
                cc=cc,
                bcc=bcc,
                subject=subject,
                body=body,
                attachments=list(attachments),
                account=account.name,
                content_type=content_type,
                reply_to=reply_to,
                use_signature=not no_signature,
            )
            ok(f"Saved draft {bold(draft.id)}")
            return 0
        if choice not in ("", "y", "yes"):
            info("Cancelled.")
            return 0

    envelope = [*to, *cc, *bcc]
    try:
        send_email(account=account, message=msg, envelope_recipients=envelope)
    except (MailError, ConfigError) as exc:
        history_store.append(
            account=account.name,
            from_addr=account.email,
            to=to,
            cc=cc,
            bcc_count=len(bcc),
            subject=subject,
            attachments=list(attachments),
            status="failed",
            error=str(exc),
        )
        raise

    history_store.append(
        account=account.name,
        from_addr=account.email,
        to=to,
        cc=cc,
        bcc_count=len(bcc),
        subject=subject,
        attachments=list(attachments),
        status="sent",
    )
    att_note = f" with {len(att_infos)} attachment(s)" if att_infos else ""
    ok(f"Sent to {', '.join(to)}{att_note} from {account.email}.")
    return 0


def cmd_send(args: argparse.Namespace) -> int:
    cfg_store = ConfigStore()
    tpl_store = TemplateStore(cfg_store.config_dir)

    to_raw: List[str] = list(args.to or [])
    cc_raw: List[str] = list(args.cc or [])
    bcc_raw: List[str] = list(args.bcc or [])
    subject: str = args.subject or ""
    body: str = ""
    content_type = "plain"
    attachments: List[str] = list(args.attach or [])

    if args.template:
        tpl = tpl_store.get(args.template)
        if tpl is None:
            raise ConfigError(f"Template '{args.template}' not found.")
        variables = parse_var_pairs(args.var or [])
        tpl_subject, tpl_body = tpl.render(variables)
        if not subject:
            subject = tpl_subject
        body = tpl_body
        content_type = tpl.content_type

    if args.body_file:
        p = Path(args.body_file).expanduser()
        if not p.is_file():
            raise MailError(f"Body file not found: {args.body_file}")
        body = p.read_text(encoding="utf-8")
    elif args.body is not None:
        body = args.body
    elif not body:
        piped = _read_piped_stdin()
        if piped is not None:
            body = piped

    if args.html:
        content_type = "html"
    elif args.markdown:
        content_type = "markdown"

    if args.edit:
        composed = compose_in_editor(
            to=to_raw,
            cc=cc_raw,
            bcc=bcc_raw,
            subject=subject,
            attachments=attachments,
            body=body,
        )
        to_raw = composed.to
        cc_raw = composed.cc
        bcc_raw = composed.bcc
        subject = composed.subject
        attachments = composed.attachments
        body = composed.body

    if not to_raw:
        raise MailError("Missing recipient. Provide -t/--to or use `tmail compose`.")
    if not subject and not args.draft:
        warn("Sending with an empty subject.")

    return _execute_send(
        account_name=args.account,
        to_raw=to_raw,
        cc_raw=cc_raw,
        bcc_raw=bcc_raw,
        subject=subject,
        body=body,
        attachments=attachments,
        content_type=content_type,
        reply_to=args.reply_to or "",
        no_signature=args.no_signature,
        dry_run=args.dry_run,
        save_draft=args.draft,
        max_size_mb=args.max_size_mb,
        confirm=args.confirm,
        inline_images=args.inline or (),
        zip_attachments=args.zip,
    )


def cmd_compose(args: argparse.Namespace) -> int:
    if args.edit:
        composed = compose_in_editor(
            to=args.to or (),
            cc=args.cc or (),
            bcc=args.bcc or (),
            subject=args.subject or "",
            attachments=args.attach or (),
        )
    else:
        composed = compose_interactive(
            to=args.to or (),
            cc=args.cc or (),
            bcc=args.bcc or (),
            subject=args.subject or "",
            attachments=args.attach or (),
        )

    content_type = "html" if args.html else ("markdown" if args.markdown else "plain")
    return _execute_send(
        account_name=args.account,
        to_raw=composed.to,
        cc_raw=composed.cc,
        bcc_raw=composed.bcc,
        subject=composed.subject,
        body=composed.body,
        attachments=composed.attachments,
        content_type=content_type,
        reply_to=args.reply_to or "",
        no_signature=args.no_signature,
        dry_run=args.dry_run,
        save_draft=args.draft,
        max_size_mb=args.max_size_mb,
        confirm=not args.yes and not args.dry_run and not args.draft,
    )


# ---------------------------------------------------------------------------
# fetch & read (IMAP)
# ---------------------------------------------------------------------------

def cmd_fetch(args: argparse.Namespace) -> int:
    store = ConfigStore()
    account = store.get_account(args.account)

    if args.folders:
        folders = list_folders(account)
        if args.json:
            print(json.dumps(folders, indent=2))
            return 0
        if not folders:
            info("No folders returned by IMAP server.")
            return 0
        for name in folders:
            print(sanitize_terminal_text(name))
        return 0

    emails = fetch_emails(
        account,
        count=args.count,
        folder=args.folder,
        unread=args.unread,
        from_filter=args.from_filter or "",
        search_query=args.search or "",
        with_body=args.with_body,
        preview_chars=args.preview,
    )
    save_fetch_cache(account.name, args.folder, emails, store.config_dir)

    if args.json:
        print(
            json.dumps(
                [{"index": idx, **e.to_dict()} for idx, e in enumerate(emails, start=1)],
                indent=2,
            )
        )
        return 0

    if not emails:
        info(f"No messages found in {args.folder} for {account.email}.")
        return 0

    if args.with_body:
        print(bold(f"{account.email} — {sanitize_terminal_text(args.folder)} (showing {len(emails)})"))
        for idx, e in enumerate(emails, start=1):
            flag = ("U" if not e.seen else " ") + ("*" if e.flagged else " ")
            flag_str = flag.strip() or "-"
            print(bold(f"─── #{idx} (UID {e.uid}, {flag_str}) ───────────────────────────"))
            print(f"{cyan('From:')}     {sanitize_terminal_text(e.sender)}")
            if e.to:
                print(f"{cyan('To:')}       {sanitize_terminal_text(e.to)}")
            if e.cc:
                print(f"{cyan('Cc:')}       {sanitize_terminal_text(e.cc)}")
            print(f"{cyan('Date:')}     {sanitize_terminal_text(e.date) or '-'}")
            print(f"{cyan('Subject:')}  {sanitize_terminal_text(e.subject)}")
            if e.attachments:
                att_str = ", ".join(
                    f"{sanitize_terminal_text(str(att['filename']))} ({format_size(int(att.get('size', 0)))})"
                    for att in e.attachments
                )
                print(f"{cyan('Attach:')}   {att_str}")
            print(dim("─────────────────────────────────────────────────"))
            safe_body = sanitize_terminal_text(e.body_text or "", allow_newlines=True)
            print(safe_body if safe_body else dim("(empty body)"))
            print()
        print(dim("Quick actions: tmail read 1  |  tmail reply 1  |  tmail forward 1 -t ...  |  tmail archive 1"))
        return 0

    rows = []
    include_preview = args.preview is not None
    for idx, e in enumerate(emails, start=1):
        flag = ("U" if not e.seen else " ") + ("*" if e.flagged else " ")
        row = [
            str(idx),
            e.uid,
            flag.strip() or "-",
            sanitize_terminal_text(e.date) or "-",
            _truncate(sanitize_terminal_text(e.sender), 28),
            _truncate(sanitize_terminal_text(e.subject), 44),
            format_size(e.size) if e.size else "-",
        ]
        if include_preview:
            safe_prev = sanitize_terminal_text(e.preview or "")
            row.append(_truncate(safe_prev, 48) if safe_prev else "-")
        rows.append(row)

    headers = ["#", "UID", "FL", "DATE", "FROM", "SUBJECT", "SIZE"]
    if include_preview:
        headers.append("PREVIEW")

    print(bold(f"{account.email} — {args.folder} (showing {len(emails)})"))
    print(format_table(headers, rows))
    print(dim("Quick actions: tmail read 1  |  tmail reply 1  |  tmail forward 1 -t ...  |  tmail archive 1"))
    return 0


def cmd_read(args: argparse.Namespace) -> int:
    store = ConfigStore()
    account = store.get_account(args.account)
    uid, folder = resolve_message_ref(
        args.uid,
        account_name=account.name,
        folder=args.folder,
        config_dir=store.config_dir,
    )

    msg = read_email(
        account,
        uid,
        folder=folder,
        mark_read=args.mark_read,
    )

    if args.json:
        print(json.dumps(msg.to_dict(), indent=2))
    else:
        print(bold("─── Email ───────────────────────────────────────"))
        print(f"{cyan('UID:')}      {msg.uid} ({sanitize_terminal_text(folder)})")
        print(f"{cyan('From:')}     {sanitize_terminal_text(msg.sender)}")
        if msg.to:
            print(f"{cyan('To:')}       {sanitize_terminal_text(msg.to)}")
        if msg.cc:
            print(f"{cyan('Cc:')}       {sanitize_terminal_text(msg.cc)}")
        print(f"{cyan('Date:')}     {sanitize_terminal_text(msg.date)}")
        print(f"{cyan('Subject:')}  {sanitize_terminal_text(msg.subject)}")
        if msg.attachments:
            safe_atts = ", ".join(sanitize_terminal_text(a) for a in msg.attachments)
            print(f"{cyan('Attach:')}   {safe_atts}")
        print(dim("─────────────────────────────────────────────────"))
        safe_body = sanitize_terminal_text(msg.body_text, allow_newlines=True)
        print(safe_body if safe_body else dim("(empty body)"))
        print(bold("─────────────────────────────────────────────────"))

    if args.save_attachments is not None:
        if not msg.attachments:
            info("This message has no attachments.")
        else:
            out_dir = Path(args.save_attachments)
            saved = msg.save_attachments(out_dir)
            ok(f"Saved {len(saved)} attachment(s) to {out_dir.expanduser().resolve()}:")
            for p in saved:
                print(f"  - {p.name}")

    return 0


def _resolve_id_list(
    refs: Sequence[str],
    account_name: str,
    folder_override: Optional[str],
    config_dir: Path,
) -> Tuple[List[str], str]:
    uids: List[str] = []
    chosen_folder = folder_override or "INBOX"
    for ref in refs:
        uid, resolved_folder = resolve_message_ref(
            ref,
            account_name=account_name,
            folder=folder_override,
            config_dir=config_dir,
        )
        uids.append(uid)
        if not folder_override:
            chosen_folder = resolved_folder
    return uids, chosen_folder


def cmd_reply(args: argparse.Namespace) -> int:
    store = ConfigStore()
    account = store.get_account(args.account)
    uid, folder = resolve_message_ref(
        args.uid,
        account_name=account.name,
        folder=args.folder,
        config_dir=store.config_dir,
    )
    orig = read_email(account, uid, folder=folder)

    target = orig.reply_to or orig.sender
    to_raw = [target]
    cc_raw: List[str] = []

    if args.all:
        my_email = account.email.lower()
        target_addrs = {addr.lower() for _, addr in getaddresses([target]) if addr}
        for _, addr in getaddresses([orig.to, orig.cc]):
            if addr and addr.lower() != my_email and addr.lower() not in target_addrs:
                cc_raw.append(addr)

    subject = orig.subject if orig.subject.lower().startswith("re:") else f"Re: {orig.subject}"
    quoted = "\n".join(f"> {line}" for line in orig.body_text.splitlines())
    quote_block = "" if args.no_quote else f"\n\nOn {orig.date}, {orig.sender} wrote:\n{quoted}"

    body = ""
    if args.body_file:
        p = Path(args.body_file).expanduser()
        if not p.is_file():
            raise MailError(f"Body file not found: {args.body_file}")
        body = p.read_text(encoding="utf-8") + quote_block
    elif args.body is not None:
        body = args.body + quote_block
    else:
        piped = _read_piped_stdin()
        if piped is not None:
            body = piped.rstrip() + quote_block

    attachments = list(args.attach or [])
    if args.edit or not body.strip():
        composed = compose_in_editor(
            to=to_raw,
            cc=cc_raw,
            subject=subject,
            attachments=attachments,
            body=body or quote_block,
        )
        to_raw = composed.to
        cc_raw = composed.cc
        subject = composed.subject
        attachments = composed.attachments
        body = composed.body

    refs = " ".join(x for x in (orig.references, orig.message_id) if x).strip()
    content_type = "markdown" if args.markdown else "plain"

    return _execute_send(
        account_name=account.name,
        to_raw=to_raw,
        cc_raw=cc_raw,
        bcc_raw=[],
        subject=subject,
        body=body,
        attachments=attachments,
        content_type=content_type,
        reply_to="",
        no_signature=args.no_signature,
        dry_run=args.dry_run,
        save_draft=args.draft,
        max_size_mb=args.max_size_mb,
        confirm=args.confirm,
        in_reply_to=orig.message_id,
        references=refs,
    )


def cmd_forward(args: argparse.Namespace) -> int:
    store = ConfigStore()
    account = store.get_account(args.account)
    uid, folder = resolve_message_ref(
        args.uid,
        account_name=account.name,
        folder=args.folder,
        config_dir=store.config_dir,
    )
    orig = read_email(account, uid, folder=folder)

    to_raw = list(args.to or [])
    cc_raw = list(args.cc or [])
    bcc_raw = list(args.bcc or [])
    subject = orig.subject if orig.subject.lower().startswith("fwd:") else f"Fwd: {orig.subject}"

    fwd_block = (
        "\n\n---------- Forwarded message ----------\n"
        f"From: {orig.sender}\n"
        f"Date: {orig.date}\n"
        f"Subject: {orig.subject}\n"
        f"To: {orig.to}\n\n"
        f"{orig.body_text}"
    )

    intro = ""
    if args.body_file:
        p = Path(args.body_file).expanduser()
        if not p.is_file():
            raise MailError(f"Body file not found: {args.body_file}")
        intro = p.read_text(encoding="utf-8")
    elif args.body is not None:
        intro = args.body
    else:
        piped = _read_piped_stdin()
        if piped is not None:
            intro = piped.rstrip()

    body = f"{intro}{fwd_block}" if intro else fwd_block.lstrip("\n")
    attachments = list(args.attach or [])

    if args.edit or not to_raw:
        composed = compose_in_editor(
            to=to_raw,
            cc=cc_raw,
            bcc=bcc_raw,
            subject=subject,
            attachments=attachments,
            body=body,
        )
        to_raw = composed.to
        cc_raw = composed.cc
        bcc_raw = composed.bcc
        subject = composed.subject
        attachments = composed.attachments
        body = composed.body

    if not to_raw:
        raise MailError("Missing forward recipient. Provide -t/--to or use --edit.")

    extra_atts = () if args.no_original_attachments else orig.attachment_payloads()
    content_type = "markdown" if args.markdown else "plain"

    return _execute_send(
        account_name=account.name,
        to_raw=to_raw,
        cc_raw=cc_raw,
        bcc_raw=bcc_raw,
        subject=subject,
        body=body,
        attachments=attachments,
        content_type=content_type,
        reply_to="",
        no_signature=args.no_signature,
        dry_run=args.dry_run,
        save_draft=args.draft,
        max_size_mb=args.max_size_mb,
        confirm=args.confirm,
        extra_attachments=extra_atts,
    )


def cmd_mark(args: argparse.Namespace) -> int:
    store = ConfigStore()
    account = store.get_account(args.account)
    uids, folder = _resolve_id_list(args.ids, account.name, args.folder, store.config_dir)

    read_flag: Optional[bool] = True if args.read else (False if args.unread else None)
    star_flag: Optional[bool] = True if args.star else (False if args.unstar else None)
    count = mark_emails(account, uids, folder=folder, read=read_flag, star=star_flag)
    ok(f"Updated flags on {count} message(s) in {folder}.")
    return 0


def cmd_move(args: argparse.Namespace) -> int:
    store = ConfigStore()
    account = store.get_account(args.account)
    uids, folder = _resolve_id_list(args.ids, account.name, args.folder, store.config_dir)
    count = move_emails(account, uids, args.dest, folder=folder)
    ok(f"Moved {count} message(s) from {folder} -> {args.dest}.")
    return 0


def cmd_archive(args: argparse.Namespace) -> int:
    store = ConfigStore()
    account = store.get_account(args.account)
    uids, folder = _resolve_id_list(args.ids, account.name, args.folder, store.config_dir)
    count, dest = archive_emails(account, uids, folder=folder, archive_folder=args.dest)
    ok(f"Archived {count} message(s) -> {dest}.")
    return 0


def cmd_delete(args: argparse.Namespace) -> int:
    store = ConfigStore()
    account = store.get_account(args.account)
    uids, folder = _resolve_id_list(args.ids, account.name, args.folder, store.config_dir)
    count, dest = delete_emails(
        account,
        uids,
        folder=folder,
        permanent=args.permanent,
        trash_folder=args.trash_folder,
    )
    ok(f"Deleted {count} message(s) ({dest}).")
    return 0


def cmd_watch(args: argparse.Namespace) -> int:
    store = ConfigStore()
    account = store.get_account(args.account)
    if not args.json:
        info(f"Watching {account.email} ({args.folder}) every {args.interval}s... Press Ctrl+C to stop.")
    return watch_inbox(
        account,
        folder=args.folder,
        interval=args.interval,
        once=args.once,
        notify=args.notify,
        exec_cmd=args.exec_cmd or "",
        as_json=args.json,
    )


def cmd_tui(args: argparse.Namespace) -> int:
    store = ConfigStore()
    account = store.get_account(args.account)
    return launch_tui(account, folder=args.folder, count=args.count, cfg_store=store)


def cmd_oauth(args: argparse.Namespace) -> int:
    store = ConfigStore()
    action = args.oauth_action

    if action == "login":
        acct = store.get_account(args.account)
        provider = args.provider
        if not provider:
            host = acct.smtp_host.lower()
            provider = "gmail" if "gmail" in host else ("outlook" if "office365" in host or "outlook" in host else "custom")
        client_secret = args.client_secret or ""
        if client_secret:
            warn(
                "Passing --client-secret on the command line exposes it to shell history and process lists; "
                "prefer --prompt-client-secret or TMAIL_OAUTH_CLIENT_SECRET."
            )
        elif os.environ.get("TMAIL_OAUTH_CLIENT_SECRET"):
            client_secret = os.environ["TMAIL_OAUTH_CLIENT_SECRET"]
        elif getattr(args, "prompt_client_secret", False):
            client_secret = getpass.getpass("OAuth2 Client Secret (hidden): ")
        bundle = run_oauth_login(
            provider=provider,
            client_id=args.client_id,
            client_secret=client_secret,
            auth_url=args.auth_url or "",
            token_url=args.token_url or "",
            scope=args.scope or "",
            no_browser=args.no_browser,
        )
        vault_pass: Optional[str] = None
        if not detect_os_keyring_backend():
            vault_pass = _prompt_new_vault_passphrase()
        backend = save_oauth_bundle(acct.secret_key(), bundle, store.config_dir, vault_passphrase=vault_pass)
        acct.password_mode = "oauth2"
        acct.password = ""
        store.save_account(acct)
        ok(f"Saved OAuth2 token for {acct.email} in {os_keyring_label(backend) if backend != 'encrypted-vault' else 'encrypted vault'}.")
        ok(f"Account '{acct.name}' is now configured for XOAUTH2 (SMTP + IMAP).")
        return 0

    if action == "status":
        acct = store.get_account(args.account)
        bundle = load_oauth_bundle(acct.secret_key(), store.config_dir, allow_prompt=False)
        if not bundle:
            info(f"No OAuth2 token stored for {acct.email} (auth mode: {acct.password_mode}).")
            return 0
        ok(
            f"OAuth2 active for {acct.email} (provider: {bundle.get('provider')}, "
            f"refresh_token: {'yes' if bundle.get('refresh_token') else 'no'})."
        )
        return 0

    if action == "revoke":
        acct = store.get_account(args.account)
        purge_all_stored_secrets(oauth_secret_key(acct.secret_key()), store.config_dir)
        ok(f"Removed stored OAuth2 token for {acct.email}.")
        return 0

    return 1


def cmd_completion(args: argparse.Namespace) -> int:
    print(generate_completion(args.shell))
    return 0


def cmd_complete_helper(args: argparse.Namespace) -> int:
    store = ConfigStore()
    kind = args.kind
    if kind == "contacts":
        for c in ContactStore(store.config_dir).list_all():
            print(c.alias)
    elif kind == "templates":
        for t in TemplateStore(store.config_dir).list_all():
            print(t.name)
    elif kind == "accounts":
        for a in store.list_accounts():
            print(a.name)
    elif kind == "drafts":
        for d in DraftStore(store.config_dir).list_all():
            print(d.id)
    return 0


# ---------------------------------------------------------------------------
# account subcommands
# ---------------------------------------------------------------------------

def cmd_account(args: argparse.Namespace) -> int:
    store = ConfigStore()
    action = args.account_action

    if action == "list":
        accounts = store.list_accounts()
        if not accounts:
            info("No accounts configured. Run `tmail init`.")
            return 0
        default = store.get_default_account_name()
        rows = []
        for a in accounts:
            marker = "*" if a.name == default else ""
            imap_host, imap_port, _ = a.effective_imap()
            imap_str = f"{imap_host}:{imap_port}" if imap_host else "-"
            rows.append([f"{marker}{a.name}", a.email, f"{a.smtp_host}:{a.smtp_port}", imap_str, a.password_mode])
        print(format_table(["ACCOUNT", "EMAIL", "SMTP", "IMAP", "AUTH"], rows))
        return 0

    if action == "use":
        store.set_default_account(args.name)
        ok(f"Default account set to '{args.name}'.")
        return 0

    if action == "show":
        acct = store.get_account(args.name)
        data = acct.to_dict()
        if data.get("password"):
            data["password"] = "********"
        print(json.dumps(data, indent=2))
        return 0

    if action == "remove":
        if store.remove_account(args.name):
            ok(f"Removed account '{args.name}'.")
            return 0
        err(f"Account '{args.name}' not found.")
        return 1

    if action == "test":
        acct = store.get_account(args.name)
        info(f"Testing {acct.email} ({acct.smtp_host}:{acct.smtp_port}, {acct.security})...")
        result = test_smtp_connection(acct)
        ok(f"Account '{acct.name}' ({acct.email}) OK: {result}")
        return 0

    if action == "set-password":
        acct = store.get_account(args.name)
        use_vault = bool(getattr(args, "vault", False))
        keyring_backend = detect_os_keyring_backend()
        target_mode = "vault" if (use_vault or not keyring_backend) else "keyring"

        entered = getpass.getpass(f"New app password / password for {acct.email} (hidden): ")
        cleaned = normalize_secret(entered, acct.smtp_host)
        if not cleaned:
            raise ConfigError("Password cannot be empty.")

        if target_mode == "keyring":
            backend_used = store_keyring_secret(acct.secret_key(), cleaned, store.config_dir)
            acct.password_mode = "keyring"
            acct.password = ""
            store.save_account(acct)
            remove_env_var(acct.effective_env_var(), store.config_dir)
            ok(f"Updated password for {acct.email} in {os_keyring_label(backend_used)}.")
        else:
            vault_pass = _prompt_new_vault_passphrase()
            vpath = store_vault_secret(acct.secret_key(), cleaned, vault_pass, store.config_dir)
            acct.password_mode = "vault"
            acct.password = ""
            store.save_account(acct)
            remove_env_var(acct.effective_env_var(), store.config_dir)
            ok(f"Updated encrypted password for {acct.email} in {vpath}.")
        return 0

    if action == "secure":
        accounts = [store.get_account(args.name)] if args.name else store.list_accounts()
        if not accounts:
            info("No accounts configured.")
            return 0
        use_vault = bool(getattr(args, "vault", False))
        keyring_backend = detect_os_keyring_backend()
        target_mode = "vault" if (use_vault or not keyring_backend) else "keyring"
        dot_env = load_env_file(store.config_dir)
        vault_pass: Optional[str] = None
        migrated = 0

        for acct in accounts:
            legacy_secret = ""
            source = ""
            if acct.password:
                legacy_secret = normalize_secret(acct.password, acct.smtp_host)
                source = "config.json"
            elif acct.effective_env_var() in dot_env:
                legacy_secret = normalize_secret(dot_env[acct.effective_env_var()], acct.smtp_host)
                source = ".env"
            elif "TMAIL_PASSWORD" in dot_env and acct.password_mode == "env":
                legacy_secret = normalize_secret(dot_env["TMAIL_PASSWORD"], acct.smtp_host)
                source = ".env"

            if not legacy_secret:
                continue

            if target_mode == "keyring":
                backend_used = store_keyring_secret(acct.secret_key(), legacy_secret, store.config_dir)
                acct.password_mode = "keyring"
                acct.password = ""
                store.save_account(acct)
                remove_env_var(acct.effective_env_var(), store.config_dir)
                ok(f"Migrated {acct.email} from plaintext {source} -> {os_keyring_label(backend_used)}.")
            else:
                if vault_pass is None:
                    vault_pass = _prompt_new_vault_passphrase()
                vpath = store_vault_secret(acct.secret_key(), legacy_secret, vault_pass, store.config_dir)
                acct.password_mode = "vault"
                acct.password = ""
                store.save_account(acct)
                remove_env_var(acct.effective_env_var(), store.config_dir)
                ok(f"Migrated {acct.email} from plaintext {source} -> encrypted vault ({vpath}).")
            migrated += 1

        if migrated == 0:
            ok("No plaintext passwords found to migrate. Your accounts are already clean.")
        return 0

    return 1


# ---------------------------------------------------------------------------
# contact subcommands
# ---------------------------------------------------------------------------

def cmd_contact(args: argparse.Namespace) -> int:
    store = ContactStore()
    action = args.contact_action

    if action == "add":
        contact = store.add(args.alias, args.emails, name=args.name or "")
        ok(f"Saved contact '{contact.alias}' -> {', '.join(contact.formatted_addresses())}")
        return 0

    if action == "list":
        contacts = store.list_all()
        if not contacts:
            info("No contacts saved. Add one with `tmail contact add mom mom@example.com`.")
            return 0
        rows = [[c.alias, c.name or "-", ", ".join(c.emails)] for c in contacts]
        print(format_table(["ALIAS", "NAME", "EMAIL(S)"], rows))
        return 0

    if action == "search":
        contacts = store.search(args.query)
        if not contacts:
            info(f"No contacts matching '{args.query}'.")
            return 0
        rows = [[c.alias, c.name or "-", ", ".join(c.emails)] for c in contacts]
        print(format_table(["ALIAS", "NAME", "EMAIL(S)"], rows))
        return 0

    if action == "remove":
        if store.remove(args.alias):
            ok(f"Removed contact '{args.alias}'.")
            return 0
        err(f"Contact '{args.alias}' not found.")
        return 1

    return 1


# ---------------------------------------------------------------------------
# template subcommands
# ---------------------------------------------------------------------------

def cmd_template(args: argparse.Namespace) -> int:
    store = TemplateStore()
    action = args.template_action

    if action == "add":
        body = ""
        if args.file:
            p = Path(args.file).expanduser()
            if not p.is_file():
                raise MailError(f"Template body file not found: {args.file}")
            body = p.read_text(encoding="utf-8")
        elif args.body is not None:
            body = args.body
        elif args.edit:
            body = open_text_in_editor("", suffix=".txt")
        else:
            piped = _read_piped_stdin()
            if piped is not None:
                body = piped
            else:
                raise MailError("Provide --body, --file, --edit, or pipe body via stdin.")

        ctype = "html" if args.html else ("markdown" if args.markdown else "plain")
        tpl = store.add(args.name, subject=args.subject, body=body, content_type=ctype)
        vars_str = ", ".join(sorted(tpl.variables())) or "none"
        ok(f"Saved template '{tpl.name}' (variables: {vars_str})")
        return 0

    if action == "list":
        templates = store.list_all()
        if not templates:
            info("No templates saved. Add one with `tmail template add ...`.")
            return 0
        rows = [
            [t.name, t.content_type, t.subject, ", ".join(sorted(t.variables())) or "-"]
            for t in templates
        ]
        print(format_table(["NAME", "FORMAT", "SUBJECT", "VARIABLES"], rows))
        return 0

    if action == "show":
        tpl = store.get(args.name)
        if not tpl:
            err(f"Template '{args.name}' not found.")
            return 1
        print(f"{cyan('Name:')}      {tpl.name}")
        print(f"{cyan('Format:')}    {tpl.content_type}")
        print(f"{cyan('Subject:')}   {tpl.subject}")
        print(f"{cyan('Variables:')} {', '.join(sorted(tpl.variables())) or 'none'}")
        print(dim("─────────────────────────────────────────────────"))
        print(tpl.body)
        return 0

    if action == "remove":
        if store.remove(args.name):
            ok(f"Removed template '{args.name}'.")
            return 0
        err(f"Template '{args.name}' not found.")
        return 1

    return 1


# ---------------------------------------------------------------------------
# signature subcommands
# ---------------------------------------------------------------------------

def cmd_signature(args: argparse.Namespace) -> int:
    store = ConfigStore()
    action = args.signature_action

    if action == "set":
        if args.file:
            p = Path(args.file).expanduser()
            if not p.is_file():
                raise MailError(f"Signature file not found: {args.file}")
            text = p.read_text(encoding="utf-8")
        elif args.text is not None:
            text = args.text
        elif args.edit:
            current = store.get_signature(args.account)
            text = open_text_in_editor(current, suffix=".txt")
        else:
            piped = _read_piped_stdin()
            if piped is not None:
                text = piped
            else:
                raise MailError("Provide --text, --file, --edit, or pipe text via stdin.")
        store.set_signature(text.strip(), account_name=args.account)
        scope = f"account '{args.account}'" if args.account else "default"
        ok(f"Updated {scope} signature.")
        return 0

    if action == "show":
        sig = store.get_signature(args.account)
        if not sig:
            info("No signature configured.")
            return 0
        print(sig)
        return 0

    if action == "clear":
        store.set_signature("", account_name=args.account)
        scope = f"account '{args.account}'" if args.account else "default"
        ok(f"Cleared {scope} signature.")
        return 0

    return 1


# ---------------------------------------------------------------------------
# draft subcommands
# ---------------------------------------------------------------------------

def cmd_draft(args: argparse.Namespace) -> int:
    store = DraftStore()
    action = args.draft_action

    if action == "list":
        drafts = store.list_all()
        if not drafts:
            info("No saved drafts.")
            return 0
        rows = [
            [d.id, d.created_at, ", ".join(d.to), d.subject or "(no subject)", str(len(d.attachments))]
            for d in drafts
        ]
        print(format_table(["ID", "CREATED", "TO", "SUBJECT", "FILES"], rows))
        return 0

    if action == "show":
        draft = store.get(args.id)
        if not draft:
            err(f"Draft '{args.id}' not found.")
            return 1
        print(f"{cyan('ID:')}      {draft.id}")
        print(f"{cyan('Created:')} {draft.created_at}")
        print(f"{cyan('Account:')} {draft.account or '(default)'}")
        print(f"{cyan('To:')}      {', '.join(draft.to)}")
        if draft.cc:
            print(f"{cyan('Cc:')}      {', '.join(draft.cc)}")
        if draft.bcc:
            print(f"{cyan('Bcc:')}     {', '.join(draft.bcc)}")
        print(f"{cyan('Subject:')} {draft.subject}")
        if draft.attachments:
            print(f"{cyan('Attach:')}  {', '.join(draft.attachments)}")
        print(dim("─────────────────────────────────────────────────"))
        print(draft.body)
        return 0

    if action == "send":
        draft = store.get(args.id)
        if not draft:
            err(f"Draft '{args.id}' not found.")
            return 1
        code = _execute_send(
            account_name=args.account or draft.account or None,
            to_raw=draft.to,
            cc_raw=draft.cc,
            bcc_raw=draft.bcc,
            subject=draft.subject,
            body=draft.body,
            attachments=draft.attachments,
            content_type=draft.content_type,
            reply_to=draft.reply_to,
            no_signature=not draft.use_signature,
            dry_run=args.dry_run,
            save_draft=False,
            max_size_mb=args.max_size_mb,
        )
        if code == 0 and not args.dry_run and not args.keep:
            store.remove(draft.id)
        return code

    if action == "remove":
        if store.remove(args.id):
            ok(f"Removed draft '{args.id}'.")
            return 0
        err(f"Draft '{args.id}' not found.")
        return 1

    return 1


# ---------------------------------------------------------------------------
# history & doctor
# ---------------------------------------------------------------------------

def cmd_history(args: argparse.Namespace) -> int:
    store = HistoryStore()
    if args.clear:
        store.clear()
        ok("Cleared sent history.")
        return 0

    entries = store.recent(limit=args.limit)
    if args.json:
        print(json.dumps([e.to_dict() for e in entries], indent=2))
        return 0

    if not entries:
        info("No send history yet.")
        return 0

    rows = [
        [
            e.timestamp,
            e.status,
            e.from_addr or e.account,
            ", ".join(e.to),
            e.subject or "(no subject)",
            str(len(e.attachments)),
        ]
        for e in entries
    ]
    print(format_table(["TIME (UTC)", "STATUS", "FROM", "TO", "SUBJECT", "FILES"], rows))
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    store = ConfigStore()
    env_file = get_env_file(store.config_dir)
    v_file = vault_file_path(store.config_dir)
    print(bold(f"t-mail v{__version__} diagnostics"))
    print(f"Python:         {sys.version.split()[0]} ({sys.executable})")
    print(f"Platform:       {sys.platform} (Termux: {'yes' if is_termux() else 'no'})")
    print(f"Secret backend: {os_keyring_label()}")
    ca_bundle = get_termux_ca_bundle()
    if is_termux():
        print(f"Termux CA:      {ca_bundle or 'not found (install ca-certificates)'}")
    print(f"Config dir:     {store.config_dir}")
    print(f"Config file:    {store.config_file} ({'exists' if store.config_file.exists() else 'not created yet'})")
    if v_file.exists():
        print(f"Encrypted vault:{' '}{v_file} (exists)")

    security_warnings = 0
    for path in (store.config_file, v_file, env_file):
        perm_warn = check_file_permissions(path)
        if perm_warn:
            warn(perm_warn)
            security_warnings += 1

    accounts = store.list_accounts()
    print(f"Accounts:       {len(accounts)} configured (default: {store.get_default_account_name() or 'none'})")

    for acct in accounts:
        if acct.password:
            warn(
                f"Account '{acct.name}' ({acct.email}) has a plaintext password in config.json. "
                f"Run `tmail account secure {acct.name}` to move it to encrypted storage."
            )
            security_warnings += 1

    if env_file.exists() and load_env_file(store.config_dir):
        warn(
            f"Legacy plaintext .env file detected at {env_file}. "
            "Run `tmail account secure` to migrate secrets to encrypted storage and delete .env."
        )
        security_warnings += 1

    if security_warnings == 0:
        ok("Security audit passed — no plaintext passwords on disk.")

    if args.test_smtp:
        if not accounts:
            warn("No accounts to test. Run `tmail init`.")
            return 1
        failed = False
        for acct in accounts:
            try:
                res = test_smtp_connection(acct, allow_prompt=False)
                ok(f"{acct.email}: {res}")
            except (MailError, ConfigError, SecretStoreError) as exc:
                err(f"{acct.email}: {exc}")
                failed = True
        return 1 if failed else 0

    return 0


# ---------------------------------------------------------------------------
# help command & Parser
# ---------------------------------------------------------------------------

def cmd_help(args: argparse.Namespace) -> int:
    topic = (args.topic or "").strip().lower()
    if not topic or topic == "overview":
        print(TOPIC_GUIDES["overview"])
        return 0
    if topic == "all":
        for key in ("overview", "examples", "auth", "termux"):
            print(TOPIC_GUIDES[key])
        return 0
    if topic in TOPIC_GUIDES:
        print(TOPIC_GUIDES[topic])
        return 0

    subparsers_map = getattr(args, "_subparsers_map", {})
    if topic in subparsers_map:
        subparsers_map[topic].print_help()
        return 0

    topics = ", ".join(sorted(list(TOPIC_GUIDES.keys()) + ["all"]))
    commands = ", ".join(sorted(subparsers_map.keys()))
    err(f"Unknown help topic '{topic}'.")
    info(f"Topics:   {topics}")
    info(f"Commands: {commands}")
    return 1


def build_parser() -> argparse.ArgumentParser:
    fmt = argparse.RawDescriptionHelpFormatter
    parser = argparse.ArgumentParser(
        prog="tmail",
        description=MAIN_DESCRIPTION,
        epilog=MAIN_EPILOG,
        formatter_class=fmt,
    )
    parser.add_argument("-V", "--version", action="version", version=f"t-mail {__version__}")
    parser.add_argument(
        "--help-all",
        action="store_true",
        help="Show the complete offline manual (overview, cookbook, auth, and Termux guide)",
    )

    sub = parser.add_subparsers(dest="command", metavar="<command>")

    # init
    p_init = sub.add_parser(
        "init",
        help="Interactive wizard to configure an email account",
        description="Configure SMTP + IMAP settings and password storage for an email account.",
        epilog=COMMAND_EPILOGS["init"],
        formatter_class=fmt,
    )
    p_init.add_argument("--account", help="Profile nickname for this account (e.g. gmail, work)")
    p_init.add_argument("--default", action="store_true", help="Set as default account")
    p_init.add_argument("--no-test", action="store_true", help="Skip SMTP connection test prompt")
    p_init.set_defaults(func=cmd_init)

    # send
    p_send = sub.add_parser(
        "send",
        help="Send an email directly from the command line",
        description="Send an email using flags, files, Markdown/HTML, piped stdin, templates, and attachments.",
        epilog=COMMAND_EPILOGS["send"],
        formatter_class=fmt,
    )
    p_send.add_argument("-t", "--to", action="append", help="Recipient email or contact alias (repeatable)")
    p_send.add_argument("-c", "--cc", action="append", help="CC recipient or alias (repeatable)")
    p_send.add_argument("-b", "--bcc", action="append", help="BCC recipient or alias (repeatable, hidden in headers)")
    p_send.add_argument("-s", "--subject", help="Email subject")
    p_send.add_argument("-m", "--body", help="Message body text (or pipe via stdin)")
    p_send.add_argument("-f", "--body-file", help="Read message body from a file")
    p_send.add_argument("-a", "--attach", action="append", help="Attach file path, glob pattern, or directory (repeatable)")
    p_send.add_argument("--inline", action="append", help="Embed inline CID image for HTML/Markdown emails (repeatable)")
    p_send.add_argument(
        "--zip",
        nargs="?",
        const="attachments.zip",
        default=None,
        metavar="NAME",
        help="Bundle attachments/folders into a single zip archive (default: attachments.zip)",
    )
    p_send.add_argument("--md", "--markdown", dest="markdown", action="store_true", help="Render body as Markdown (multipart plain+HTML)")
    p_send.add_argument("--html", action="store_true", help="Treat body as HTML with plain-text fallback")
    p_send.add_argument("--template", help="Use a saved template by name")
    p_send.add_argument("--var", action="append", help="Template variable in key=value format (repeatable)")
    p_send.add_argument("--account", help="Send from a specific configured account")
    p_send.add_argument("--reply-to", help="Set Reply-To header")
    p_send.add_argument("--no-signature", action="store_true", help="Do not append signature")
    p_send.add_argument("-e", "--edit", action="store_true", help="Open message in $EDITOR before sending")
    p_send.add_argument("--draft", action="store_true", help="Save as a local draft instead of sending")
    p_send.add_argument("--dry-run", action="store_true", help="Preview resolved message without sending")
    p_send.add_argument("--confirm", action="store_true", help="Preview and ask for confirmation before sending")
    p_send.add_argument("--max-size-mb", type=float, default=25.0, help="Max total attachment size in MB (default: 25)")
    p_send.set_defaults(func=cmd_send)

    # compose
    p_comp = sub.add_parser(
        "compose",
        help="Interactively compose an email in terminal or $EDITOR",
        description="Compose an email step-by-step via terminal prompts or inside $EDITOR (nano/vim).",
        epilog=COMMAND_EPILOGS["compose"],
        formatter_class=fmt,
    )
    p_comp.add_argument("-t", "--to", action="append", help="Prefill recipient(s)")
    p_comp.add_argument("-c", "--cc", action="append", help="Prefill CC recipient(s)")
    p_comp.add_argument("-b", "--bcc", action="append", help="Prefill BCC recipient(s)")
    p_comp.add_argument("-s", "--subject", help="Prefill subject")
    p_comp.add_argument("-a", "--attach", action="append", help="Prefill attachment(s)")
    p_comp.add_argument("-e", "--edit", action="store_true", help="Compose in $EDITOR instead of line prompts")
    p_comp.add_argument("--md", "--markdown", dest="markdown", action="store_true", help="Render body as Markdown")
    p_comp.add_argument("--html", action="store_true", help="Treat body as HTML")
    p_comp.add_argument("--account", help="Account profile to send from")
    p_comp.add_argument("--reply-to", help="Set Reply-To header")
    p_comp.add_argument("--no-signature", action="store_true", help="Do not append signature")
    p_comp.add_argument("--draft", action="store_true", help="Save directly as a draft")
    p_comp.add_argument("--dry-run", action="store_true", help="Preview without sending")
    p_comp.add_argument("-y", "--yes", action="store_true", help="Skip confirmation prompt")
    p_comp.add_argument("--max-size-mb", type=float, default=25.0, help="Max total attachment size in MB (default: 25)")
    p_comp.set_defaults(func=cmd_compose)

    # fetch (IMAP)
    p_fetch = sub.add_parser(
        "fetch",
        aliases=["inbox"],
        help="Fetch the latest emails via IMAP (e.g. `tmail fetch 20`)",
        description="Fetch headers for the latest N messages from an IMAP mailbox without marking them read.",
        epilog=COMMAND_EPILOGS["fetch"],
        formatter_class=fmt,
    )
    p_fetch.add_argument("count", nargs="?", type=int, default=20, help="Number of latest emails to fetch (default: 20)")
    p_fetch.add_argument("-f", "--folder", default="INBOX", help="IMAP mailbox/folder (default: INBOX)")
    p_fetch.add_argument("--unread", action="store_true", help="Only fetch unread messages")
    p_fetch.add_argument("--from", dest="from_filter", help="Filter by sender address/name")
    p_fetch.add_argument("--search", help="Filter messages matching text")
    p_fetch.add_argument("--folders", action="store_true", help="List available IMAP folders")
    p_fetch.add_argument(
        "--with-body",
        action="store_true",
        help="Include parsed email bodies and attachment metadata in a single IMAP fetch (uses BODY.PEEK)",
    )
    p_fetch.add_argument(
        "--preview",
        nargs="?",
        const=140,
        default=None,
        type=int,
        metavar="CHARS",
        help="Include a truncated plain-text body snippet (default: 140 chars; uses BODY.PEEK)",
    )
    p_fetch.add_argument("--account", help="Account profile to fetch from")
    p_fetch.add_argument("--json", action="store_true", help="Output results as JSON")
    p_fetch.set_defaults(func=cmd_fetch)

    # read (IMAP)
    p_read = sub.add_parser(
        "read",
        help="Read a fetched email by index or UID (e.g. `tmail read 1` or `tmail read 1042`)",
        description="Display a full message by fetch index (#1..#N) or IMAP UID and optionally download attachments.",
        epilog=COMMAND_EPILOGS["read"],
        formatter_class=fmt,
    )
    p_read.add_argument("uid", help="Message index (1 or #1 from last fetch) or numeric IMAP UID")
    p_read.add_argument("-f", "--folder", default=None, help="IMAP mailbox/folder (defaults to last fetched or INBOX)")
    p_read.add_argument("--mark-read", action="store_true", help="Mark the email as read on the server")
    p_read.add_argument(
        "--save-attachments",
        nargs="?",
        const=".",
        default=None,
        metavar="DIR",
        help="Save attachments to directory (default: current directory)",
    )
    p_read.add_argument("--account", help="Account profile to read from")
    p_read.add_argument("--json", action="store_true", help="Output message as JSON")
    p_read.set_defaults(func=cmd_read)

    # reply (IMAP + SMTP threading)
    p_reply = sub.add_parser(
        "reply",
        help="Reply to a fetched email with proper threading (e.g. `tmail reply 1`)",
        description="Reply to a message by fetch index or UID, preserving In-Reply-To & References headers.",
        epilog=COMMAND_EPILOGS["reply"],
        formatter_class=fmt,
    )
    p_reply.add_argument("uid", help="Message index (1 or #1) or numeric IMAP UID")
    p_reply.add_argument("--all", action="store_true", help="Reply to all original recipients (To + Cc)")
    p_reply.add_argument("-m", "--body", help="Reply body text (or pipe via stdin)")
    p_reply.add_argument("-f", "--body-file", help="Read reply body from file")
    p_reply.add_argument("-a", "--attach", action="append", help="Attach file path (repeatable)")
    p_reply.add_argument("--md", "--markdown", dest="markdown", action="store_true", help="Render reply as Markdown")
    p_reply.add_argument("-e", "--edit", action="store_true", help="Edit reply in $EDITOR")
    p_reply.add_argument("--no-quote", action="store_true", help="Do not quote the original message")
    p_reply.add_argument("--no-signature", action="store_true", help="Do not append signature")
    p_reply.add_argument("--folder", default=None, help="Source IMAP folder (defaults to last fetched or INBOX)")
    p_reply.add_argument("--account", help="Account profile")
    p_reply.add_argument("--draft", action="store_true", help="Save reply as a local draft")
    p_reply.add_argument("--dry-run", action="store_true", help="Preview reply without sending")
    p_reply.add_argument("--confirm", action="store_true", help="Confirm before sending")
    p_reply.add_argument("--max-size-mb", type=float, default=25.0, help="Max total attachment size in MB")
    p_reply.set_defaults(func=cmd_reply)

    # forward (IMAP + SMTP)
    p_fwd = sub.add_parser(
        "forward",
        help="Forward a fetched email (preserves attachments by default)",
        description="Forward a message by fetch index or UID to new recipients, carrying over attachments.",
        epilog=COMMAND_EPILOGS["forward"],
        formatter_class=fmt,
    )
    p_fwd.add_argument("uid", help="Message index (1 or #1) or numeric IMAP UID")
    p_fwd.add_argument("-t", "--to", action="append", help="Forward recipient email or alias (repeatable)")
    p_fwd.add_argument("-c", "--cc", action="append", help="CC recipient or alias (repeatable)")
    p_fwd.add_argument("-b", "--bcc", action="append", help="BCC recipient or alias (repeatable)")
    p_fwd.add_argument("-m", "--body", help="Optional intro note above forwarded message")
    p_fwd.add_argument("-f", "--body-file", help="Read intro note from file")
    p_fwd.add_argument("-a", "--attach", action="append", help="Extra attachment(s) to include")
    p_fwd.add_argument("--no-original-attachments", action="store_true", help="Do not forward original attachments")
    p_fwd.add_argument("--md", "--markdown", dest="markdown", action="store_true", help="Render body as Markdown")
    p_fwd.add_argument("-e", "--edit", action="store_true", help="Edit forwarded message in $EDITOR")
    p_fwd.add_argument("--no-signature", action="store_true", help="Do not append signature")
    p_fwd.add_argument("--folder", default=None, help="Source IMAP folder")
    p_fwd.add_argument("--account", help="Account profile")
    p_fwd.add_argument("--draft", action="store_true", help="Save as draft")
    p_fwd.add_argument("--dry-run", action="store_true", help="Preview without sending")
    p_fwd.add_argument("--confirm", action="store_true", help="Confirm before sending")
    p_fwd.add_argument("--max-size-mb", type=float, default=25.0, help="Max total attachment size in MB")
    p_fwd.set_defaults(func=cmd_forward)

    # mark
    p_mark = sub.add_parser(
        "mark",
        help="Mark messages read/unread or starred/unstarred",
        description="Update IMAP \\Seen and \\Flagged flags on one or more messages.",
        epilog=COMMAND_EPILOGS["mark"],
        formatter_class=fmt,
    )
    p_mark.add_argument("ids", nargs="+", help="One or more fetch indices (1 2) or UIDs")
    p_mark.add_argument("--read", action="store_true", help="Mark as read")
    p_mark.add_argument("--unread", action="store_true", help="Mark as unread")
    p_mark.add_argument("--star", action="store_true", help="Star / flag message")
    p_mark.add_argument("--unstar", action="store_true", help="Remove star / flag")
    p_mark.add_argument("-f", "--folder", default=None, help="Source IMAP folder")
    p_mark.add_argument("--account", help="Account profile")
    p_mark.set_defaults(func=cmd_mark)

    # move
    p_move = sub.add_parser(
        "move",
        help="Move messages to another IMAP folder",
        description="Move one or more messages to a destination IMAP mailbox.",
        epilog=COMMAND_EPILOGS["move"],
        formatter_class=fmt,
    )
    p_move.add_argument("ids", nargs="+", help="One or more fetch indices or UIDs")
    p_move.add_argument("-d", "--dest", required=True, help="Destination IMAP folder name")
    p_move.add_argument("-f", "--folder", default=None, help="Source IMAP folder")
    p_move.add_argument("--account", help="Account profile")
    p_move.set_defaults(func=cmd_move)

    # archive
    p_arch = sub.add_parser(
        "archive",
        help="Archive one or more messages",
        description="Move messages to Archive / [Gmail]/All Mail cleanly.",
        epilog=COMMAND_EPILOGS["archive"],
        formatter_class=fmt,
    )
    p_arch.add_argument("ids", nargs="+", help="One or more fetch indices or UIDs")
    p_arch.add_argument("-f", "--folder", default=None, help="Source IMAP folder")
    p_arch.add_argument("--dest", default=None, help="Override destination archive folder")
    p_arch.add_argument("--account", help="Account profile")
    p_arch.set_defaults(func=cmd_archive)

    # delete
    p_del = sub.add_parser(
        "delete",
        help="Move messages to Trash (or permanently expunge with --permanent)",
        description="Safely move messages to Trash, or permanently expunge with --permanent.",
        epilog=COMMAND_EPILOGS["delete"],
        formatter_class=fmt,
    )
    p_del.add_argument("ids", nargs="+", help="One or more fetch indices or UIDs")
    p_del.add_argument("-f", "--folder", default=None, help="Source IMAP folder")
    p_del.add_argument("--trash-folder", default=None, help="Override destination Trash folder")
    p_del.add_argument("--permanent", action="store_true", help="Permanently delete & expunge instead of Trash")
    p_del.add_argument("--account", help="Account profile")
    p_del.set_defaults(func=cmd_delete)

    # watch
    p_watch = sub.add_parser(
        "watch",
        help="Watch inbox for newly arriving mail (supports notifications & --exec hooks)",
        description="Monitor an IMAP folder for new emails with optional Termux/desktop notifications or shell hooks.",
        epilog=COMMAND_EPILOGS["watch"],
        formatter_class=fmt,
    )
    p_watch.add_argument("-f", "--folder", default="INBOX", help="IMAP folder to watch (default: INBOX)")
    p_watch.add_argument("--interval", type=int, default=30, help="Polling interval in seconds (default: 30)")
    p_watch.add_argument("--once", action="store_true", help="Check once and exit")
    p_watch.add_argument("--notify", action="store_true", help="Send native notifications (Termux/macOS/Linux)")
    p_watch.add_argument("--exec", dest="exec_cmd", help="Shell command to run on each new email (receives TMAIL_NEW_* env vars)")
    p_watch.add_argument("--account", help="Account profile")
    p_watch.add_argument("--json", action="store_true", help="Stream new messages as JSONL")
    p_watch.set_defaults(func=cmd_watch)

    # tui (strictly opt-in)
    p_tui = sub.add_parser(
        "tui",
        aliases=["ui"],
        help="Launch opt-in zero-dependency terminal inbox UI",
        description="Opt-in interactive inbox browser (never forced; all CLI commands remain stateless & wrapper-friendly).",
        epilog=COMMAND_EPILOGS["tui"],
        formatter_class=fmt,
    )
    p_tui.add_argument("-f", "--folder", default="INBOX", help="IMAP folder to open (default: INBOX)")
    p_tui.add_argument("-n", "--count", type=int, default=20, help="Number of recent messages to load (default: 20)")
    p_tui.add_argument("--account", help="Account profile")
    p_tui.set_defaults(func=cmd_tui)

    # oauth
    p_oauth = sub.add_parser(
        "oauth",
        help="Configure OAuth2 (XOAUTH2) login for Gmail / Microsoft 365",
        description="Zero-dependency OAuth 2.0 PKCE login and XOAUTH2 token management.",
        epilog=COMMAND_EPILOGS["oauth"],
        formatter_class=fmt,
    )
    sub_oauth = p_oauth.add_subparsers(dest="oauth_action", required=True)
    p_oa_login = sub_oauth.add_parser("login", help="Authorize account via browser OAuth2 PKCE flow")
    p_oa_login.add_argument("--account", help="Account profile name (default if omitted)")
    p_oa_login.add_argument("--provider", choices=[*OAUTH_PRESETS.keys(), "custom"], help="OAuth provider preset")
    p_oa_login.add_argument("--client-id", required=True, help="OAuth2 Client ID")
    p_oa_login.add_argument("--client-secret", help="OAuth2 Client Secret (prefer --prompt-client-secret or TMAIL_OAUTH_CLIENT_SECRET)")
    p_oa_login.add_argument("--prompt-client-secret", action="store_true", help="Prompt securely for OAuth2 Client Secret (avoids shell history)")
    p_oa_login.add_argument("--auth-url", help="Custom OAuth2 authorization URL")
    p_oa_login.add_argument("--token-url", help="Custom OAuth2 token URL")
    p_oa_login.add_argument("--scope", help="Custom OAuth2 space-separated scopes")
    p_oa_login.add_argument("--no-browser", action="store_true", help="Print URL without opening browser")
    p_oa_status = sub_oauth.add_parser("status", help="Show OAuth2 token status for an account")
    p_oa_status.add_argument("account", nargs="?", help="Account profile name")
    p_oa_revoke = sub_oauth.add_parser("revoke", help="Delete stored OAuth2 token for an account")
    p_oa_revoke.add_argument("account", nargs="?", help="Account profile name")
    p_oauth.set_defaults(func=cmd_oauth)

    # account
    p_acct = sub.add_parser(
        "account",
        help="Manage configured email accounts",
        description="List, switch, inspect, test, or remove configured email accounts.",
        epilog=COMMAND_EPILOGS["account"],
        formatter_class=fmt,
    )
    sub_acct = p_acct.add_subparsers(dest="account_action", required=True)
    sub_acct.add_parser("list", help="List configured accounts")
    p_acct_use = sub_acct.add_parser("use", help="Set the default account")
    p_acct_use.add_argument("name", help="Account profile name")
    p_acct_show = sub_acct.add_parser("show", help="Show account settings (redacted)")
    p_acct_show.add_argument("name", nargs="?", help="Account name (default if omitted)")
    p_acct_rm = sub_acct.add_parser("remove", help="Remove an account")
    p_acct_rm.add_argument("name", help="Account profile name")
    p_acct_test = sub_acct.add_parser("test", help="Test SMTP connection and login")
    p_acct_test.add_argument("name", nargs="?", help="Account name (default if omitted)")
    p_acct_pw = sub_acct.add_parser("set-password", help="Securely store or rotate an account's password")
    p_acct_pw.add_argument("name", nargs="?", help="Account name (default if omitted)")
    p_acct_pw.add_argument("--vault", action="store_true", help="Store in passphrase-encrypted vault instead of OS keyring")
    p_acct_sec = sub_acct.add_parser("secure", help="Migrate any legacy plaintext passwords into encrypted storage")
    p_acct_sec.add_argument("name", nargs="?", help="Account name (all accounts if omitted)")
    p_acct_sec.add_argument("--vault", action="store_true", help="Migrate into passphrase-encrypted vault")
    p_acct.set_defaults(func=cmd_account)

    # contact
    p_con = sub.add_parser(
        "contact",
        help="Manage contact aliases and recipient groups",
        description="Save short aliases or multi-recipient groups for use in -t/--to, -c/--cc, and -b/--bcc.",
        epilog=COMMAND_EPILOGS["contact"],
        formatter_class=fmt,
    )
    sub_con = p_con.add_subparsers(dest="contact_action", required=True)
    p_con_add = sub_con.add_parser("add", help="Add or update a contact alias or group")
    p_con_add.add_argument("alias", help="Short alias (e.g. mom, team)")
    p_con_add.add_argument("emails", nargs="+", help="One or more email addresses")
    p_con_add.add_argument("--name", help="Display name (used for single-address contacts)")
    sub_con.add_parser("list", help="List all contacts")
    p_con_search = sub_con.add_parser("search", help="Search contacts")
    p_con_search.add_argument("query", help="Search query")
    p_con_rm = sub_con.add_parser("remove", help="Remove a contact alias")
    p_con_rm.add_argument("alias", help="Alias to remove")
    p_con.set_defaults(func=cmd_contact)

    # template
    p_tpl = sub.add_parser(
        "template",
        help="Manage reusable email templates",
        description="Create and manage reusable templates with {{variable}} substitution.",
        epilog=COMMAND_EPILOGS["template"],
        formatter_class=fmt,
    )
    sub_tpl = p_tpl.add_subparsers(dest="template_action", required=True)
    p_tpl_add = sub_tpl.add_parser("add", help="Create or update a template")
    p_tpl_add.add_argument("name", help="Template name")
    p_tpl_add.add_argument("-s", "--subject", required=True, help="Subject line (supports {{vars}})")
    p_tpl_add.add_argument("-m", "--body", help="Template body text")
    p_tpl_add.add_argument("-f", "--file", help="Load template body from file")
    p_tpl_add.add_argument("-e", "--edit", action="store_true", help="Write template body in $EDITOR")
    p_tpl_add.add_argument("--md", "--markdown", dest="markdown", action="store_true", help="Mark template as Markdown")
    p_tpl_add.add_argument("--html", action="store_true", help="Mark template as HTML")
    sub_tpl.add_parser("list", help="List saved templates")
    p_tpl_show = sub_tpl.add_parser("show", help="Show a template")
    p_tpl_show.add_argument("name", help="Template name")
    p_tpl_rm = sub_tpl.add_parser("remove", help="Remove a template")
    p_tpl_rm.add_argument("name", help="Template name")
    p_tpl.set_defaults(func=cmd_template)

    # signature
    p_sig = sub.add_parser(
        "signature",
        help="Manage default or per-account signatures",
        description="Configure an automatic signature appended to outgoing emails.",
        epilog=COMMAND_EPILOGS["signature"],
        formatter_class=fmt,
    )
    sub_sig = p_sig.add_subparsers(dest="signature_action", required=True)
    p_sig_set = sub_sig.add_parser("set", help="Set signature text")
    p_sig_set.add_argument("--account", help="Set signature for a specific account")
    p_sig_set.add_argument("--text", help="Signature text")
    p_sig_set.add_argument("-f", "--file", help="Load signature from file")
    p_sig_set.add_argument("-e", "--edit", action="store_true", help="Edit signature in $EDITOR")
    p_sig_show = sub_sig.add_parser("show", help="Show current signature")
    p_sig_show.add_argument("--account", help="Account profile name")
    p_sig_clr = sub_sig.add_parser("clear", help="Clear signature")
    p_sig_clr.add_argument("--account", help="Account profile name")
    p_sig.set_defaults(func=cmd_signature)

    # draft
    p_dr = sub.add_parser(
        "draft",
        help="Manage locally saved drafts",
        description="Inspect, send, or delete emails saved locally with `--draft`.",
        epilog=COMMAND_EPILOGS["draft"],
        formatter_class=fmt,
    )
    sub_dr = p_dr.add_subparsers(dest="draft_action", required=True)
    sub_dr.add_parser("list", help="List saved drafts")
    p_dr_show = sub_dr.add_parser("show", help="Show a draft")
    p_dr_show.add_argument("id", help="Draft ID")
    p_dr_send = sub_dr.add_parser("send", help="Send a saved draft")
    p_dr_send.add_argument("id", help="Draft ID")
    p_dr_send.add_argument("--account", help="Override account")
    p_dr_send.add_argument("--dry-run", action="store_true", help="Preview without sending")
    p_dr_send.add_argument("--keep", action="store_true", help="Keep draft after sending")
    p_dr_send.add_argument("--max-size-mb", type=float, default=25.0, help="Max total attachment size in MB")
    p_dr_rm = sub_dr.add_parser("remove", help="Delete a draft")
    p_dr_rm.add_argument("id", help="Draft ID")
    p_dr.set_defaults(func=cmd_draft)

    # history / log
    p_hist = sub.add_parser(
        "history",
        aliases=["log"],
        help="View local send history",
        description="View or export the local append-only send log (metadata only, no secrets).",
        epilog=COMMAND_EPILOGS["history"],
        formatter_class=fmt,
    )
    p_hist.add_argument("-n", "--limit", type=int, default=20, help="Number of recent entries (default: 20)")
    p_hist.add_argument("--json", action="store_true", help="Output history as JSON")
    p_hist.add_argument("--clear", action="store_true", help="Clear history log")
    p_hist.set_defaults(func=cmd_history)

    # doctor
    p_doc = sub.add_parser(
        "doctor",
        help="Check environment, Termux CA bundle, and config health",
        description="Inspect Python runtime, Termux CA certs, config/.env permissions, and SMTP connectivity.",
        epilog=COMMAND_EPILOGS["doctor"],
        formatter_class=fmt,
    )
    p_doc.add_argument("--test-smtp", action="store_true", help="Test SMTP login for all configured accounts")
    p_doc.set_defaults(func=cmd_doctor)

    # completion
    p_comp_sh = sub.add_parser(
        "completion",
        help="Print shell autocompletion script (bash, zsh, fish, powershell)",
        description="Generate shell completion script with dynamic contact/template/account completion.",
        epilog=COMMAND_EPILOGS["completion"],
        formatter_class=fmt,
    )
    p_comp_sh.add_argument("shell", choices=["bash", "zsh", "fish", "powershell"], help="Target shell")
    p_comp_sh.set_defaults(func=cmd_completion)

    # hidden dynamic completion helper
    p_dyn = sub.add_parser("_complete", help=argparse.SUPPRESS)
    p_dyn.add_argument("kind", choices=["contacts", "templates", "accounts", "drafts"])
    p_dyn.set_defaults(func=cmd_complete_helper)

    # help
    p_help = sub.add_parser(
        "help",
        help="Show the full t-mail manual, cookbook, auth, or Termux guide",
        description="Display detailed offline documentation for t-mail topics or any subcommand.",
        epilog=COMMAND_EPILOGS["help"],
        formatter_class=fmt,
    )
    p_help.add_argument("topic", nargs="?", help="Topic (examples, auth, termux, all) or command name")
    p_help.set_defaults(func=cmd_help, _subparsers_map=sub.choices)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if getattr(args, "help_all", False):
        for key in ("overview", "examples", "auth", "termux"):
            print(TOPIC_GUIDES[key])
        return 0

    if not getattr(args, "command", None):
        parser.print_help()
        return 0

    try:
        return int(args.func(args))
    except (ConfigError, MailError, FetchError, SecretStoreError, OAuthError, ValueError, RuntimeError) as exc:
        err(str(exc))
        return 1
    except KeyboardInterrupt:
        print()
        warn("Interrupted.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
