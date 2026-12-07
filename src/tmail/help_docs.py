"""Extensive built-in CLI help, command examples, and topic manuals for t-mail."""

from __future__ import annotations

from tmail import __version__

MAIN_DESCRIPTION = (
    f"t-mail v{__version__} — Lightweight, zero-dependency CLI email client for terminal & Termux.\n"
    "Send, fetch, and read emails with attachments, Markdown, aliases, templates, and drafts\n"
    "without leaving your shell."
)

MAIN_EPILOG = """\
Quick Start:
  1. Setup an account (SMTP + IMAP + OS Keychain / Encrypted Vault):
       tmail init

  2. Fetch & read your latest emails:
       tmail fetch 20
       tmail fetch 10 --unread
       tmail read <UID>
       tmail read <UID> --save-attachments ./downloads

  3. Send an email (inline, attachments, Markdown, or piped stdin):
       tmail send -t alice@example.com -s "Hello" -m "Sent from my terminal."
       tmail send -t alice@example.com -s "Report" -m "See attached." -a report.pdf -a data.csv
       tmail send -t alice@example.com -s "Update" -f notes.md --markdown --dry-run
       git log -n 5 --oneline | tmail send -t team -s "Latest commits"

  4. Interactive compose & built-in tooling:
       tmail compose                    # Prompt-based compose (great on Termux)
       tmail compose --edit             # Compose headers + body in $EDITOR (nano/vim)
       tmail contact add team a@x.com b@x.com
       tmail template add inv -s "Invoice {{month}}" -m "Hi {{name}}, attached."
       tmail draft list && tmail history -n 10

More Help:
  tmail <command> --help       Detailed flags & examples for any command
  tmail help                   Full manual & command guide
  tmail help examples          Copy-pasteable workflow cookbook
  tmail help auth              Password modes (.env, env vars, pass/op, store) & Gmail guide
  tmail help termux            Android Termux setup, storage & attachments guide

Environment Variables:
  TMAIL_CONFIG_DIR             Override config directory (~/.config/tmail or %APPDATA%\\tmail)
  TMAIL_PASSWORD_<ACCOUNT>     Override password for a specific account profile
  TMAIL_PASSWORD               Fallback password environment variable
  TMAIL_VAULT_PASS             Optional passphrase to unlock encrypted vault in a session
  TMAIL_EDITOR / EDITOR        Preferred text editor for --edit (e.g. nano, vim)
  NO_COLOR                     Disable ANSI terminal colors
"""

