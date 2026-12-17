"""Zero-dependency secure credential storage for t-mail.

Backends (pure Python stdlib — zero external packages):
  1. macOS Keychain      - via `/usr/bin/security -i` (stdin, never in argv)
  2. Windows DPAPI       - via `ctypes.windll.crypt32.CryptProtectData` (user-bound encryption)
  3. Linux Secret Service - via `secret-tool` (GNOME Keyring / KWallet, stdin)
  4. Encrypted Vault     - PBKDF2-HMAC-SHA256 (600,000 iters) + HMAC-SHA256-CTR + Encrypt-then-MAC
                           (works everywhere including Termux & headless Linux, chmod 0600)
"""

from __future__ import annotations

import base64
import getpass
import hashlib
import hmac
import json
import os
import secrets
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Dict, Optional

SERVICE_NAME = "t-mail"
VAULT_VERSION = 2
PBKDF2_ITERATIONS = 600_000
MAX_PBKDF2_ITERATIONS = 10_000_000


class SecretStoreError(Exception):
    """Raised when storing, retrieving, or decrypting a credential fails."""


def _ensure_private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass


def _ensure_private_file(path: Path) -> None:
    if os.name == "posix":
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def write_private_text(path: Path, text: str) -> None:
    """Atomically write UTF-8 text to a file created with 0o600 permissions (no TOCTOU window)."""
    _ensure_private_dir(path.parent)
    tmp_path = path.parent / f".{path.name}.{secrets.token_hex(6)}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    try:
        fd = os.open(str(tmp_path), flags, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        _ensure_private_file(tmp_path)
        os.replace(tmp_path, path)
        _ensure_private_file(path)
    except BaseException:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise


def detect_os_keyring_backend() -> Optional[str]:
    """Return the native OS keyring backend name if available on this host."""
    if sys.platform == "win32":
        return "windows-dpapi"
    if sys.platform == "darwin" and shutil.which("security"):
        return "macos-keychain"
    if (
        sys.platform.startswith("linux")
        and shutil.which("secret-tool")
        and os.environ.get("DBUS_SESSION_BUS_ADDRESS")
    ):
        return "linux-secret-service"
    return None


def os_keyring_label(backend: Optional[str] = None) -> str:
    """Human-readable label for the detected native keyring backend."""
    active = backend if backend is not None else detect_os_keyring_backend()
    labels = {
        "windows-dpapi": "Windows DPAPI (CryptProtectData)",
        "macos-keychain": "macOS Keychain",
        "linux-secret-service": "Linux Secret Service (secret-tool)",
    }
    return labels.get(active or "", "None (use Encrypted Vault)")


# ---------------------------------------------------------------------------
# Backend 1: Windows DPAPI (ctypes crypt32, user-bound encryption)
# ---------------------------------------------------------------------------

def _dpapi_protect(plaintext: bytes, entropy: bytes) -> bytes:
    import ctypes
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [
            ("cbData", wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_char)),
        ]

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    CRYPTPROTECT_UI_FORBIDDEN = 0x1

    in_buf = ctypes.create_string_buffer(plaintext, len(plaintext))
    ent_buf = ctypes.create_string_buffer(entropy, len(entropy))
    in_blob = DATA_BLOB(len(plaintext), in_buf)
    ent_blob = DATA_BLOB(len(entropy), ent_buf)
    out_blob = DATA_BLOB()

    ok = crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "t-mail credential",
        ctypes.byref(ent_blob),
        None,
        None,
        CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise SecretStoreError("Windows DPAPI CryptProtectData failed.")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def _dpapi_unprotect(ciphertext: bytes, entropy: bytes) -> bytes:
    import ctypes
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [
            ("cbData", wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_char)),
        ]

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    CRYPTPROTECT_UI_FORBIDDEN = 0x1

    in_buf = ctypes.create_string_buffer(ciphertext, len(ciphertext))
    ent_buf = ctypes.create_string_buffer(entropy, len(entropy))
    in_blob = DATA_BLOB(len(ciphertext), in_buf)
    ent_blob = DATA_BLOB(len(entropy), ent_buf)
    out_blob = DATA_BLOB()

    ok = crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        ctypes.byref(ent_blob),
        None,
        None,
        CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise SecretStoreError("Windows DPAPI CryptUnprotectData failed (wrong user or corrupted vault).")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def _dpapi_file(config_dir: Path) -> Path:
    return config_dir / "secrets.dpapi.json"


