<div align="center">

<pre>
 ██████╗      ███╗   ███╗ █████╗ ██╗██╗     
 ╚═██╔═╝      ████╗ ████║██╔══██╗██║██║     
   ██║  █████╗██╔████╔██║███████║██║██║     
   ██║  ╚════╝██║╚██╔╝██║██╔══██║██║██║     
   ██║        ██║ ╚═╝ ██║██║  ██║██║███████╗
   ╚═╝        ╚═╝     ╚═╝╚═╝  ╚═╝╚═╝╚══════╝
</pre>

<h3>Lightweight, zero-dependency CLI email client for Terminal &amp; Termux</h3>

<p>
  Send, fetch, and read emails with attachments, Markdown formatting, contact aliases,
  reusable templates, drafts, and signatures — without ever leaving your shell.
</p>

<p>
  <a href="https://github.com/DustinS2S/t-mail/actions/workflows/ci.yml">
    <img src="https://github.com/DustinS2S/t-mail/actions/workflows/ci.yml/badge.svg" alt="CI Status">
  </a>
  <a href="https://github.com/DustinS2S/homebrew-tap/actions/workflows/test.yml">
    <img src="https://github.com/DustinS2S/homebrew-tap/actions/workflows/test.yml/badge.svg" alt="Homebrew CI">
  </a>
  <a href="https://github.com/DustinS2S/t-mail/releases/latest">
    <img src="https://img.shields.io/github/v/release/DustinS2S/t-mail?color=0ea5e9" alt="Latest Release">
  </a>
  <img src="https://img.shields.io/badge/python-3.9%2B-3776ab?logo=python&logoColor=white" alt="Python 3.9+">
  <img src="https://img.shields.io/badge/dependencies-0-22c55e" alt="Zero Dependencies">
  <img src="https://img.shields.io/badge/Termux-ready-4ade80?logo=android&logoColor=white" alt="Termux Ready">
  <a href="./LICENSE">
    <img src="https://img.shields.io/badge/license-MIT-f59e0b" alt="MIT License">
  </a>
</p>

<p>
  <a href="#-installation">Installation</a> •
  <a href="#-quick-start">Quick Start</a> •
  <a href="#-fetching--reading-imap">Fetching &amp; Reading</a> •
  <a href="#-sending--attachments">Sending</a> •
  <a href="#-built-in-tooling">Tooling</a> •
  <a href="#-termux-on-android">Termux</a> •
  <a href="#-security--credentials">Security</a> •
  <a href="#-cli-reference">CLI Reference</a>
</p>

</div>

---

## ✨ See It in Action

```text
$ tmail init
t-mail setup wizard
Choose an email provider preset:
  1) gmail     - Gmail / Google Workspace
  2) outlook   - Outlook / Microsoft 365
  3) fastmail  - Fastmail
  ...
[ok] Stored password securely in macOS Keychain (zero plaintext on disk).
[ok] Saved account 'gmail' (you@gmail.com) to ~/.config/tmail/config.json
[ok] Connection succeeded: SMTP 250 2.0.0 OK

$ tmail fetch 5
you@gmail.com — INBOX (showing 5)
UID   S  DATE              FROM                            SUBJECT                              SIZE
----  -  ----------------  ------------------------------  -----------------------------------  -------
1045  U  2026-11-30 13:10  GitHub <notifications@git...>   [t-mail] Release v0.2.1 published    6.4 KB
1044     2026-11-30 11:42  Alice Smith <alice@example...>  Re: Quarterly report & attachments   14.2 KB
1043     2026-11-30 09:05  Billing <billing@cloud.io>      Your November invoice is ready       18.9 KB
Read a message: tmail read <UID>

$ tmail send -t alice -s "Updated Pack" -f ./summary.md --markdown -a ./report.pdf -a ./data.csv
[ok] Sent to Alice Smith <alice@example.com> with 2 attachment(s) from you@gmail.com.
```

---

## 🎯 Why t-mail?

Most terminal email tools force an awkward tradeoff: either **heavy TUI clients** with dozens of config lines and steep learning curves, or **bare-bones SMTP relays** that can't handle attachments, templates, or inbox reading cleanly.