COMMAND_EPILOGS = {
    "init": """\
Examples:
  tmail init                           Run interactive wizard (Gmail, Outlook, Fastmail, etc.)
  tmail init --account work --default  Configure a profile named 'work' as your default
  tmail init --no-test                 Save config without running the SMTP test

Notes:
  - By default, t-mail stores passwords in your OS native keyring (macOS Keychain,
    Windows DPAPI, or Linux Secret Service) with zero plaintext on disk.
  - On Termux or headless Linux, t-mail uses an authenticated encrypted vault
    (PBKDF2-HMAC-SHA256 600,000 iterations + Encrypt-then-MAC, chmod 600).
  - Gmail accounts require 2-Step Verification + a 16-character App Password from:
    https://myaccount.google.com/apppasswords (spaces are stripped automatically).
""",
    "send": """\
Examples:
  # Basic plain-text email
  tmail send -t alice@example.com -s "Quick check-in" -m "Are we still on for 3pm?"

  # Multiple recipients, CC, private BCC, and multiple attachments
  tmail send -t alice -t bob@ex.com -c manager@ex.com -b audit@ex.com \\
    -s "Monthly Pack" -m "Files attached." -a report.pdf -a metrics.csv

  # Markdown email (sends multipart text/plain + styled HTML) with dry-run preview
  tmail send -t alice -s "Release Notes" -f RELEASE.md --markdown --dry-run

  # Pipe command output directly as the email body
  df -h | tmail send -t ops@example.com -s "Disk usage report"

  # Use a saved template with variables
  tmail send -t client --template invoice --var name=Alice --var month=November -a inv.pdf

  # Open prefilled message in $EDITOR before sending, or save as a local draft
  tmail send -t alice -s "Proposal" --edit
  tmail send -t alice -s "WIP" -m "Finish later" --draft
""",
    "compose": """\
Examples:
  tmail compose                        Step-by-step prompt compose (ideal for Termux)
  tmail compose --edit                 Open full RFC822-style buffer in $EDITOR (nano/vim)
  tmail compose -t alice -s "Hi" -e    Prefill headers and edit body in $EDITOR
  tmail compose -e --markdown          Write Markdown in $EDITOR and send multipart HTML
  tmail compose --draft                Compose and save directly as a local draft
""",
    "fetch": """\
Examples:
  tmail fetch                          Fetch the latest 20 emails from INBOX
  tmail fetch 50                       Fetch the latest 50 emails from INBOX
  tmail fetch 10 --unread              Show only the latest 10 unread messages
  tmail fetch 20 --from github         Filter messages from senders matching 'github'
  tmail fetch 20 --search "invoice"    Search message text/subjects matching 'invoice'
  tmail fetch --folders                List all available IMAP folders on your account
  tmail fetch 15 -f "[Gmail]/Sent Mail" Fetch from a specific folder
  tmail fetch 10 --json                Machine-readable JSON output for scripts/jq
  tmail fetch 20 --with-body --json    Fetch headers, parsed bodies, and attachment metadata in one batch
  tmail fetch 20 --preview 120 --json  Include a truncated plain-text preview snippet per message

Notes:
  - Uses IMAP BODY.PEEK so fetching never marks unread emails as read.
  - Use `tmail read <UID>` with any UID shown in the first column.
""",
    "read": """\
Examples:
  tmail read 1                         Read #1 from your last `tmail fetch` (or pass full UID)
  tmail read 1042 --mark-read          Read UID 1042 and mark it as read on the server
  tmail read 1 --save-attachments ./downloads
  tmail read 1 --json                  Output full parsed email as JSON
""",
    "reply": """\
Examples:
  tmail reply 1 -m "Thanks, got it!"   Reply to #1 from last fetch (preserves thread headers)
  tmail reply 1 --all --edit           Reply-all inside $EDITOR with quoted original message
  tmail reply 1042 -m "See attached" -a updated.pdf
  tmail reply 1 --dry-run              Preview threaded reply before sending
""",
    "forward": """\
Examples:
  tmail forward 1 -t bob@example.com   Forward #1 (automatically includes original attachments)
  tmail forward 1 -t team -m "FYI — see below" --no-original-attachments
  tmail forward 1 --edit               Edit forwarded message & recipients in $EDITOR
""",
    "mark": """\
Examples:
  tmail mark 1 2 3 --read              Mark fetched messages #1, #2, #3 as read
  tmail mark 1 --unread --star         Mark #1 unread and star it
  tmail mark 1042 --unstar             Remove star from UID 1042
""",
    "move": """\
Examples:
  tmail move 1 2 -d Work               Move #1 and #2 to folder 'Work'
  tmail move 1042 -d "[Gmail]/Trash"   Move UID 1042 to another mailbox
""",
    "archive": """\
Examples:
  tmail archive 1 2 3                  Archive #1, #2, #3 (auto-detects Archive / All Mail)
  tmail archive 1 --dest Archives/2026 Archive to a custom folder
""",
    "delete": """\
Examples:
  tmail delete 1 2                     Safely move #1 and #2 to Trash
  tmail delete 1 --permanent           Permanently delete & expunge (cannot be undone)
""",
    "watch": """\
Examples:
  tmail watch                          Poll INBOX every 30s and print newly arriving mail
  tmail watch --interval 15 --notify   Notify via Termux / macOS / Linux native notifications
  tmail watch --json                   Stream new emails as JSONL (ideal for custom wrappers)
  tmail watch --exec 'echo "New from $TMAIL_NEW_FROM: $TMAIL_NEW_SUBJECT"'
""",
    "tui": """\
Examples:
  tmail tui                            Launch opt-in zero-dep terminal inbox UI (alias: `tmail ui`)
  tmail tui -f "[Gmail]/All Mail" -n 40

Keys inside TUI:
  j/k or arrows: move   Enter: read   r: reply   c: compose
  a: archive            d: delete     u: toggle read/unread
  s: save attachments   R: refresh    q: quit

Note:
  tmail tui is strictly opt-in — every CLI subcommand stays stateless & scriptable.
""",
    "oauth": """\
Examples:
  tmail oauth login --provider gmail --client-id <CLIENT_ID> --client-secret <SECRET>
  tmail oauth login --provider outlook --client-id <CLIENT_ID>
  tmail oauth status                   Show OAuth2 token status for default account
  tmail oauth revoke                   Remove stored OAuth2 token
""",
    "completion": """\
Examples:
  # Bash (~/.bashrc)
  eval "$(tmail completion bash)"

  # Zsh (~/.zshrc)
  eval "$(tmail completion zsh)"

  # Fish
  tmail completion fish > ~/.config/fish/completions/tmail.fish

  # PowerShell ($PROFILE)
  tmail completion powershell | Out-String | Invoke-Expression
""",
    "account": """\
Examples:
  tmail account list                   Show all configured profiles, SMTP/IMAP hosts & auth
  tmail account use work               Switch default account to 'work'
  tmail account show work              Inspect settings for 'work' (passwords redacted)
  tmail account test                   Test SMTP connection & login for default account
  tmail account set-password           Rotate/update password in OS Keychain or encrypted vault
  tmail account secure                 Migrate any legacy plaintext passwords into encrypted storage
  tmail account remove old             Delete the 'old' account profile and purge its secrets
""",
    "contact": """\
Examples:
  tmail contact add alice alice@example.com --name "Alice Smith"
  tmail contact add team alice@example.com bob@example.com
  tmail contact list                   List all saved aliases and groups
  tmail contact search alice           Search by alias, name, or email
  tmail contact remove alice           Delete an alias

Tip:
  Once saved, pass aliases anywhere you'd pass an email:
    tmail send -t alice -c team -s "Sync" -m "Starting in 5 minutes!"
""",
    "template": """\
Examples:
  tmail template add invoice \\
    -s "Invoice for {{month}}" \\
    -m "Hi {{client}}, please find attached the invoice for {{month}}." --markdown
  tmail template add welcome -s "Welcome {{name}}!" -f ./welcome.md --markdown
  tmail template list                  List saved templates & their required {{variables}}
  tmail template show invoice          Inspect a template's subject, format, and body
  tmail template remove invoice        Delete a template

Usage:
  tmail send -t alice --template invoice --var client=Alice --var month=November -a inv.pdf
""",
    "signature": """\
Examples:
  tmail signature set --text "Best, Dustin"
  tmail signature set --account work -f ./work-sig.txt
  tmail signature set --edit           Edit signature in $EDITOR
  tmail signature show                 Show default signature
  tmail signature clear --account work Clear per-account signature

Tip:
  Skip signature on a single email with `tmail send ... --no-signature`.
""",
    "draft": """\
Examples:
  tmail send -t alice -s "Draft" -m "Work in progress" --draft
  tmail draft list                     List all locally saved drafts
  tmail draft show a1b2c3d4            View a draft's headers, attachments, and body
  tmail draft send a1b2c3d4 --dry-run  Preview a draft before sending
  tmail draft send a1b2c3d4            Send draft (and remove it automatically)
  tmail draft send a1b2c3d4 --keep     Send draft but keep a copy
  tmail draft remove a1b2c3d4          Delete a draft without sending
""",
    "history": """\
Examples:
  tmail history                        Show the 20 most recent sent/failed emails
  tmail history -n 50                  Show the last 50 entries
  tmail log --json                     Export send log as JSON (alias: `tmail log`)
  tmail history --clear                Clear the local send history log
""",
    "doctor": """\
Examples:
  tmail doctor                         Check Python, Termux CA bundle, config & .env health
  tmail doctor --test-smtp             Also verify live SMTP login for all accounts
""",
    "help": """\
Topics:
  tmail help                           Full t-mail manual & quick reference
  tmail help examples                  Copy-pasteable workflow cookbook
  tmail help auth                      Credential storage, .env, pass/op & provider setup
  tmail help termux                    Termux on Android guide (install, storage, CA certs)
  tmail help <command>                 Full help for a command (e.g. `tmail help send`)
""",
}

