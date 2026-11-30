"""Configuration, provider presets, .env persistence, and credential resolution for t-mail."""

from __future__ import annotations

import getpass
import json
import os
import re
import shlex
import stat
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from tmail.secrets_store import (
    SecretStoreError,
    get_keyring_secret,
    get_vault_secret,
    purge_all_stored_secrets,
)


class ConfigError(Exception):
    """Raised when configuration is missing or invalid."""


ACCOUNT_NAME_RE = re.compile(r"^[a-zA-Z0-9._-]{1,32}$")
GMAIL_APP_PASS_SPACED_RE = re.compile(r"^[a-zA-Z]{4}(?: [a-zA-Z]{4}){3}$")


@dataclass(frozen=True)
class ProviderPreset:
    key: str
    label: str
    smtp_host: str
    smtp_port: int
    security: str  # "ssl" | "starttls" | "none"
    imap_host: str = ""
    imap_port: int = 993
    imap_security: str = "ssl"  # "ssl" | "starttls" | "none"
    note: str = ""


PROVIDER_PRESETS: Dict[str, ProviderPreset] = {
    "gmail": ProviderPreset(
        key="gmail",
        label="Gmail / Google Workspace",
        smtp_host="smtp.gmail.com",
        smtp_port=465,
        security="ssl",
        imap_host="imap.gmail.com",
        imap_port=993,
        imap_security="ssl",
        note="Use a 16-character Google App Password (https://myaccount.google.com/apppasswords).",
    ),
    "outlook": ProviderPreset(
        key="outlook",
        label="Outlook / Microsoft 365",
        smtp_host="smtp.office365.com",
        smtp_port=587,
        security="starttls",
        imap_host="outlook.office365.com",
        imap_port=993,
        imap_security="ssl",
        note="Requires SMTP AUTH / IMAP enabled and an app password if MFA is active.",
    ),
    "fastmail": ProviderPreset(
        key="fastmail",
        label="Fastmail",
        smtp_host="smtp.fastmail.com",
        smtp_port=465,
        security="ssl",
        imap_host="imap.fastmail.com",
        imap_port=993,
        imap_security="ssl",
        note="Create an app-specific password under Settings -> Privacy & Security.",
    ),
    "icloud": ProviderPreset(
        key="icloud",
        label="iCloud Mail",
        smtp_host="smtp.mail.me.com",
        smtp_port=587,
        security="starttls",
        imap_host="imap.mail.me.com",
        imap_port=993,
        imap_security="ssl",
        note="Use an app-specific password generated at appleid.apple.com.",
    ),
    "yahoo": ProviderPreset(
        key="yahoo",
        label="Yahoo Mail",
        smtp_host="smtp.mail.yahoo.com",
        smtp_port=465,
        security="ssl",
        imap_host="imap.mail.yahoo.com",
        imap_port=993,
        imap_security="ssl",
        note="Requires a Yahoo app password from Account Security.",
    ),
    "proton": ProviderPreset(
        key="proton",
        label="Proton Mail Bridge (local)",
        smtp_host="127.0.0.1",
        smtp_port=1025,
        security="starttls",
        imap_host="127.0.0.1",
        imap_port=1143,
        imap_security="starttls",
        note="Requires Proton Mail Bridge running locally.",
    ),
    "custom": ProviderPreset(
        key="custom",
        label="Custom SMTP / IMAP Server",
        smtp_host="",
        smtp_port=587,
        security="starttls",
        imap_host="",
        imap_port=993,
        imap_security="ssl",
        note="Enter your SMTP (and optional IMAP) host, port, and TLS mode.",
    ),
}

_SMTP_TO_IMAP: Dict[str, Tuple[str, int, str]] = {
    "smtp.gmail.com": ("imap.gmail.com", 993, "ssl"),
    "smtp.office365.com": ("outlook.office365.com", 993, "ssl"),
    "smtp-mail.outlook.com": ("outlook.office365.com", 993, "ssl"),
    "smtp.fastmail.com": ("imap.fastmail.com", 993, "ssl"),
    "smtp.mail.me.com": ("imap.mail.me.com", 993, "ssl"),
    "smtp.mail.yahoo.com": ("imap.mail.yahoo.com", 993, "ssl"),
    "127.0.0.1": ("127.0.0.1", 1143, "starttls"),
}


def validate_account_name(name: str) -> str:
    """Validate that an account profile name is a clean slug (prevents pasting passwords)."""
    cleaned = name.strip()
    if not ACCOUNT_NAME_RE.match(cleaned):
        raise ConfigError(
            "Invalid account profile name. Use 1-32 letters, numbers, '.', '-', or '_' with no spaces "
            "(e.g. 'gmail', 'work', 'personal')."
        )
    return cleaned