def _dpapi_store(account_key: str, secret: str, config_dir: Path) -> None:
    _ensure_private_dir(config_dir)
    path = _dpapi_file(config_dir)
    data: Dict[str, str] = {}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except (OSError, json.JSONDecodeError):
            data = {}
    entropy = f"{SERVICE_NAME}-dpapi-v1:{account_key}".encode("utf-8")
    protected = _dpapi_protect(secret.encode("utf-8"), entropy)
    data[account_key] = base64.b64encode(protected).decode("ascii")
    write_private_text(path, json.dumps(data, indent=2) + "\n")


def _dpapi_get(account_key: str, config_dir: Path) -> Optional[str]:
    path = _dpapi_file(config_dir)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SecretStoreError(f"Failed to read DPAPI vault {path}: {exc}") from exc
    b64 = data.get(account_key) if isinstance(data, dict) else None
    if not b64:
        return None
    entropy = f"{SERVICE_NAME}-dpapi-v1:{account_key}".encode("utf-8")
    raw = _dpapi_unprotect(base64.b64decode(b64), entropy)
    return raw.decode("utf-8")


def _dpapi_delete(account_key: str, config_dir: Path) -> bool:
    path = _dpapi_file(config_dir)
    if not path.is_file():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    if not isinstance(data, dict) or account_key not in data:
        return False
    del data[account_key]
    if data:
        write_private_text(path, json.dumps(data, indent=2) + "\n")
    else:
        path.unlink()
    return True


# ---------------------------------------------------------------------------
# Backend 2: macOS Keychain (`security -i` over stdin — secret never in argv)
# ---------------------------------------------------------------------------

def _escape_security_arg(val: str) -> str:
    return val.replace("\\", "\\\\").replace('"', '\\"')


def _macos_keychain_store(account_key: str, secret: str) -> None:
    if any(ch in account_key for ch in ("\n", "\r", "\x00")):
        raise SecretStoreError("Account key cannot contain newline or null characters.")
    if any(ch in secret for ch in ("\n", "\r", "\x00")):
        raise SecretStoreError("Password cannot contain newline or null characters.")
    cmd_line = (
        f'add-generic-password -U '
        f'-a "{_escape_security_arg(account_key)}" '
        f'-s "{SERVICE_NAME}" '
        f'-w "{_escape_security_arg(secret)}"\n'
    )
    proc = subprocess.run(
        ["security", "-i"],
        input=cmd_line,
        capture_output=True,
        text=True,
        timeout=15,
    )
    if proc.returncode != 0:
        raise SecretStoreError(f"macOS Keychain store failed: {proc.stderr.strip() or 'unknown error'}")


def _macos_keychain_get(account_key: str) -> Optional[str]:
    proc = subprocess.run(
        ["security", "find-generic-password", "-a", account_key, "-s", SERVICE_NAME, "-w"],
        capture_output=True,
        text=True,
        timeout=15,
    )
    if proc.returncode != 0:
        return None
    return proc.stdout.rstrip("\r\n")


def _macos_keychain_delete(account_key: str) -> bool:
    proc = subprocess.run(
        ["security", "delete-generic-password", "-a", account_key, "-s", SERVICE_NAME],
        capture_output=True,
        text=True,
        timeout=15,
    )
    return proc.returncode == 0


# ---------------------------------------------------------------------------
# Backend 3: Linux Secret Service (`secret-tool` via stdin — secret never in argv)
# ---------------------------------------------------------------------------

def _linux_secret_store(account_key: str, secret: str) -> None:
    proc = subprocess.run(
        [
            "secret-tool",
            "store",
            f"--label=t-mail ({account_key})",
            "service",
            SERVICE_NAME,
            "account",
            account_key,
        ],
        input=secret,
        capture_output=True,
        text=True,
        timeout=15,
    )
    if proc.returncode != 0:
        raise SecretStoreError(f"Linux Secret Service store failed: {proc.stderr.strip() or 'unknown error'}")


def _linux_secret_get(account_key: str) -> Optional[str]:
    proc = subprocess.run(
        ["secret-tool", "lookup", "service", SERVICE_NAME, "account", account_key],
        capture_output=True,
        text=True,
        timeout=15,
    )
    if proc.returncode != 0:
        return None
    val = proc.stdout.rstrip("\r\n")
    return val if val else None


def _linux_secret_delete(account_key: str) -> bool:
    proc = subprocess.run(
        ["secret-tool", "clear", "service", SERVICE_NAME, "account", account_key],
        capture_output=True,
        text=True,
        timeout=15,
    )
    return proc.returncode == 0


# ---------------------------------------------------------------------------
# Unified OS Keyring Interface
# ---------------------------------------------------------------------------