**t-mail** hits the sweet spot: fast, readable one-liners + interactive compose + IMAP inbox fetching + everyday tooling, powered strictly by Python's standard library.

| Feature | **t-mail** | NeoMutt | aerc | Himalaya | msmtp |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **Zero external dependencies** | ✅ Pure Python stdlib | ❌ C / libs | ❌ Go binary | ❌ Rust binary | ❌ C binary |
| **30-second preset wizard (`init`)** | ✅ Built-in | ❌ Manual rc | ⚠️ Basic | ⚠️ TOML | ❌ Manual rc |
| **One-liner attachments (`-a`)** | ✅ Auto MIME + cap | ✅ | ❌ TUI only | ⚠️ MML | ❌ Needs helper |
| **Built-in Markdown → HTML** | ✅ `--markdown` | ❌ | ❌ | ⚠️ MML | ❌ |
| **Fetch & read inbox (IMAP)** | ✅ `fetch` / `read` | ✅ TUI | ✅ TUI | ✅ CLI | ❌ Send-only |
| **Contacts, groups & `{{vars}}` templates** | ✅ Built-in | ⚠️ Aliases | ❌ | ❌ | ❌ |
| **Dry-run preview (`--dry-run`)** | ✅ Built-in | ❌ | ❌ | ❌ | ❌ |
| **Termux CA certs & mobile ergonomics** | ✅ Auto-detected | ⚠️ Manual | ⚠️ Manual | ⚠️ Manual | ⚠️ Manual |

---

## 🏗️ How It Works

```mermaid
flowchart LR
    CLI["tmail / t-mail CLI"] --> Setup["init & doctor\nProvider Presets + Security Audit"]
    CLI --> Tools["Built-in Tooling\nContacts · Templates · Drafts · Signatures"]
    CLI --> Send["SMTP Engine (smtplib)\nPlain / HTML / Markdown + MIME Attachments"]
    CLI --> Fetch["IMAP Engine (imaplib)\nfetch · read · search · save attachments"]

    Creds["Zero-Plaintext Credential Store\n1. Shell Env → 2. OS Keychain / DPAPI / Secret Service\n3. PBKDF2-600k Vault → 4. password_cmd → 5. Prompt"] --> Send
    Creds --> Fetch

    TLS["SSL/TLS Context\nSystem CAs + Termux CA Auto-Fallback"] --> Send
    TLS --> Fetch

    Send --> Log["history.jsonl\nLocal Send Audit Log"]
```

- **No hidden daemons, no background syncing, no bloat** — starts instantly, connects over TLS/STARTTLS, performs your command, and exits cleanly.
- **Privacy-first MIME handling** — `Bcc` recipients are passed strictly in the SMTP envelope and never leaked into transmitted message headers; IMAP fetches use `BODY.PEEK` so listing or reading never marks unread messages as read unless you pass `--mark-read`.
- **Single source of truth for help** — run `tmail --help`, `tmail <command> --help`, or `tmail help [examples|auth|termux]` anytime offline right inside your terminal.

---

## 📦 Installation

Both `tmail` and `t-mail` commands are installed automatically.

### Homebrew (macOS & Linux)
```bash
brew install dustins2s/tap/t-mail
```
Or tap first:
```bash
brew tap dustins2s/tap
brew install t-mail
```
Upgrade anytime:
```bash
brew update && brew upgrade dustins2s/tap/t-mail
```

### Termux (Android)
```bash
pkg update && pkg upgrade
pkg install python git ca-certificates nano
pip install git+https://github.com/DustinS2S/t-mail.git
```

### `uv` / `pip` (Windows, Linux & macOS)
```bash
# Isolated global CLI via uv (recommended)
uv tool install git+https://github.com/DustinS2S/t-mail.git

# Or via pip
pip install git+https://github.com/DustinS2S/t-mail.git
```

### From Source (Development)
```bash
git clone https://github.com/DustinS2S/t-mail.git
cd t-mail
pip install -e .
```

Verify your install:
```bash
tmail --version
tmail doctor
```

---