def normalize_secret(secret: str, host: str = "") -> str:
    """Normalize app passwords (e.g. strip spaces from Gmail's 4x4 grouped App Password)."""
    val = secret.strip()
    if "gmail" in host.lower() and GMAIL_APP_PASS_SPACED_RE.match(val):
        return val.replace(" ", "")
    return val


@dataclass
class AccountConfig:
    name: str
    email: str
    smtp_host: str
    smtp_port: int = 587
    security: str = "starttls"  # "ssl", "starttls", "none"
    imap_host: str = ""
    imap_port: int = 993
    imap_security: str = "ssl"  # "ssl", "starttls", "none"
    username: str = ""
    display_name: str = ""
    password_mode: str = "env"  # "env", "cmd", "store", "prompt"
    password_env: str = ""
    password_cmd: str = ""
    password: str = ""
    signature: str = ""
    timeout: int = 30

    def effective_username(self) -> str:
        return self.username or self.email

    def secret_key(self) -> str:
        """Stable account identifier used as the key inside OS keyrings and encrypted vaults."""
        return f"{self.name}:{self.email.lower()}"

    def effective_env_var(self) -> str:
        if self.password_env:
            return self.password_env
        safe = "".join(c if c.isalnum() else "_" for c in self.name.upper())
        return f"TMAIL_PASSWORD_{safe}"

    def effective_imap(self) -> Tuple[str, int, str]:
        """Return (imap_host, imap_port, imap_security), auto-inferring for known providers."""
        if self.imap_host:
            return self.imap_host, self.imap_port, self.imap_security
        inferred = _SMTP_TO_IMAP.get(self.smtp_host.lower())
        if inferred:
            return inferred
        if self.smtp_host.lower().startswith("smtp."):
            return "imap." + self.smtp_host[5:], 993, "ssl"
        return "", self.imap_port, self.imap_security

    def formatted_from(self) -> str:
        if self.display_name:
            return f"{self.display_name} <{self.email}>"
        return self.email

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "AccountConfig":
        allowed = {f.name for f in cls.__dataclass_fields__.values()}
        filtered = {k: v for k, v in data.items() if k in allowed}
        return cls(**filtered)


def is_termux() -> bool:
    """Detect whether we are running inside Termux on Android."""
    prefix = os.environ.get("PREFIX", "")
    return "com.termux" in prefix or os.environ.get("TERMUX_VERSION") is not None


def get_termux_ca_bundle() -> Optional[Path]:
    """Return Termux CA bundle path if present."""
    prefix = os.environ.get("PREFIX", "")
    if not prefix:
        return None
    candidate = Path(prefix) / "etc" / "ssl" / "certs" / "ca-certificates.crt"
    return candidate if candidate.is_file() else None


def get_config_dir() -> Path:
    """Return platform-appropriate configuration directory."""
    override = os.environ.get("TMAIL_CONFIG_DIR")
    if override:
        return Path(override).expanduser()

    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        if appdata:
            return Path(appdata) / "tmail"
        return Path.home() / ".config" / "tmail"

    xdg = os.environ.get("XDG_CONFIG_HOME")
    if xdg:
        return Path(xdg).expanduser() / "tmail"
    return Path.home() / ".config" / "tmail"


def ensure_private_file(path: Path) -> None:
    """Restrict file permissions to owner read/write on POSIX (Linux/macOS/Termux)."""
    if os.name == "posix":
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def check_file_permissions(path: Path) -> Optional[str]:
    """Return a warning message if a sensitive file is group/world readable on POSIX."""
    if os.name != "posix" or not path.exists():
        return None
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode & (stat.S_IRWXG | stat.S_IRWXO):
        return f"{path} has loose permissions ({oct(mode)}); run `chmod 600 {path}`."
    return None


def get_env_file(config_dir: Optional[Path] = None) -> Path:
    """Return path to t-mail's private .env file."""
    return (config_dir or get_config_dir()).expanduser() / ".env"


def load_env_file(config_dir: Optional[Path] = None) -> Dict[str, str]:
    """Parse KEY=VALUE pairs from t-mail's private .env file."""
    env_path = get_env_file(config_dir)
    if not env_path.is_file():
        return {}
    values: Dict[str, str] = {}
    try:
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            if line.startswith("export "):
                line = line[len("export "):].strip()
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
                val = val[1:-1]
            if key:
                values[key] = val
    except OSError:
        return {}
    return values