def store_keyring_secret(account_key: str, secret: str, config_dir: Path) -> str:
    """Store secret in the native OS keyring. Returns the backend identifier used."""
    backend = detect_os_keyring_backend()
    if backend == "windows-dpapi":
        _dpapi_store(account_key, secret, config_dir)
        return backend
    if backend == "macos-keychain":
        _macos_keychain_store(account_key, secret)
        return backend
    if backend == "linux-secret-service":
        _linux_secret_store(account_key, secret)
        return backend
    raise SecretStoreError(
        "No native OS keyring is available on this system (e.g. Termux or headless Linux). "
        "Use `vault` (passphrase-encrypted vault) or `cmd` (pass/op/bw) instead."
    )


def get_keyring_secret(account_key: str, config_dir: Path) -> Optional[str]:
    backend = detect_os_keyring_backend()
    if backend == "windows-dpapi":
        return _dpapi_get(account_key, config_dir)
    if backend == "macos-keychain":
        return _macos_keychain_get(account_key)
    if backend == "linux-secret-service":
        return _linux_secret_get(account_key)
    return None


def delete_keyring_secret(account_key: str, config_dir: Path) -> bool:
    backend = detect_os_keyring_backend()
    if backend == "windows-dpapi":
        return _dpapi_delete(account_key, config_dir)
    if backend == "macos-keychain":
        return _macos_keychain_delete(account_key)
    if backend == "linux-secret-service":
        return _linux_secret_delete(account_key)
    return False


# ---------------------------------------------------------------------------
# Backend 4: Cross-Platform Authenticated Encrypted Vault (Zero Dependencies)
# PBKDF2-HMAC-SHA256 (600,000 iters) + HMAC-SHA256-CTR + Encrypt-then-MAC
# ---------------------------------------------------------------------------

def _derive_keys_v1(passphrase: str, salt: bytes, iterations: int) -> tuple[bytes, bytes]:
    master = hashlib.pbkdf2_hmac(
        "sha256",
        passphrase.encode("utf-8"),
        salt,
        iterations,
        dklen=64,
    )
    return master[:32], master[32:]


def _derive_keys_v2(passphrase: str, salt: bytes, iterations: int) -> tuple[bytes, bytes]:
    """Derive a single 32-byte PBKDF2 master key, then domain-separate enc and mac keys via HMAC."""
    master = hashlib.pbkdf2_hmac(
        "sha256",
        passphrase.encode("utf-8"),
        salt,
        iterations,
        dklen=32,
    )
    enc_key = hmac.new(master, b"tmail-vault-v2-enc", hashlib.sha256).digest()
    mac_key = hmac.new(master, b"tmail-vault-v2-mac", hashlib.sha256).digest()
    return enc_key, mac_key


def _hmac_ctr_keystream(enc_key: bytes, nonce: bytes, length: int) -> bytes:
    chunks = bytearray()
    counter = 0
    while len(chunks) < length:
        block = hmac.new(enc_key, nonce + counter.to_bytes(8, "big"), hashlib.sha256).digest()
        chunks.extend(block)
        counter += 1
    return bytes(chunks[:length])


def encrypt_vault_value(
    plaintext: str,
    passphrase: str,
    *,
    aad: str,
    iterations: int = PBKDF2_ITERATIONS,
) -> Dict[str, object]:
    """Encrypt plaintext using PBKDF2-HMAC-SHA256 + HMAC-SHA256-CTR + Encrypt-then-MAC."""
    if not passphrase:
        raise SecretStoreError("Vault passphrase cannot be empty.")
    if not (1 <= iterations <= MAX_PBKDF2_ITERATIONS):
        raise SecretStoreError("Invalid vault PBKDF2 iteration count.")
    salt = secrets.token_bytes(16)
    nonce = secrets.token_bytes(16)
    enc_key, mac_key = _derive_keys_v2(passphrase, salt, iterations)

    pt_bytes = plaintext.encode("utf-8")
    ks = _hmac_ctr_keystream(enc_key, nonce, len(pt_bytes))
    ct_bytes = bytes(a ^ b for a, b in zip(pt_bytes, ks))

    aad_bytes = f"tmail-vault-v{VAULT_VERSION}|{aad}".encode("utf-8")
    mac_input = aad_bytes + iterations.to_bytes(4, "big") + salt + nonce + ct_bytes
    tag = hmac.new(mac_key, mac_input, hashlib.sha256).digest()

    return {
        "v": VAULT_VERSION,
        "kdf": "pbkdf2-hmac-sha256",
        "iter": iterations,
        "salt": base64.b64encode(salt).decode("ascii"),
        "nonce": base64.b64encode(nonce).decode("ascii"),
        "ct": base64.b64encode(ct_bytes).decode("ascii"),
        "tag": base64.b64encode(tag).decode("ascii"),
    }