## 🚀 Quick Start

### 1. Run the Interactive Setup Wizard
```bash
tmail init
```
Choose a built-in provider preset, confirm SMTP/IMAP hosts, and pick how t-mail stores your password. By default, t-mail uses your **OS native keyring** (**macOS Keychain**, **Windows DPAPI**, or **Linux Secret Service**) — or an **authenticated encrypted vault** on Termux / headless Linux — so zero plaintext passwords are ever written to disk.

#### Built-in Provider Presets

| Preset | SMTP Host | SMTP Port & TLS | IMAP Host | IMAP Port & TLS |
| :--- | :--- | :--- | :--- | :--- |
| `gmail` | `smtp.gmail.com` | `465` (SSL) | `imap.gmail.com` | `993` (SSL) |
| `outlook` | `smtp.office365.com` | `587` (STARTTLS) | `outlook.office365.com` | `993` (SSL) |
| `fastmail` | `smtp.fastmail.com` | `465` (SSL) | `imap.fastmail.com` | `993` (SSL) |
| `icloud` | `smtp.mail.me.com` | `587` (STARTTLS) | `imap.mail.me.com` | `993` (SSL) |
| `yahoo` | `smtp.mail.yahoo.com` | `465` (SSL) | `imap.mail.yahoo.com` | `993` (SSL) |
| `proton` | `127.0.0.1` | `1025` (STARTTLS) | `127.0.0.1` | `1143` (STARTTLS) |
| `custom` | *Your host* | *Custom* | *Optional* | *Custom* |

