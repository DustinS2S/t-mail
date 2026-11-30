# t-mail v0.4.0 — Feature Release Notes

**t-mail** is a fast, lightweight, **zero-dependency** CLI email client built for **Terminal & Termux**. Send, fetch, read, reply, forward, triage, and watch your inbox without ever leaving your shell — with native encrypted credential storage and a strictly opt-in TUI.

---

## Highlights in v0.4.0

### 1. Complete Daily Email Loop
- **Short fetch shortcuts (`1..N` / `#1..#N`)** — Run `tmail fetch 20`, then simply run `tmail read 1`, `tmail reply 2`, or `tmail archive 1 2 3` instead of typing long IMAP UIDs. Full numeric UIDs still work anytime.
- **Threaded `tmail reply <id>`** — Automatically sets `In-Reply-To` and `References` headers so Gmail, Outlook, and Apple Mail keep threads intact. Supports `--all` (reply-all, auto-excluding yourself), message quoting, `-a` attachments, `--markdown`, and `$EDITOR`.
- **Smart `tmail forward <id>`** — Forwards messages cleanly and **automatically preserves original attachments** (pass `--no-original-attachments` to omit them).
- **Inbox triage from your shell** —
  - `tmail mark 1 2 --read` / `--unread` / `--star` / `--unstar`
  - `tmail archive 1 2 3` *(auto-detects `Archive` / `[Gmail]/All Mail`)*
  - `tmail move 1 -d Work`
  - `tmail delete 1` *(safely moves to Trash; pass `--permanent` to expunge)*

### 2. Built for Power Users & Custom Wrappers
- **Strictly Opt-In Mini TUI (`tmail tui` / `tmail ui`)** — Lightweight zero-dependency inbox browser (`j/k` navigate, `Enter` read, `r` reply, `c` compose, `a` archive, `d` delete, `u` toggle unread, `s` save attachments). **Never forced on you** — every CLI command remains 100% stateless and `--json`-ready if you prefer scripts or your own wrapper.
- **Live Inbox Watcher (`tmail watch`)** — Poll for newly arriving mail with native notifications (`--notify` on **Termux Android**, **macOS Notification Center**, and **Linux `notify-send`**), `--json` JSONL streaming, or custom shell hooks (`--exec` with `TMAIL_NEW_UID`, `TMAIL_NEW_FROM`, `TMAIL_NEW_SUBJECT`, `TMAIL_NEW_DATE`).
- **Shell Autocompletion (`tmail completion`)** — Dynamic tab completion for **Bash, Zsh, Fish, and PowerShell**, including live completion of your saved contact aliases, templates, and accounts.
- **Smart Attachments** — Cross-platform glob patterns (`-a "reports/*.pdf"`), automatic directory zipping (`-a ./logs/`), multi-file zip bundling (`--zip pack.zip`), and inline CID images (`--inline logo.png`) for HTML & Markdown emails.

### 3. Zero-Plaintext Security & Enterprise Auth
- **OS-Native Encrypted Credential Storage (Default)** — Zero plaintext passwords written to disk:
  - **macOS:** macOS Keychain (piped via `stdin`, never exposed in process arguments or shell history)
  - **Windows:** Windows DPAPI (`CryptProtectData` bound to your Windows user account)
  - **Linux Desktop:** Freedesktop Secret Service (`secret-tool` via `stdin`)
  - **Termux & Headless Linux:** Authenticated Encrypted Vault (**PBKDF2-HMAC-SHA256 600,000 iterations** + HMAC-SHA256-CTR + Encrypt-then-MAC, `chmod 0600`)
- **Zero-Dependency OAuth2 (`XOAUTH2`)** — Built-in PKCE browser login and automatic token refresh for **Gmail** and **Microsoft 365 / Outlook** (`tmail oauth login`).
- **Security Audit & Migration** — Run `tmail doctor` to audit permissions and verify zero plaintext secrets exist on disk, `tmail account set-password` to rotate credentials, or `tmail account secure` to migrate any legacy plaintext password into encrypted storage.

### 4. Extensive Built-In Offline Documentation
- `tmail --help` & `tmail <command> --help` include copy-pasteable examples for every command.
- `tmail help [overview|examples|auth|termux|<command>]` & `tmail --help-all` give you the complete offline manual right in your terminal.

---

## Install & Upgrade

### Homebrew (macOS & Linux)
```bash
# Fresh install
brew install dustins2s/tap/t-mail

# Upgrade existing install
brew update && brew upgrade dustins2s/tap/t-mail
```

### Termux (Android)
```bash
pkg update && pkg install python git ca-certificates nano
pip install --upgrade git+https://github.com/DustinS2S/t-mail.git
```

### `uv` / `pip` (Windows, Linux & macOS)
```bash
uv tool install --upgrade git+https://github.com/DustinS2S/t-mail.git
# or
pip install --upgrade git+https://github.com/DustinS2S/t-mail.git
```

---

## 30-Second Quick Start

```bash
# 1. Configure your account (SMTP + IMAP + encrypted storage)
tmail init

# 2. Fetch & read your latest 20 emails
tmail fetch 20
tmail read 1

# 3. Reply, forward, or archive
tmail reply 1 -m "Thanks — looks great!"
tmail forward 1 -t colleague@example.com -m "FYI, attachments included."
tmail archive 1

# 4. Send with Markdown + attachments (or preview with --dry-run)
tmail send -t alice@example.com -s "Update" -f ./notes.md --markdown -a ./report.pdf --dry-run

# 5. Optional: launch the opt-in TUI or watch for live mail
tmail tui
tmail watch --notify
```

---

## Upgrading from `v0.1.x` / `v0.2.x`?
If you previously saved a password in `config.json` or `.env`, run:
```bash
tmail account secure
tmail doctor
```
This migrates your password into your OS Keychain / DPAPI / encrypted vault and removes the plaintext file automatically.