def save_env_var(key: str, value: str, config_dir: Optional[Path] = None) -> Path:
    """Persist KEY=VALUE into t-mail's private .env file (0600 on POSIX/Termux)."""
    target_dir = (config_dir or get_config_dir()).expanduser()
    target_dir.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        try:
            os.chmod(target_dir, 0o700)
        except OSError:
            pass

    env_path = target_dir / ".env"
    existing = load_env_file(target_dir)
    existing[key.strip()] = value

    # Escape single quotes safely or quote with double quotes
    lines = ["# t-mail local environment secrets (keep private)"]
    for k in sorted(existing.keys()):
        escaped = existing[k].replace("\\", "\\\\").replace('"', '\\"')
        lines.append(f'{k}="{escaped}"')
    env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    ensure_private_file(env_path)
    return env_path


def remove_env_var(key: str, config_dir: Optional[Path] = None) -> bool:
    """Remove KEY from legacy .env file, deleting .env completely if no entries remain."""
    target_dir = (config_dir or get_config_dir()).expanduser()
    env_path = target_dir / ".env"
    if not env_path.is_file():
        return False
    existing = load_env_file(target_dir)
    if key not in existing:
        return False
    del existing[key]
    if not existing:
        env_path.unlink()
        return True
    lines = ["# t-mail local environment secrets (keep private)"]
    for k in sorted(existing.keys()):
        escaped = existing[k].replace("\\", "\\\\").replace('"', '\\"')
        lines.append(f'{k}="{escaped}"')
    env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    ensure_private_file(env_path)
    return True