TOPIC_GUIDES = {
    "overview": f"""\
========================================================================
  t-mail v{__version__} — Terminal & Termux Email Client Manual
========================================================================

t-mail is a lightweight, zero-dependency CLI email client built on Python's
standard library (smtplib, imaplib, email, ssl). It works out of the box on
macOS, Linux, Windows, and Android Termux.

CORE WORKFLOW
-------------
  1. Configure an account once:
       tmail init
  2. Verify health & connectivity:
       tmail doctor --test-smtp
  3. Fetch & read inbox messages (IMAP):
       tmail fetch 20
       tmail read <UID>
  4. Send emails with attachments, Markdown, or piped stdin (SMTP):
       tmail send -t user@example.com -s "Hi" -m "Hello!" -a file.pdf
       echo "Build green" | tmail send -t team -s "CI Status"

COMMAND SUMMARY
---------------
  init             Interactive account setup wizard (SMTP + IMAP + .env)
  send             Send an email in one line (flags, files, stdin, templates)
  compose          Interactive prompt or $EDITOR email composer
  fetch (inbox)    Fetch latest N emails via IMAP (`tmail fetch 20`)
  read             Read a message by UID and optionally save attachments
  account          Manage multi-account profiles (`list`, `use`, `test`, `remove`)
  contact          Manage contact aliases & recipient groups
  template         Manage reusable `{{variable}}` templates
  signature        Manage default or per-account signatures
  draft            Save, inspect, and send local drafts
  history (log)    Inspect local sent-email log (JSONL, no passwords stored)
  doctor           Diagnose Python, Termux CA certs, permissions & SMTP
  help             Show this manual or a topic (`examples`, `auth`, `termux`, <cmd>)

CONFIG & FILES
--------------
  Linux/macOS/Termux:  ~/.config/tmail/   (or $XDG_CONFIG_HOME/tmail)
  Windows:             %APPDATA%\\tmail\\
  Override anytime:    TMAIL_CONFIG_DIR=/custom/path

  Inside config dir:
    config.json        Accounts & signatures — never stores plaintext passwords (chmod 600)
    secrets.vault.json Authenticated encrypted vault (PBKDF2-600k + HMAC, chmod 600)
    secrets.dpapi.json Windows-only DPAPI user-bound encrypted secrets (zero plaintext)
    contacts.json      Aliases & groups
    templates.json     Reusable templates
    drafts/<id>.json   Saved unsent drafts
    history.jsonl      Append-only send log

Run `tmail help examples`, `tmail help auth`, `tmail help termux`,
or `tmail <command> --help` for deeper details.
""",
    "examples": """\
========================================================================
  t-mail Cookbook — Real-World Terminal & Termux Workflows
========================================================================

1. SEND A QUICK MESSAGE WITH ATTACHMENTS
   tmail send -t alice@example.com -s "Signed Contract" \\
     -m "Attached is the signed PDF." -a ./contract.pdf

2. SEND STYLED MARKDOWN EMAIL (AUTO PLAIN + HTML MULTIPART)
   tmail send -t team -s "Weekly Update" -f ./weekly.md --markdown

3. PREVIEW EVERYTHING BEFORE SENDING (--dry-run)
   tmail send -t team -s "Launch" -f ./notes.md --markdown -a deck.pdf --dry-run

4. PIPE TERMINAL OUTPUT OR LOGS INTO AN EMAIL
   pytest -q | tmail send -t dev@example.com -s "Test Run Output"
   tail -n 50 /var/log/syslog | tmail send -t ops -s "Server Logs"

5. CONTACT ALIASES & GROUPS
   tmail contact add mom mom@example.com --name "Mom"
   tmail contact add devs alice@co.com bob@co.com
   tmail send -t devs -c mom -s "Demo link" -m "Check this out!"

6. REUSABLE TEMPLATES WITH {{VARIABLES}}
   tmail template add invoice \\
     -s "Invoice #{{num}} ({{month}})" \\
     -m "Hi {{client}}, please find invoice #{{num}} attached." --markdown
   tmail send -t alice --template invoice \\
     --var num=104 --var month=November --var client=Alice -a inv-104.pdf

7. FETCH, FILTER, READ & DOWNLOAD ATTACHMENTS (IMAP)
   tmail fetch 20                          # Latest 20 inbox emails
   tmail fetch 10 --unread                 # Latest 10 unread
   tmail fetch 20 --from billing           # Filter by sender
   tmail fetch 20 --search "receipt"       # Search text
   tmail fetch --folders                   # List IMAP folders
   tmail read 1042                         # Read full message
   tmail read 1042 --save-attachments ./   # Download attachments
   tmail fetch 10 --json | jq '.[].subject'

8. COMPOSE IN NANO / VIM ($EDITOR) OR SAVE AS DRAFT
   EDITOR=nano tmail compose --edit
   tmail send -t alice -s "Later" -m "Draft notes..." --draft
   tmail draft list
   tmail draft send <draft-id>
""",
    "auth": """\
========================================================================
  t-mail Authentication & Provider Guide
========================================================================

PASSWORD RESOLUTION ORDER (highest priority first)
--------------------------------------------------
  1. Process env var:  TMAIL_PASSWORD_<ACCOUNT>  (then TMAIL_PASSWORD)
  2. OS Keyring:       macOS Keychain / Windows DPAPI / Linux Secret Service (`keyring` mode)
  3. Encrypted Vault:  secrets.vault.json (`vault` mode, PBKDF2-HMAC-SHA256 600k + Encrypt-then-MAC)
  4. External command: password_cmd              (e.g. `pass show email/gmail`)
  5. Interactive TTY:  hidden getpass prompt

MIGRATING LEGACY PLAINTEXT PASSWORDS
------------------------------------
  Run `tmail account secure` to migrate any older plaintext password from
  config.json or .env straight into your OS Keychain / DPAPI / encrypted vault
  and delete the plaintext copy. Run `tmail doctor` to verify.

PROVIDER PRESETS
----------------
  Provider   SMTP Host               Port  TLS       IMAP Host                 Port
  --------   ---------               ----  ---       ---------                 ----
  gmail      smtp.gmail.com          465   ssl       imap.gmail.com            993
  outlook    smtp.office365.com      587   starttls  outlook.office365.com     993
  fastmail   smtp.fastmail.com       465   ssl       imap.fastmail.com         993
  icloud     smtp.mail.me.com        587   starttls  imap.mail.me.com          993
  yahoo      smtp.mail.yahoo.com     465   ssl       imap.mail.yahoo.com       993
  proton     127.0.0.1               1025  starttls  127.0.0.1                 1143

GMAIL NOTES
-----------
  - Turn on 2-Step Verification on your Google Account.
  - Create a 16-character App Password at:
      https://myaccount.google.com/apppasswords
  - Paste it when `tmail init` prompts (spaces like "abcd efgh ijkl mnop"
    are normalized automatically).
  - For `tmail fetch`, make sure IMAP access is enabled in Gmail settings.

USING PASSWORD MANAGERS (`cmd` mode)
------------------------------------
  - pass:        pass show email/gmail
  - 1Password:   op read "op://Private/Gmail App Password/password"
  - Bitwarden:   bw get password gmail-app
""",
    "termux": """\
========================================================================
  t-mail on Android Termux Guide
========================================================================

1. INSTALL
   pkg update && pkg upgrade
   pkg install python git ca-certificates nano
   pip install git+https://github.com/DustinS2S/t-mail.git

2. ACCESS ANDROID FILES FOR ATTACHMENTS
   termux-setup-storage
   # Attach photos or downloads directly:
   tmail send -t friend@example.com -s "Photo" -m "From my phone" \\
     -a ~/storage/downloads/file.pdf

3. DOWNLOAD INBOX ATTACHMENTS TO ANDROID DOWNLOADS
   tmail fetch 10
   tmail read <UID> --save-attachments ~/storage/downloads

4. EDITOR & TLS NOTES
   - Set default editor: export EDITOR=nano
   - t-mail automatically detects Termux's CA bundle at:
       $PREFIX/etc/ssl/certs/ca-certificates.crt
   - Run `tmail doctor` anytime to verify Termux CA certs & 0600 permissions.
""",
}
