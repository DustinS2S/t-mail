"""Tests for OS-native keyring backends, encrypted vault, and secret migration."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from tmail.cli import main
from tmail.config import AccountConfig, ConfigStore, resolve_password, save_env_var
from tmail.secrets_store import (
    SecretStoreError,
    _macos_keychain_store,
    _linux_secret_store,
    decrypt_vault_value,
    delete_vault_secret,
    encrypt_vault_value,
    get_keyring_secret,
    get_vault_secret,
    store_keyring_secret,
    store_vault_secret,
    vault_file_path,
)


class TestEncryptedVault(unittest.TestCase):
    def test_encrypt_decrypt_roundtrip_and_unique_nonces(self) -> None:
        e1 = encrypt_vault_value("super-secret-app-pass", "my-strong-passphrase", aad="gmail:u@ex.com", iterations=1000)
        e2 = encrypt_vault_value("super-secret-app-pass", "my-strong-passphrase", aad="gmail:u@ex.com", iterations=1000)
        self.assertNotEqual(e1["salt"], e2["salt"])
        self.assertNotEqual(e1["nonce"], e2["nonce"])
        self.assertNotEqual(e1["ct"], e2["ct"])
        self.assertNotIn("super-secret-app-pass", json.dumps(e1))

        self.assertEqual(decrypt_vault_value(e1, "my-strong-passphrase", aad="gmail:u@ex.com"), "super-secret-app-pass")

    def test_wrong_passphrase_or_tampering_rejected(self) -> None:
        entry = encrypt_vault_value("top-secret", "correct-horse", aad="acct:u@ex.com", iterations=1000)

        with self.assertRaises(SecretStoreError):
            decrypt_vault_value(entry, "wrong-horse", aad="acct:u@ex.com")

        # Tampered AAD (swapping entry to another account) must fail HMAC verification
        with self.assertRaises(SecretStoreError):
            decrypt_vault_value(entry, "correct-horse", aad="other:u@ex.com")

        # Tampered ciphertext must fail Encrypt-then-MAC verification
        tampered = dict(entry)
        tampered["ct"] = "AAAA" + str(entry["ct"])[4:]
        with self.assertRaises(SecretStoreError):
            decrypt_vault_value(tampered, "correct-horse", aad="acct:u@ex.com")

    def test_vault_file_store_get_and_delete(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_dir = Path(tmpdir)
            path = store_vault_secret("work:me@ex.com", "secret-123", "vaultpass123", cfg_dir, iterations=1000)
            self.assertTrue(path.is_file())
            self.assertNotIn("secret-123", path.read_text(encoding="utf-8"))

            with mock.patch.dict(os.environ, {"TMAIL_VAULT_PASS": "vaultpass123"}, clear=False):
                self.assertEqual(get_vault_secret("work:me@ex.com", cfg_dir, allow_prompt=False), "secret-123")

            self.assertTrue(delete_vault_secret("work:me@ex.com", cfg_dir))
            self.assertFalse(vault_file_path(cfg_dir).exists())


class TestNativeKeyringBackends(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "Windows DPAPI test")
    def test_windows_dpapi_real_roundtrip_zero_plaintext(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_dir = Path(tmpdir)
            backend = store_keyring_secret("gmail:me@gmail.com", "my-dpapi-secret-xyz", cfg_dir)
            self.assertEqual(backend, "windows-dpapi")

            raw_disk = (cfg_dir / "secrets.dpapi.json").read_text(encoding="utf-8")
            self.assertNotIn("my-dpapi-secret-xyz", raw_disk)
            self.assertEqual(get_keyring_secret("gmail:me@gmail.com", cfg_dir), "my-dpapi-secret-xyz")

    @mock.patch("tmail.secrets_store.subprocess.run")
    def test_macos_keychain_passes_secret_via_stdin_not_argv(self, mock_run) -> None:
        mock_run.return_value = mock.Mock(returncode=0, stdout="", stderr="")
        _macos_keychain_store("gmail:me@gmail.com", "super-secret-value")
        args, kwargs = mock_run.call_args
        self.assertEqual(args[0], ["security", "-i"])
        self.assertNotIn("super-secret-value", " ".join(args[0]))
        self.assertIn("super-secret-value", kwargs["input"])

    @mock.patch("tmail.secrets_store.subprocess.run")
    def test_linux_secret_tool_passes_secret_via_stdin_not_argv(self, mock_run) -> None:
        mock_run.return_value = mock.Mock(returncode=0, stdout="", stderr="")
        _linux_secret_store("gmail:me@gmail.com", "linux-secret-value")
        args, kwargs = mock_run.call_args
        self.assertNotIn("linux-secret-value", " ".join(args[0]))
        self.assertEqual(kwargs["input"], "linux-secret-value")


class TestMigrationAndDoctorAudit(unittest.TestCase):
    def test_account_secure_migrates_legacy_plaintext_and_wipes_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_dir = Path(tmpdir)
            store = ConfigStore(cfg_dir)
            store.save_account(
                AccountConfig(
                    name="legacy1",
                    email="a@example.com",
                    smtp_host="smtp.example.com",
                    password_mode="store",
                    password="plaintext-in-config",
                ),
                set_default=True,
            )
            store.save_account(
                AccountConfig(
                    name="legacy2",
                    email="b@example.com",
                    smtp_host="smtp.example.com",
                    password_mode="env",
                    password_env="TMAIL_PASSWORD_LEGACY2",
                )
            )
            save_env_var("TMAIL_PASSWORD_LEGACY2", "plaintext-in-dotenv", config_dir=cfg_dir)

            with mock.patch.dict(os.environ, {"TMAIL_CONFIG_DIR": str(cfg_dir), "NO_COLOR": "1"}, clear=False):
                os.environ.pop("TMAIL_PASSWORD", None)
                os.environ.pop("TMAIL_PASSWORD_LEGACY1", None)
                os.environ.pop("TMAIL_PASSWORD_LEGACY2", None)

                # Migrate to encrypted vault using mocked passphrase prompt
                with mock.patch("tmail.cli._prompt_new_vault_passphrase", return_value="VaultMasterPass!99"):
                    buf = io.StringIO()
                    with redirect_stdout(buf):
                        code = main(["account", "secure", "--vault"])
                    self.assertEqual(code, 0)

                # Plaintext must be completely gone from config.json and .env
                self.assertNotIn("plaintext-in-config", store.config_file.read_text(encoding="utf-8"))
                self.assertFalse((cfg_dir / ".env").exists())

                # Both accounts now resolve cleanly from the encrypted vault
                a1 = store.get_account("legacy1")
                a2 = store.get_account("legacy2")
                self.assertEqual(a1.password_mode, "vault")
                self.assertEqual(a2.password_mode, "vault")
                self.assertEqual(
                    resolve_password(a1, allow_prompt=False, config_dir=cfg_dir, vault_passphrase="VaultMasterPass!99"),
                    "plaintext-in-config",
                )
                self.assertEqual(
                    resolve_password(a2, allow_prompt=False, config_dir=cfg_dir, vault_passphrase="VaultMasterPass!99"),
                    "plaintext-in-dotenv",
                )

                # doctor reports clean security audit
                doc_buf = io.StringIO()
                with redirect_stdout(doc_buf):
                    code = main(["doctor"])
                self.assertEqual(code, 0)
                self.assertIn("Security audit passed", doc_buf.getvalue())


if __name__ == "__main__":
    unittest.main()
