"""Security regression tests for path traversal, injection, OAuth, vault, and terminal sanitization."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from tmail.config import AccountConfig
from tmail.drafts import DraftStore
from tmail.fetcher import (
    EmailSummary,
    FetchError,
    FetchedEmail,
    _build_search_criteria,
    _quote_mailbox,
    send_local_notification,
    watch_inbox,
)
from tmail.mailer import build_message
from tmail.oauth import OAuthError, _run_local_callback_server, _validate_oauth_url
from tmail.secrets_store import (
    SecretStoreError,
    _derive_keys_v1,
    _hmac_ctr_keystream,
    _macos_keychain_store,
    decrypt_vault_value,
    encrypt_vault_value,
)
from tmail.ui import sanitize_terminal_text


class TestDraftPathTraversal(unittest.TestCase):
    def test_draft_id_traversal_rejected_without_touching_sibling_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_dir = Path(tmpdir)
            config_file = cfg_dir / "config.json"
            config_file.write_text('{"keep": true}\n', encoding="utf-8")
            vault_file = cfg_dir / "secrets.vault.json"
            vault_file.write_text('{"v": 2}\n', encoding="utf-8")

            store = DraftStore(cfg_dir)
            for bad_id in ("../config", "..\\secrets.vault", "/tmp/evil", "bad/id", "a b", ""):
                with self.assertRaises(ValueError):
                    store.get(bad_id)
                with self.assertRaises(ValueError):
                    store.remove(bad_id)
                with self.assertRaises(ValueError):
                    store.save(to=["a@ex.com"], subject="x", body="y", draft_id=bad_id)

            self.assertTrue(config_file.is_file())
            self.assertTrue(vault_file.is_file())


class TestImapAndAttachmentSecurity(unittest.TestCase):
    def test_quote_mailbox_and_search_criteria_escape_and_reject_crlf(self) -> None:
        self.assertEqual(_quote_mailbox("INBOX"), "INBOX")
        self.assertEqual(_quote_mailbox("[Gmail]/All Mail"), '"[Gmail]/All Mail"')
        self.assertEqual(_quote_mailbox('"My "Folder"'), '"My \\"Folder"')

        for bad in ("INBOX\r\nLOGOUT", "Work\n", "Bad\x00Folder", "   "):
            with self.assertRaises(FetchError):
                _quote_mailbox(bad)

        criteria = _build_search_criteria(
            from_filter='alice\\"evil',
            search_query='hello "world"\\',
        )
        self.assertEqual(criteria, ["FROM", '"alice\\\\\\"evil"', "TEXT", '"hello \\"world\\"\\\\"'])

        with self.assertRaises(FetchError):
            _build_search_criteria(from_filter="a@ex.com\r\nSEARCH ALL")
        with self.assertRaises(FetchError):
            _build_search_criteria(search_query="x\ny")

    def test_save_attachments_sanitizes_traversal_dotfiles_and_windows_reserved(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir) / "downloads"
            msg = FetchedEmail(
                uid="1",
                sender="a@ex.com",
                to="b@ex.com",
                cc="",
                subject="test",
                date="2026-12-01",
                attachments=[],
                _attachment_payloads=[
                    ("../../evil.txt", b"1"),
                    ("..\\..\\win_evil.txt", b"2"),
                    (".bashrc", b"3"),
                    ("..", b"4"),
                    ("CON", b"5"),
                    ("NUL.txt", b"6"),
                    ("CON.tar.gz", b"7"),
                ],
            )
            saved = msg.save_attachments(out_dir)
            names = [p.name for p in saved]
            self.assertEqual(
                names,
                ["evil.txt", "win_evil.txt", "_bashrc", "attachment-4.bin", "_CON", "_NUL.txt", "_CON.tar.gz"],
            )
            dest_resolved = out_dir.resolve()
            for p in saved:
                self.assertEqual(p.resolve().parent, dest_resolved)


class TestNotificationsAndWatchHook(unittest.TestCase):
    @mock.patch("tmail.fetcher.subprocess.run")
    @mock.patch("tmail.fetcher.shutil.which", side_effect=lambda cmd: "/usr/bin/osascript" if cmd == "osascript" else None)
    def test_macos_notification_uses_argv_not_interpolation(self, _mock_which, mock_run) -> None:
        with mock.patch("tmail.fetcher.sys.platform", "darwin"):
            ok = send_local_notification('Title "quote"', 'Body "quote" & \x1b[31mred\x1b[0m')
        self.assertTrue(ok)
        argv = mock_run.call_args.args[0]
        self.assertEqual(argv[0], "osascript")
        self.assertEqual(argv[3], "--")
        self.assertEqual(argv[4], 'Body "quote" & red')
        self.assertEqual(argv[5], 'Title "quote"')

    @mock.patch("tmail.fetcher.subprocess.run")
    @mock.patch("tmail.fetcher.shutil.which", side_effect=lambda cmd: "/usr/bin/notify-send" if cmd == "notify-send" else None)
    def test_linux_notification_uses_end_of_options_separator(self, _mock_which, mock_run) -> None:
        with mock.patch("tmail.fetcher.sys.platform", "linux"):
            ok = send_local_notification("--urgency=critical", "-t")
        self.assertTrue(ok)
        argv = mock_run.call_args.args[0]
        self.assertEqual(argv, ["notify-send", "--", "--urgency=critical", "-t"])

    @mock.patch("tmail.fetcher.subprocess.run")
    @mock.patch("tmail.fetcher.time.sleep", side_effect=[None, KeyboardInterrupt()])
    @mock.patch("tmail.fetcher.fetch_emails")
    def test_watch_exec_strips_tmail_secrets_from_env(self, mock_fetch, _mock_sleep, mock_run) -> None:
        acct = AccountConfig(name="work", email="me@ex.com", smtp_host="smtp.ex.com")
        mock_fetch.side_effect = [
            [],
            [EmailSummary(uid="10", sender="a@ex.com", subject="Hi", date="2026-12-01")],
        ]
        with mock.patch.dict(
            os.environ,
            {
                "TMAIL_PASSWORD": "p1",
                "TMAIL_PASSWORD_WORK": "p2",
                "TMAIL_VAULT_PASS": "p3",
                "TMAIL_OAUTH_CLIENT_SECRET": "p4",
                "PATH": os.environ.get("PATH", ""),
            },
            clear=False,
        ):
            with self.assertRaises(KeyboardInterrupt):
                watch_inbox(acct, interval=5, exec_cmd="echo ok")

        child_env = mock_run.call_args.kwargs["env"]
        self.assertNotIn("TMAIL_PASSWORD", child_env)
        self.assertNotIn("TMAIL_PASSWORD_WORK", child_env)
        self.assertNotIn("TMAIL_VAULT_PASS", child_env)
        self.assertNotIn("TMAIL_OAUTH_CLIENT_SECRET", child_env)
        self.assertEqual(child_env["TMAIL_NEW_UID"], "10")


class TestTerminalSanitization(unittest.TestCase):
    def test_strips_csi_osc_and_control_chars(self) -> None:
        malicious = "Hello \x1b[31mRed\x1b[0m \x1b]52;c;YWJj\x07\x1b]0;EvilTitle\x1b\\World\x00\x08!\r\nLine2\tTab"
        single = sanitize_terminal_text(malicious, allow_newlines=False)
        self.assertNotIn("\x1b", single)
        self.assertNotIn("\x00", single)
        self.assertNotIn("\n", single)
        self.assertEqual(single, "Hello Red World!  Line2 Tab")

        multi = sanitize_terminal_text(malicious, allow_newlines=True)
        self.assertNotIn("\x1b", multi)
        self.assertNotIn("\x00", multi)
        self.assertEqual(multi, "Hello Red World!\nLine2\tTab")


class TestOAuthAndHtmlHardening(unittest.TestCase):
    def test_oauth_url_validation(self) -> None:
        self.assertEqual(
            _validate_oauth_url("https://oauth2.googleapis.com/token", "token URL"),
            "https://oauth2.googleapis.com/token",
        )
        self.assertEqual(
            _validate_oauth_url("http://127.0.0.1:8080/token", "token URL"),
            "http://127.0.0.1:8080/token",
        )
        for bad in ("http://evil.example.com/token", "file:///etc/passwd", "ftp://example.com/auth"):
            with self.assertRaises(OAuthError):
                _validate_oauth_url(bad, "OAuth URL")

    def test_callback_server_ignores_favicon_and_accepts_callback(self) -> None:
        redirect_uri, pack = _run_local_callback_server("state-xyz", timeout=5)
        server, done, result, _ = pack
        base_url = redirect_uri.rsplit("/callback", 1)[0]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            try:
                urllib.request.urlopen(f"{base_url}/favicon.ico", timeout=2)
            except urllib.error.HTTPError as exc:
                self.assertEqual(exc.code, 404)
            self.assertFalse(done.is_set())

            with urllib.request.urlopen(f"{redirect_uri}?state=state-xyz&code=authcode-1", timeout=2) as resp:
                self.assertEqual(resp.status, 200)
            self.assertTrue(done.wait(2))
            self.assertIsNone(result["error"])
            self.assertEqual(result["code"], "authcode-1")
        finally:
            server.shutdown()
            server.server_close()

    def test_inline_image_filename_html_escaped(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            img = Path(tmpdir) / "pic'onload='alert(1)&x.png"
            img.write_bytes(b"\x89PNG\r\n\x1a\n")
            msg, _ = build_message(
                from_addr="me@ex.com",
                to=["a@ex.com"],
                subject="Img",
                body="Look",
                inline_images=[str(img)],
            )
            html_part = msg.get_body(preferencelist=("html",)).get_content()
            self.assertIn("&#x27;", html_part)
            self.assertIn("&amp;", html_part)
            self.assertNotIn("onload='alert(1)", html_part)


class TestVaultAndKeychainHardening(unittest.TestCase):
    def test_v2_roundtrip_and_v1_backward_compatibility(self) -> None:
        v2_entry = encrypt_vault_value("my-secret", "passphrase-1", aad="acct:a@ex.com", iterations=1000)
        self.assertEqual(v2_entry["v"], 2)
        self.assertEqual(decrypt_vault_value(v2_entry, "passphrase-1", aad="acct:a@ex.com"), "my-secret")

        # Synthesize a v1 vault entry and ensure decryption still works cleanly
        salt = b"0123456789abcdef"
        nonce = b"fedcba9876543210"
        iterations = 1000
        enc_key, mac_key = _derive_keys_v1("passphrase-1", salt, iterations)
        pt = b"legacy-v1-secret"
        ks = _hmac_ctr_keystream(enc_key, nonce, len(pt))
        ct = bytes(a ^ b for a, b in zip(pt, ks))
        aad_bytes = b"tmail-vault-v1|acct:a@ex.com"
        tag = hmac.new(mac_key, aad_bytes + iterations.to_bytes(4, "big") + salt + nonce + ct, hashlib.sha256).digest()
        v1_entry = {
            "v": 1,
            "kdf": "pbkdf2-hmac-sha256",
            "iter": iterations,
            "salt": base64.b64encode(salt).decode("ascii"),
            "nonce": base64.b64encode(nonce).decode("ascii"),
            "ct": base64.b64encode(ct).decode("ascii"),
            "tag": base64.b64encode(tag).decode("ascii"),
        }
        self.assertEqual(decrypt_vault_value(v1_entry, "passphrase-1", aad="acct:a@ex.com"), "legacy-v1-secret")

    def test_vault_rejects_out_of_bounds_iterations(self) -> None:
        with self.assertRaises(SecretStoreError):
            encrypt_vault_value("sec", "pass", aad="a", iterations=0)
        with self.assertRaises(SecretStoreError):
            encrypt_vault_value("sec", "pass", aad="a", iterations=20_000_000)

        bad_entry = encrypt_vault_value("sec", "pass", aad="a", iterations=1000)
        bad_entry["iter"] = 99_999_999
        with self.assertRaises(SecretStoreError):
            decrypt_vault_value(bad_entry, "pass", aad="a")

    def test_macos_keychain_rejects_newlines_in_account_key(self) -> None:
        with self.assertRaises(SecretStoreError):
            _macos_keychain_store('bad\nkey', "secret")
        with self.assertRaises(SecretStoreError):
            _macos_keychain_store("good:key", "bad\rsecret")


if __name__ == "__main__":
    unittest.main()