def decrypt_vault_value(entry: Dict[str, object], passphrase: str, *, aad: str) -> str:
    """Verify HMAC tag (Encrypt-then-MAC) and decrypt a v1 or v2 vault entry."""
    if not passphrase:
        raise SecretStoreError("Vault passphrase is required to unlock credentials.")
    try:
        version = int(entry["v"])
        iterations = int(entry["iter"])
        salt = base64.b64decode(str(entry["salt"]))
        nonce = base64.b64decode(str(entry["nonce"]))
        ct_bytes = base64.b64decode(str(entry["ct"]))
        tag = base64.b64decode(str(entry["tag"]))
    except (KeyError, ValueError, TypeError) as exc:
        raise SecretStoreError("Corrupted encrypted vault entry.") from exc

    if version not in (1, VAULT_VERSION):
        raise SecretStoreError(f"Unsupported vault version: {version}")
    if not (1 <= iterations <= MAX_PBKDF2_ITERATIONS):
        raise SecretStoreError("Invalid vault PBKDF2 iteration count.")
    if len(salt) < 8 or len(nonce) < 8:
        raise SecretStoreError("Corrupted encrypted vault entry.")

    derive_fn = _derive_keys_v1 if version == 1 else _derive_keys_v2
    enc_key, mac_key = derive_fn(passphrase, salt, iterations)
    aad_bytes = f"tmail-vault-v{version}|{aad}".encode("utf-8")
    mac_input = aad_bytes + iterations.to_bytes(4, "big") + salt + nonce + ct_bytes
    expected_tag = hmac.new(mac_key, mac_input, hashlib.sha256).digest()

    if not hmac.compare_digest(tag, expected_tag):
        raise SecretStoreError("Invalid vault passphrase or tampered vault entry.")

    ks = _hmac_ctr_keystream(enc_key, nonce, len(ct_bytes))
    pt_bytes = bytes(a ^ b for a, b in zip(ct_bytes, ks))
    return pt_bytes.decode("utf-8")


def vault_file_path(config_dir: Path) -> Path:
    return config_dir / "secrets.vault.json"


def store_vault_secret(
    account_key: str,
    secret: str,
    passphrase: str,
    config_dir: Path,
    *,
    iterations: int = PBKDF2_ITERATIONS,
) -> Path:
    """Encrypt and save a secret into secrets.vault.json (0600 on POSIX/Termux)."""
    _ensure_private_dir(config_dir)
    path = vault_file_path(config_dir)
    vault: Dict[str, object] = {}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                vault = loaded
        except (OSError, json.JSONDecodeError):
            vault = {}

    vault[account_key] = encrypt_vault_value(
        secret,
        passphrase,
        aad=account_key,
        iterations=iterations,
    )
    write_private_text(path, json.dumps(vault, indent=2) + "\n")
    return path


def get_vault_secret(
    account_key: str,
    config_dir: Path,
    *,
    passphrase: Optional[str] = None,
    allow_prompt: bool = True,
) -> Optional[str]:
    """Unlock and return a secret from secrets.vault.json."""
    path = vault_file_path(config_dir)
    if not path.is_file():
        return None
    try:
        vault = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SecretStoreError(f"Failed to read encrypted vault {path}: {exc}") from exc

    entry = vault.get(account_key) if isinstance(vault, dict) else None
    if not isinstance(entry, dict):
        return None

    secret_pass = passphrase or os.environ.get("TMAIL_VAULT_PASS")
    if not secret_pass:
        if allow_prompt and sys.stdin.isatty():
            secret_pass = getpass.getpass("t-mail vault passphrase: ")
        else:
            raise SecretStoreError(
                "Vault passphrase required. Set TMAIL_VAULT_PASS or run interactively."
            )
    return decrypt_vault_value(entry, secret_pass, aad=account_key)


def delete_vault_secret(account_key: str, config_dir: Path) -> bool:
    path = vault_file_path(config_dir)
    if not path.is_file():
        return False
    try:
        vault = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    if not isinstance(vault, dict) or account_key not in vault:
        return False
    del vault[account_key]
    if vault:
        write_private_text(path, json.dumps(vault, indent=2) + "\n")
    else:
        path.unlink()
    return True


def purge_all_stored_secrets(account_key: str, config_dir: Path) -> None:
    """Best-effort removal of an account's secret from keyring and encrypted vault."""
    try:
        delete_keyring_secret(account_key, config_dir)
    except SecretStoreError:
        pass
    try:
        delete_vault_secret(account_key, config_dir)
    except SecretStoreError:
        pass
