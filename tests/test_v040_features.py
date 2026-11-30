"""Tests for v0.4.0 features: reply/forward, index cache, triage, globs/zip/inline, OAuth2, completions."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from tmail.cli import main
from tmail.completion import generate_completion
from tmail.config import AccountConfig, ConfigStore
from tmail.fetcher import (
    EmailSummary,
    FetchedEmail,
    archive_emails,
    delete_emails,
    mark_emails,
    move_emails,
    resolve_message_ref,
    save_fetch_cache,
)
from tmail.mailer import build_message
from tmail.oauth import build_xoauth2_b64, build_xoauth2_string, generate_pkce_pair, get_valid_access_token, save_oauth_bundle


class TestFetchCacheAndTriage(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg_dir = Path(self.tmp.name)
        self.acct = AccountConfig(
            name="work",
            email="me@example.com",
            smtp_host="smtp.gmail.com",
            smtp_port=465,
            security="ssl",
            password_mode="store",
            password="secret",
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_short_index_resolution(self) -> None:
        emails = [
            EmailSummary(uid="14892", sender="a@ex.com", subject="First", date="2026-11-30 10:00"),
            EmailSummary(uid="14891", sender="b@ex.com", subject="Second", date="2026-11-30 09:00"),
        ]
        save_fetch_cache("work", "[Gmail]/All Mail", emails, self.cfg_dir)

        uid, folder = resolve_message_ref("1", account_name="work", config_dir=self.cfg_dir)
        self.assertEqual((uid, folder), ("14892", "[Gmail]/All Mail"))

        uid2, _ = resolve_message_ref("#2", account_name="work", config_dir=self.cfg_dir)
        self.assertEqual(uid2, "14891")

        uid_lit, _ = resolve_message_ref("14892", account_name="work", config_dir=self.cfg_dir)
        self.assertEqual(uid_lit, "14892")

    @mock.patch("tmail.fetcher.imaplib.IMAP4_SSL")
    def test_mark_move_archive_and_delete(self, mock_imap_cls) -> None:
        client = mock_imap_cls.return_value
        client.select.return_value = ("OK", [b"10"])
        client.list.return_value = (
            "OK",
            [
                b'(\\HasNoChildren) "/" "INBOX"',
                b'(\\HasNoChildren \\Archive) "/" "Archive"',
                b'(\\HasNoChildren \\Trash) "/" "Trash"',
            ],
        )
        client.uid.return_value = ("OK", [b""])

        self.assertEqual(mark_emails(self.acct, ["101", "102"], read=True, star=True), 2)
        self.assertEqual(move_emails(self.acct, ["101"], "Work"), 1)

        archived, dest = archive_emails(self.acct, ["101"])
        self.assertEqual((archived, dest), (1, "Archive"))

        deleted, trash = delete_emails(self.acct, ["101"])
        self.assertEqual((deleted, trash), (1, "Trash"))


class TestSmartAttachmentsAndThreading(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_glob_directory_zip_and_inline_image(self) -> None:
        sub = self.root / "reports"
        sub.mkdir()
        (sub / "a.txt").write_text("alpha", encoding="utf-8")
        (sub / "b.txt").write_text("beta", encoding="utf-8")
        logo = self.root / "logo.png"
        logo.write_bytes(b"\x89PNG\r\n\x1a\nfake")

        # Glob + zip bundle + inline image + threading headers
        msg, infos = build_message(
            from_addr="me@ex.com",
            to=["alice@ex.com"],
            subject="Re: Report",
            body="<p>Hi <img src='cid:logo.png'></p>",
            content_type="html",
            in_reply_to="<orig-id@ex.com>",
            references="<root-id@ex.com> <orig-id@ex.com>",
            attachments=[str(sub / "*.txt")],
            zip_attachments="bundle.zip",
            inline_images=[str(logo)],
        )
        self.assertEqual(msg["In-Reply-To"], "<orig-id@ex.com>")
        self.assertEqual(msg["References"], "<root-id@ex.com> <orig-id@ex.com>")
        self.assertEqual(len(infos), 1)
        self.assertEqual(infos[0].filename, "bundle.zip")
        with zipfile.ZipFile(io.BytesIO(infos[0].data)) as zf:
            self.assertEqual(sorted(zf.namelist()), ["a.txt", "b.txt"])

        # Directory auto-zipped without explicit --zip
        msg2, infos2 = build_message(
            from_addr="me@ex.com",
            to=["alice@ex.com"],
            subject="Folder",
            body="See zip.",
            attachments=[str(sub)],
        )
        self.assertEqual(infos2[0].filename, "reports.zip")
        self.assertIsNotNone(msg2)


class TestReplyForwardCompletionsAndOAuth(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg_dir = Path(self.tmp.name)
        self.env_patch = mock.patch.dict(
            os.environ,
            {"TMAIL_CONFIG_DIR": str(self.cfg_dir), "NO_COLOR": "1"},
            clear=False,
        )
        self.env_patch.start()
        store = ConfigStore(self.cfg_dir)
        store.save_account(
            AccountConfig(
                name="work",
                email="me@example.com",
                smtp_host="smtp.example.com",
                smtp_port=465,
                security="ssl",
                password_mode="store",
                password="secret",
            ),
            set_default=True,
        )

    def tearDown(self) -> None:
        self.env_patch.stop()
        self.tmp.cleanup()

    def _run(self, argv) -> tuple[int, str]:
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(argv)
        return code, buf.getvalue()

    @mock.patch("tmail.cli.send_email")
    @mock.patch("tmail.cli.read_email")
    def test_reply_and_forward_preserve_threading_and_attachments(self, mock_read, mock_send) -> None:
        mock_read.return_value = FetchedEmail(
            uid="777",
            sender="Alice <alice@example.com>",
            to="me@example.com, carol@example.com",
            cc="dave@example.com",
            subject="Project Plan",
            date="2026-11-30 10:00",
            message_id="<msg-777@example.com>",
            references="<msg-100@example.com>",
            body_text="Original message body.",
            attachments=["plan.txt"],
            _attachment_payloads=[("plan.txt", b"plan-bytes")],
        )

        # Reply-all dry-run checks headers & CC exclusion of self
        code, out = self._run(["reply", "777", "--all", "-m", "Sounds great!"])
        self.assertEqual(code, 0)
        self.assertIn("from me@example.com", out)
        sent_msg = mock_send.call_args.kwargs["message"]
        self.assertEqual(sent_msg["Subject"], "Re: Project Plan")
        self.assertEqual(sent_msg["In-Reply-To"], "<msg-777@example.com>")
        self.assertIn("<msg-100@example.com> <msg-777@example.com>", sent_msg["References"])
        self.assertIn("carol@example.com", sent_msg["Cc"])
        self.assertNotIn("me@example.com", sent_msg["Cc"])

        # Forward preserves original attachment by default
        mock_send.reset_mock()
        code, _ = self._run(["forward", "777", "-t", "bob@example.com", "-m", "FYI"])
        self.assertEqual(code, 0)
        fwd_msg = mock_send.call_args.kwargs["message"]
        self.assertEqual(fwd_msg["Subject"], "Fwd: Project Plan")
        fwd_atts = [a.get_filename() for a in fwd_msg.iter_attachments()]
        self.assertEqual(fwd_atts, ["plan.txt"])

    def test_completions_and_oauth_helpers(self) -> None:
        for shell in ("bash", "zsh", "fish", "powershell"):
            script = generate_completion(shell)
            self.assertIn("tmail", script)

        code, out = self._run(["completion", "zsh"])
        self.assertEqual(code, 0)
        self.assertIn("#compdef tmail", out)

        code, out = self._run(["_complete", "accounts"])
        self.assertEqual(code, 0)
        self.assertIn("work", out)

        verifier, challenge = generate_pkce_pair()
        self.assertGreater(len(verifier), 30)
        self.assertGreater(len(challenge), 30)
        self.assertIn("user=a@b.com", build_xoauth2_string("a@b.com", "tok123"))
        self.assertTrue(len(build_xoauth2_b64("a@b.com", "tok123")) > 10)

        # Save + auto-refresh OAuth2 token in encrypted vault
        bundle = {
            "provider": "gmail",
            "token_url": "https://oauth2.googleapis.com/token",
            "client_id": "cid",
            "access_token": "expired-token",
            "refresh_token": "ref-tok",
            "expires_at": 1,
        }
        save_oauth_bundle("work:me@example.com", bundle, self.cfg_dir, vault_passphrase="VaultPass123!")
        with mock.patch(
            "tmail.oauth.refresh_oauth_token",
            return_value={**bundle, "access_token": "fresh-token", "expires_at": 9999999999},
        ):
            tok = get_valid_access_token(
                "work:me@example.com",
                self.cfg_dir,
                vault_passphrase="VaultPass123!",
                allow_prompt=False,
            )
            self.assertEqual(tok, "fresh-token")


if __name__ == "__main__":
    unittest.main()