> [!TIP]
> **Using Gmail?** Enable **2-Step Verification** and create a 16-character **App Password** at [myaccount.google.com/apppasswords](https://myaccount.google.com/apppasswords). You can paste it straight with spaces (`abcd efgh ijkl mnop`) — t-mail normalizes it automatically.

---

## 📥 Fetching & Reading (IMAP)

Fetch your inbox straight in the terminal without opening a browser or heavy TUI:

```bash
# Fetch the latest 20 emails (default count is 20)
tmail fetch 20

# Fetch only unread messages
tmail fetch 10 --unread

# Filter by sender or search text
tmail fetch 20 --from github
tmail fetch 20 --search "invoice"

# List all IMAP folders and fetch from another folder
tmail fetch --folders
tmail fetch 15 --folder "[Gmail]/Sent Mail"

# Scriptable JSON output
tmail fetch 10 --json

# Include parsed email bodies + attachment metadata, or a compact snippet, in one IMAP batch
tmail fetch 20 --with-body --json
tmail fetch 20 --preview 120 --json
```

### Reading, Replying, Forwarding & Inbox Triage
Every `tmail fetch` caches short index shortcuts (`1`..`N`), so you never have to type long IMAP UIDs (full UIDs still work anytime):

```bash
# Read message #1 (does not mark as read by default)
tmail read 1
tmail read 1 --mark-read --save-attachments ./downloads

# Reply with proper In-Reply-To / References threading
tmail reply 1 -m "Thanks, received!"
tmail reply 1 --all --edit

# Forward (automatically carries over original attachments!)
tmail forward 1 -t bob@example.com -m "FYI — see attached."

# Inbox triage right from your shell
tmail mark 1 2 3 --read
tmail mark 1 --unread --star
tmail archive 1 2
tmail move 1 -d Work
tmail delete 1                     # Moves safely to Trash (--permanent to expunge)
```
HTML-only emails are automatically converted into clean, readable plain text in your terminal.

### Real-Time Watcher & Opt-In TUI
```bash
# Watch inbox for new mail (native Termux / macOS / Linux notifications or shell hook)
tmail watch --interval 20 --notify
tmail watch --json                                  # JSONL stream for custom wrappers
tmail watch --exec 'echo "Mail from $TMAIL_NEW_FROM: $TMAIL_NEW_SUBJECT"'

# Strictly OPT-IN mini TUI (never forced; all CLI commands remain stateless & scriptable)
tmail tui
```

---

## 📤 Sending & Attachments

### Quick One-Liner
```bash
tmail send -t alice@example.com -s "Hello" -m "Sent straight from my terminal."
```

### Multiple Recipients, CC, Private BCC & Smart Attachments
```bash
tmail send \
  -t alice@example.com \
  -t bob@example.com \
  -c manager@example.com \
  -b audit@example.com \
  -s "Monthly Pack" \
  -m "Please find this month's report and raw data attached." \
  -a ./report.pdf \
  -a "./charts/*.png"

# Auto-zip a directory or bundle multiple files into a single archive
tmail send -t alice -s "Logs" -m "Zipped logs attached." -a ./logs/
tmail send -t alice -s "Bundle" -m "All PDFs zipped." -a "./docs/*.pdf" --zip docs-pack.zip

# Embed inline CID images in HTML / Markdown emails
tmail send -t alice -s "Preview" -f ./newsletter.html --html --inline ./logo.png
```
- Attachments support **cross-platform globs** (even on Windows), **automatic directory zipping**, MIME detection, and a safety cap (`--max-size-mb`, default `25 MB`).
- `Bcc` addresses are sent strictly in the SMTP envelope and omitted from message headers.

### Markdown & HTML Emails
```bash
# Converts Markdown into multipart text/plain + clean styled HTML
tmail send -t alice@example.com -s "Weekly Update" -f ./update.md --markdown

# Send raw HTML with automatic plain-text fallback
tmail send -t alice@example.com -s "Newsletter" -f ./page.html --html
```

### Pipe Command Output Straight into Email
```bash
git log -n 10 --oneline | tmail send -t team -s "Latest commits"
df -h | tmail send -t ops@example.com -s "Server disk status"
```

### Preview Before Sending (`--dry-run` / `--confirm`)
```bash
tmail send -t team -s "Launch" -f notes.md --markdown -a deck.pdf --dry-run
```

### Interactive & `$EDITOR` Compose
```bash
# Step-by-step terminal prompts (great on mobile / Termux)
tmail compose

# Full RFC822-style buffer in nano, vim, or $EDITOR
tmail compose --edit
```

---

## 🧰 Built-in Tooling

### Contact Aliases & Recipient Groups
Stop retyping email addresses — save single aliases or multi-recipient groups:
```bash
tmail contact add alice alice@example.com --name "Alice Smith"
tmail contact add team alice@example.com bob@example.com carol@example.com
tmail contact list
tmail contact search alice

# Use aliases anywhere (-t, -c, -b)
tmail send -t alice -c team -s "Standup" -m "Starting in 5 minutes."
```

### Reusable Templates with `{{variables}}`
```bash
tmail template add invoice \
  -s "Invoice #{{num}} for {{month}}" \
  -m "Hi {{client}}, please find attached invoice #{{num}} for {{month}}." \
  --markdown

tmail template list
tmail template show invoice

# Render and send in one command
tmail send -t alice --template invoice \
  --var num=104 --var month=November --var client=Alice \
  -a ./invoice-104.pdf
```

### Signatures, Drafts, Multi-Account & History
```bash
# Default or per-account signatures (skip once with --no-signature)
tmail signature set --text "Best, Dustin"
tmail signature set --account work -f ./work-sig.txt

# Save drafts locally and send them later
tmail send -t alice -s "Proposal" -m "Work in progress..." --draft
tmail draft list
tmail draft show <draft-id>
tmail draft send <draft-id>

# Switch between multiple accounts
tmail account list
tmail account use work
tmail account test

# Inspect local send log (JSONL — never logs passwords or full bodies)
tmail history -n 20
tmail log --json

# Check environment health, permissions, Termux CA bundle & SMTP login
tmail doctor --test-smtp
```

---

## 📱 Termux on Android

t-mail was designed from day one to feel native in **Termux**:

1. **Install in seconds** (zero C/Rust compilation needed):
   ```bash
   pkg update && pkg install python git ca-certificates nano
   pip install git+https://github.com/DustinS2S/t-mail.git
   ```
2. **Grant storage access** to attach files from Android Downloads/Pictures or save fetched attachments:
   ```bash
   termux-setup-storage
   tmail send -t friend@example.com -s "PDF" -m "Attached" -a ~/storage/downloads/doc.pdf
   tmail read 1042 --save-attachments ~/storage/downloads
   ```
3. **Automatic Termux SSL support** — t-mail automatically detects `$PREFIX/etc/ssl/certs/ca-certificates.crt` if Python's default CA store is empty, and locks `config.json` & `.env` to `0600`.
4. **Built-in mobile guide** — run `tmail help termux` anytime offline.

---

## 🔒 Security & Credentials

**Zero plaintext passwords on disk by default.** t-mail ships with native OS credential storage and an authenticated encrypted vault built purely on Python's standard library:

| Platform | Default Secure Backend | How It Works |
| :--- | :--- | :--- |
| **macOS** | **macOS Keychain** | Uses `/usr/bin/security -i` over `stdin` (password never appears in process `argv` or shell history) |
| **Windows** | **Windows DPAPI** | Encrypts with `CryptProtectData` bound to your Windows user login (`secrets.dpapi.json`, zero plaintext) |
| **Linux Desktop** | **Freedesktop Secret Service** | Uses `secret-tool` (GNOME Keyring / KWallet) over `stdin` |
| **Termux / Headless Linux** | **Encrypted Vault** | **PBKDF2-HMAC-SHA256 (600,000 iterations)** + HMAC-SHA256-CTR + **Encrypt-then-MAC** (`secrets.vault.json`, `chmod 600`) |

### Resolution Priority

| Priority | Source | Best For |
| :---: | :--- | :--- |
| **1** | Shell environment variable (`TMAIL_PASSWORD_<ACCOUNT>` → `TMAIL_PASSWORD`) | CI/CD pipelines, temporary overrides |
| **2** | **OS Native Keyring** (`keyring` mode — default on macOS, Windows & Linux Desktop) | Zero plaintext on disk with automatic login unlock |
| **3** | **Encrypted Vault** (`vault` mode — default on Termux & headless Linux) | Cross-platform authenticated encryption (`TMAIL_VAULT_PASS` optional per-session) |
| **4** | **External Command** (`cmd` mode: `pass`, `1Password op`, `Bitwarden bw`, `gpg`) | Existing password manager workflows |
| **5** | **Interactive Prompt** (`prompt` mode) | Shared machines / zero persistence |

### Security Commands
```bash
# Audit file permissions and verify no plaintext secrets exist on disk
tmail doctor

# Rotate or update an account's password in Keychain / DPAPI / Vault
tmail account set-password

# Migrate any older plaintext password (config.json or .env) into encrypted storage
tmail account secure
```

- Passwords are **never** printed in `send` confirmations, `account show`, `history.jsonl`, process command lines, or error messages.
- Passwords are resolved **before** opening SMTP/IMAP sockets so interactive prompts never cause server idle timeouts.
- Removing an account (`tmail account remove <name>`) automatically purges its secrets from Keychain / DPAPI / Vault.

### Shell Autocompletion & OAuth2 (`XOAUTH2`)
```bash
# Enable tab completion (completes commands, flags, contact aliases, templates & accounts)
eval "$(tmail completion zsh)"          # Zsh (~/.zshrc)
eval "$(tmail completion bash)"         # Bash (~/.bashrc)
tmail completion fish > ~/.config/fish/completions/tmail.fish
tmail completion powershell | Out-String | Invoke-Expression

# Enterprise / OAuth2 PKCE login (Gmail & Microsoft 365 — zero dependencies)
tmail oauth login --provider outlook --client-id <CLIENT_ID>
tmail oauth status
```

---

## 📖 CLI Reference

Run `tmail --help`, `tmail <command> --help`, or `tmail help [topic]` for full flags and copy-pasteable examples.

| Command | Alias | Description |
| :--- | :---: | :--- |
| `tmail init` | — | Interactive setup wizard (SMTP + IMAP presets + Keychain/DPAPI/Vault) |
| `tmail send` | — | Send an email via flags, files, stdin, templates, globs, `--zip`, `--inline` |
| `tmail compose` | — | Interactive prompt or `$EDITOR` compose workflow |
| `tmail fetch [N]` | `inbox` | Fetch latest `N` emails via IMAP (`--unread`, `--from`, `--search`, `--folders`, `--json`) |
| `tmail read <id>` | — | Read a message by `#` index or UID (`--mark-read`, `--save-attachments [DIR]`, `--json`) |
| `tmail reply <id>` | — | Reply with `In-Reply-To` / `References` threading (`--all`, `--edit`, `-a`) |
| `tmail forward <id>` | — | Forward a message (preserves original attachments by default) |
| `tmail mark <ids...>` | — | Mark messages `--read`, `--unread`, `--star`, or `--unstar` |
| `tmail move <ids...>` | — | Move messages to another folder (`-d <Folder>`) |
| `tmail archive <ids...>` | — | Archive messages (auto-detects `Archive` / `[Gmail]/All Mail`) |
| `tmail delete <ids...>` | — | Move messages safely to Trash (`--permanent` to expunge) |
| `tmail watch` | — | Watch inbox for new mail (`--notify`, `--exec`, `--json`) |
| `tmail tui` | `ui` | **Opt-in** zero-dependency terminal inbox browser (never forced) |
| `tmail oauth` | — | `login`, `status`, `revoke` for Gmail / Microsoft 365 `XOAUTH2` |
| `tmail account` | — | `list`, `use`, `show`, `test`, `set-password`, `secure`, `remove` |
| `tmail contact` | — | `add`, `list`, `search`, `remove` contact aliases & groups |
| `tmail template` | — | `add`, `list`, `show`, `remove` reusable `{{variable}}` templates |
| `tmail signature` | — | `set`, `show`, `clear` default or per-account signatures |
| `tmail draft` | — | `list`, `show`, `send`, `remove` locally saved drafts |
| `tmail history` | `log` | View or export local sent-email log (`-n`, `--json`, `--clear`) |
| `tmail doctor` | — | Diagnostics, Termux CA certs, secret backend & plaintext security audit |
| `tmail completion` | — | Generate `bash`, `zsh`, `fish`, or `powershell` autocompletion script |
| `tmail help [topic]` | — | Built-in manual & topic guides (`examples`, `auth`, `termux`, or any command) |

### Environment Variables

| Variable | Purpose |
| :--- | :--- |
| `TMAIL_CONFIG_DIR` | Override config directory (`~/.config/tmail` on Linux/macOS/Termux, `%APPDATA%\tmail` on Windows) |
| `TMAIL_PASSWORD_<ACCOUNT>` | Account-specific password override (highest precedence) |
| `TMAIL_PASSWORD` | Fallback password override |
| `TMAIL_EDITOR` / `VISUAL` / `EDITOR` | Text editor used by `--edit` (falls back to `nano`, `vim`, `vi`, `notepad`) |
| `NO_COLOR` / `FORCE_COLOR` | Disable or force ANSI terminal colors |

### Config Directory Layout
```text
~/.config/tmail/           # (%APPDATA%\tmail\ on Windows)
├── config.json            # Account profiles & signatures — no plaintext passwords (0600)
├── secrets.vault.json     # Authenticated encrypted vault (PBKDF2-600k + HMAC, 0600)
├── secrets.dpapi.json     # Windows-only DPAPI user-encrypted blobs (no plaintext)
├── contacts.json          # Contact aliases & recipient groups
├── templates.json         # Saved {{variable}} templates
├── drafts/                # Locally saved unsent drafts (<id>.json)
└── history.jsonl          # Local send log (metadata only, no secrets)
```

---

## 🧪 Development & Tests

Tests use Python's built-in `unittest` module — zero test dependencies required:

```bash
git clone https://github.com/DustinS2S/t-mail.git
cd t-mail
PYTHONPATH=src python -m unittest discover -s tests -v
```

GitHub Actions automatically runs the full suite across **Ubuntu, macOS, and Windows** (Python 3.11–3.13), and the [Homebrew tap](https://github.com/DustinS2S/homebrew-tap) runs live macOS `brew install` + `brew test` on every formula update.

---

## 📄 License

Released under the [MIT License](./LICENSE).
