"""Tests for tmail.config."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tmail.config import (
    AccountConfig,
    ConfigError,
    ConfigStore,
    load_env_file,
    normalize_secret,
    resolve_password,
    save_env_var,
    validate_account_name,
)


class TestConfigStore(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = ConfigStore(Path(self.tmp.name))

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_save_and_get_default_account(self) -> None:
        acct = AccountConfig(
            name="work",
            email="me@work.example",
            smtp_host="smtp.work.example",
            smtp_port=465,
            security="ssl",
            display_name="Dustin",
        )
        self.store.save_account(acct)

        loaded = self.store.get_account()
        self.assertEqual(loaded.name, "work")
        self.assertEqual(loaded.email, "me@work.example")
        self.assertEqual(loaded.formatted_from(), "Dustin <me@work.example>")
        self.assertEqual(self.store.get_default_account_name(), "work")

    def test_multiple_accounts_switch_and_remove(self) -> None:
        a1 = AccountConfig(name="personal", email="a@ex.com", smtp_host="smtp.a.com")
        a2 = AccountConfig(name="work", email="b@ex.com", smtp_host="smtp.b.com")
        self.store.save_account(a1)
        self.store.save_account(a2)

        self.assertEqual(self.store.get_default_account_name(), "personal")
        self.store.set_default_account("work")
        self.assertEqual(self.store.get_default_account_name(), "work")

        self.assertTrue(self.store.remove_account("work"))
        self.assertEqual(self.store.get_default_account_name(), "personal")
        self.assertFalse(self.store.remove_account("nonexistent"))

    def test_missing_account_raises(self) -> None:
        with self.assertRaises(ConfigError):
            self.store.get_account()

    def test_signatures_default_and_per_account(self) -> None:
        acct = AccountConfig(name="work", email="b@ex.com", smtp_host="smtp.b.com")
        self.store.save_account(acct)

        self.store.set_signature("Global Sig")
        self.assertEqual(self.store.get_signature("work"), "Global Sig")

        self.store.set_signature("Work Sig", account_name="work")
        self.assertEqual(self.store.get_signature("work"), "Work Sig")
        self.assertEqual(self.store.get_signature(), "Global Sig")


class TestPasswordResolution(unittest.TestCase):
    def test_env_var_takes_precedence(self) -> None:
        acct = AccountConfig(
            name="work",
            email="u@ex.com",
            smtp_host="smtp.ex.com",
            password_mode="store",
            password="stored-password",
        )
        with mock.patch.dict(os.environ, {"TMAIL_PASSWORD_WORK": "env-secret"}, clear=False):
            self.assertEqual(resolve_password(acct, allow_prompt=False), "env-secret")

    def test_password_cmd(self) -> None:
        acct = AccountConfig(
            name="cmdacct",
            email="u@ex.com",
            smtp_host="smtp.ex.com",
            password_mode="cmd",
            password_cmd=f'"{sys.executable}" -c "print(\'cmd-secret\')"',
        )
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("TMAIL_PASSWORD", None)
            os.environ.pop("TMAIL_PASSWORD_CMDACCT", None)
            self.assertEqual(resolve_password(acct, allow_prompt=False), "cmd-secret")

    def test_stored_password(self) -> None:
        acct = AccountConfig(
            name="stored",
            email="u@ex.com",
            smtp_host="smtp.ex.com",
            password_mode="store",
            password="file-secret",
        )
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("TMAIL_PASSWORD", None)
            os.environ.pop("TMAIL_PASSWORD_STORED", None)
            self.assertEqual(resolve_password(acct, allow_prompt=False), "file-secret")

    def test_missing_password_non_interactive_raises(self) -> None:
        acct = AccountConfig(name="empty", email="u@ex.com", smtp_host="smtp.ex.com", password_mode="env")
        with tempfile.TemporaryDirectory() as tmpdir:
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("TMAIL_PASSWORD", None)
                os.environ.pop("TMAIL_PASSWORD_EMPTY", None)
                with self.assertRaises(ConfigError):
                    resolve_password(acct, allow_prompt=False, config_dir=Path(tmpdir))

    def test_dotenv_persistence_and_gmail_space_normalization(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_dir = Path(tmpdir)
            save_env_var("TMAIL_PASSWORD_GMAIL", "abcd efgh ijkl mnop", config_dir=cfg_dir)
            loaded = load_env_file(cfg_dir)
            self.assertEqual(loaded["TMAIL_PASSWORD_GMAIL"], "abcd efgh ijkl mnop")

            acct = AccountConfig(
                name="gmail",
                email="u@gmail.com",
                smtp_host="smtp.gmail.com",
                password_mode="env",
            )
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("TMAIL_PASSWORD", None)
                os.environ.pop("TMAIL_PASSWORD_GMAIL", None)
                self.assertEqual(
                    resolve_password(acct, allow_prompt=False, config_dir=cfg_dir),
                    "abcdefghijklmnop",
                )

    def test_validate_account_name_rejects_spaces(self) -> None:
        self.assertEqual(validate_account_name("work-1"), "work-1")
        with self.assertRaises(ConfigError):
            validate_account_name("abcd efgh ijkl mnop")

    def test_effective_imap_inference(self) -> None:
        acct = AccountConfig(name="g", email="u@gmail.com", smtp_host="smtp.gmail.com")
        self.assertEqual(acct.effective_imap(), ("imap.gmail.com", 993, "ssl"))
        self.assertEqual(normalize_secret("abcd efgh ijkl mnop", "smtp.gmail.com"), "abcdefghijklmnop")
        self.assertEqual(normalize_secret("pass with space", "smtp.example.com"), "pass with space")


if __name__ == "__main__":
    unittest.main()