class ConfigStore:
    """Manages t-mail accounts and global settings stored in config.json."""

    def __init__(self, config_dir: Optional[Path] = None) -> None:
        self.config_dir = (config_dir or get_config_dir()).expanduser()
        self.config_file = self.config_dir / "config.json"

    def _ensure_dir(self) -> None:
        self.config_dir.mkdir(parents=True, exist_ok=True)
        if os.name == "posix":
            try:
                os.chmod(self.config_dir, 0o700)
            except OSError:
                pass

    def load_raw(self) -> Dict[str, Any]:
        if not self.config_file.exists():
            return {"default_account": "", "default_signature": "", "accounts": {}}
        try:
            data = json.loads(self.config_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ConfigError(f"Failed to read config at {self.config_file}: {exc}") from exc
        data.setdefault("default_account", "")
        data.setdefault("default_signature", "")
        data.setdefault("accounts", {})
        return data

    def save_raw(self, data: Dict[str, Any]) -> None:
        self._ensure_dir()
        self.config_file.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        ensure_private_file(self.config_file)

    def list_accounts(self) -> List[AccountConfig]:
        raw = self.load_raw()
        accounts: List[AccountConfig] = []
        for name, item in raw.get("accounts", {}).items():
            entry = dict(item)
            entry.setdefault("name", name)
            accounts.append(AccountConfig.from_dict(entry))
        return accounts

    def get_default_account_name(self) -> str:
        raw = self.load_raw()
        default = raw.get("default_account", "")
        if default and default in raw.get("accounts", {}):
            return default
        accounts = list(raw.get("accounts", {}).keys())
        return accounts[0] if accounts else ""

    def get_account(self, name: Optional[str] = None) -> AccountConfig:
        raw = self.load_raw()
        accounts = raw.get("accounts", {})
        if not accounts:
            raise ConfigError("No email accounts configured. Run `tmail init` to set one up.")
        target = name or self.get_default_account_name()
        if target not in accounts:
            available = ", ".join(sorted(accounts.keys()))
            raise ConfigError(f"Account '{target}' not found. Available: {available}")
        entry = dict(accounts[target])
        entry["name"] = target
        return AccountConfig.from_dict(entry)

    def save_account(self, account: AccountConfig, set_default: bool = False) -> None:
        raw = self.load_raw()
        raw["accounts"][account.name] = account.to_dict()
        if set_default or not raw.get("default_account"):
            raw["default_account"] = account.name
        self.save_raw(raw)

    def set_default_account(self, name: str) -> None:
        raw = self.load_raw()
        if name not in raw.get("accounts", {}):
            raise ConfigError(f"Account '{name}' does not exist.")
        raw["default_account"] = name
        self.save_raw(raw)

    def remove_account(self, name: str) -> bool:
        raw = self.load_raw()
        accounts = raw.get("accounts", {})
        if name not in accounts:
            return False
        entry = dict(accounts[name])
        entry["name"] = name
        acct = AccountConfig.from_dict(entry)
        del accounts[name]
        if raw.get("default_account") == name:
            remaining = sorted(accounts.keys())
            raw["default_account"] = remaining[0] if remaining else ""
        self.save_raw(raw)
        purge_all_stored_secrets(acct.secret_key(), self.config_dir)
        purge_all_stored_secrets(f"oauth2:{acct.secret_key()}", self.config_dir)
        remove_env_var(acct.effective_env_var(), self.config_dir)
        return True

    def get_signature(self, account_name: Optional[str] = None) -> str:
        raw = self.load_raw()
        if account_name and account_name in raw.get("accounts", {}):
            acct_sig = raw["accounts"][account_name].get("signature", "")
            if acct_sig:
                return acct_sig
        return raw.get("default_signature", "")

    def set_signature(self, text: str, account_name: Optional[str] = None) -> None:
        raw = self.load_raw()
        if account_name:
            if account_name not in raw.get("accounts", {}):
                raise ConfigError(f"Account '{account_name}' does not exist.")
            raw["accounts"][account_name]["signature"] = text
        else:
            raw["default_signature"] = text
        self.save_raw(raw)


def split_command(command: str) -> List[str]:
    """Split a shell-like command string cleanly on both POSIX/Termux and Windows."""
    if os.name == "nt":
        tokens = shlex.split(command, posix=False)
        cleaned: List[str] = []
        for tok in tokens:
            if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in ('"', "'"):
                cleaned.append(tok[1:-1])
            else:
                cleaned.append(tok)
        return cleaned
    return shlex.split(command, posix=True)


def resolve_password(
    account: AccountConfig,
    allow_prompt: bool = True,
    config_dir: Optional[Path] = None,
    vault_passphrase: Optional[str] = None,
) -> str:
    """Resolve account password with strict security precedence.

    Precedence:
    1. Process environment variable (TMAIL_PASSWORD_<ACCOUNT> or TMAIL_PASSWORD)
    2. OS native keyring (`keyring` mode: macOS Keychain / Windows DPAPI / Linux Secret Service)
    3. Authenticated encrypted vault (`vault` mode: PBKDF2-HMAC-SHA256 + Encrypt-then-MAC)
    4. External password manager command (`cmd` mode: e.g. `pass`, `op`, `bw`)
    5. Legacy private .env or legacy `store` in config.json (migrate via `tmail account secure`)
    6. Interactive hidden `getpass` prompt (when allow_prompt is True and stdin is a TTY)
    """
    cfg_dir = (config_dir or get_config_dir()).expanduser()
    env_var = account.effective_env_var()
    for var in (env_var, "TMAIL_PASSWORD"):
        val = os.environ.get(var)
        if val:
            return normalize_secret(val, account.smtp_host)

    mode = account.password_mode.lower()

    if mode == "keyring":
        try:
            secret = get_keyring_secret(account.secret_key(), cfg_dir)
        except SecretStoreError as exc:
            raise ConfigError(str(exc)) from exc
        if secret:
            return normalize_secret(secret, account.smtp_host)
        raise ConfigError(
            f"No password found in OS keyring for {account.email}. "
            f"Run `tmail account set-password {account.name}` to save it."
        )

    if mode == "vault":
        try:
            secret = get_vault_secret(
                account.secret_key(),
                cfg_dir,
                passphrase=vault_passphrase,
                allow_prompt=allow_prompt,
            )
        except SecretStoreError as exc:
            raise ConfigError(str(exc)) from exc
        if secret:
            return normalize_secret(secret, account.smtp_host)
        raise ConfigError(
            f"No password found in encrypted vault for {account.email}. "
            f"Run `tmail account set-password {account.name}` to save it."
        )

    if mode == "cmd" or (account.password_cmd and mode != "prompt"):
        if not account.password_cmd:
            raise ConfigError(f"Account '{account.name}' is set to command auth but has no password_cmd.")
        try:
            args = split_command(account.password_cmd)
            proc = subprocess.run(
                args,
                capture_output=True,
                text=True,
                timeout=15,
                check=True,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise ConfigError(f"password_cmd failed for account '{account.name}': {exc}") from exc
        secret = proc.stdout.strip()
        if not secret:
            raise ConfigError(f"password_cmd returned empty output for account '{account.name}'.")
        return normalize_secret(secret, account.smtp_host)

    if mode == "env":
        dot_env = load_env_file(cfg_dir)
        for var in (env_var, "TMAIL_PASSWORD"):
            val = dot_env.get(var)
            if val:
                return normalize_secret(val, account.smtp_host)

    if mode == "store" and account.password:
        return normalize_secret(account.password, account.smtp_host)

    if allow_prompt and sys.stdin.isatty():
        entered = getpass.getpass(f"Password / App Password for {account.email}: ")
        return normalize_secret(entered, account.smtp_host)

    raise ConfigError(
        f"No password available for {account.email}. "
        f"Run `tmail account set-password {account.name}` or set {env_var}."
    )
