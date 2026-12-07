"""End-to-end CLI tests for t-mail."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from tmail.cli import main
from tmail.config import AccountConfig, ConfigStore


class TestCLI(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg_dir = Path(self.tmp.name)
        self.env_patch = mock.patch.dict(
            os.environ,
            {
                "TMAIL_CONFIG_DIR": str(self.cfg_dir),
                "NO_COLOR": "1",
            },
            clear=False,
        )
        self.env_patch.start()

        store = ConfigStore(self.cfg_dir)
        store.save_account(
            AccountConfig(
                name="testacct",
                email="sender@example.com",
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

    def test_contact_template_and_dry_run_send(self) -> None:
        att = self.cfg_dir / "notes.txt"
        att.write_text("attachment body", encoding="utf-8")

        code, _ = self._run(["contact", "add", "alice", "alice@example.com", "--name", "Alice"])
        self.assertEqual(code, 0)

        code, _ = self._run(
            [
                "template",
                "add",
                "weekly",
                "-s",
                "Weekly {{week}}",
                "-m",
                "Hi {{name}}, report attached.",
                "--markdown",
            ]
        )
        self.assertEqual(code, 0)

        code, out = self._run(
            [
                "send",
                "-t",
                "alice",
                "--template",
                "weekly",
                "--var",
                "week=48",
                "--var",
                "name=Alice",
                "-a",
                str(att),
                "--dry-run",
            ]
        )
        self.assertEqual(code, 0)
        self.assertIn("Alice <alice@example.com>", out)
        self.assertIn("Weekly 48", out)
        self.assertIn("notes.txt", out)
        self.assertIn("Dry run enabled", out)

    @mock.patch("tmail.cli.send_email")
    def test_draft_save_send_and_history(self, mock_send) -> None:
        code, out = self._run(
            ["send", "-t", "bob@example.com", "-s", "Later", "-m", "Draft text", "--draft"]
        )
        self.assertEqual(code, 0)
        self.assertIn("Saved draft", out)

        code, list_out = self._run(["draft", "list"])
        self.assertEqual(code, 0)
        self.assertIn("Later", list_out)

        # Extract draft ID from drafts directory
        draft_files = list((self.cfg_dir / "drafts").glob("*.json"))
        self.assertEqual(len(draft_files), 1)
        draft_id = draft_files[0].stem

        code, _ = self._run(["draft", "send", draft_id])
        self.assertEqual(code, 0)
        mock_send.assert_called_once()

        # Draft removed after send
        self.assertEqual(list((self.cfg_dir / "drafts").glob("*.json")), [])

        # Logged to history
        code, hist_json = self._run(["history", "--json"])
        self.assertEqual(code, 0)
        entries = json.loads(hist_json)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["subject"], "Later")
        self.assertEqual(entries[0]["status"], "sent")

    def test_doctor_and_account_list(self) -> None:
        code, out = self._run(["doctor"])
        self.assertEqual(code, 0)
        self.assertIn("t-mail v", out)
        self.assertIn("1 configured", out)

        code, out = self._run(["account", "list"])
        self.assertEqual(code, 0)
        self.assertIn("*testacct", out)

    @mock.patch("tmail.cli.send_email")
    def test_send_output_uses_email_and_never_leaks_secret(self, mock_send) -> None:
        code, out = self._run(["send", "-t", "bob@example.com", "-s", "Hi", "-m", "Body"])
        self.assertEqual(code, 0)
        self.assertIn("from sender@example.com.", out)
        self.assertNotIn("secret", out)
        self.assertNotIn("testacct", out)
        mock_send.assert_called_once()

    @mock.patch("tmail.cli.fetch_emails")
    def test_fetch_cli_positional_count_and_json(self, mock_fetch) -> None:
        from tmail.fetcher import EmailSummary

        mock_fetch.return_value = [
            EmailSummary(
                uid="901",
                sender="Alice <alice@example.com>",
                subject="Hello from inbox",
                date="2026-11-30 12:00",
                seen=False,
                size=1024,
            )
        ]
        code, out = self._run(["fetch", "20"])
        self.assertEqual(code, 0)
        mock_fetch.assert_called_once()
        _, kwargs = mock_fetch.call_args
        self.assertEqual(kwargs["count"], 20)
        self.assertIn("901", out)
        self.assertIn("Hello from inbox", out)

        code, json_out = self._run(["fetch", "5", "--json"])
        self.assertEqual(code, 0)
        parsed = json.loads(json_out)
        self.assertEqual(parsed[0]["uid"], "901")

    @mock.patch("tmail.cli.fetch_emails")
    def test_fetch_cli_with_body_and_preview_json_and_text(self, mock_fetch) -> None:
        from tmail.fetcher import EmailSummary

        mock_fetch.return_value = [
            EmailSummary(
                uid="902",
                sender="Alice <alice@example.com>",
                to="sender@example.com",
                subject="Release Notes",
                date="2026-12-03 08:30",
                seen=False,
                size=2048,
                body_text="Full body content for issue #1.",
                body_html="<p>Full body content for issue #1.</p>",
                preview="Full body content...",
                attachments=[{"filename": "notes.txt", "content_type": "text/plain", "size": 512}],
            )
        ]

        code, json_out = self._run(["fetch", "10", "--with-body", "--json"])
        self.assertEqual(code, 0)
        _, kwargs = mock_fetch.call_args
        self.assertTrue(kwargs["with_body"])
        self.assertIsNone(kwargs["preview_chars"])
        parsed = json.loads(json_out)
        self.assertEqual(parsed[0]["body_text"], "Full body content for issue #1.")
        self.assertEqual(parsed[0]["attachments"][0]["filename"], "notes.txt")

        code, preview_json = self._run(["fetch", "10", "--preview", "80", "--json"])
        self.assertEqual(code, 0)
        _, kwargs = mock_fetch.call_args
        self.assertFalse(kwargs["with_body"])
        self.assertEqual(kwargs["preview_chars"], 80)
        self.assertEqual(json.loads(preview_json)[0]["preview"], "Full body content...")

        code, body_out = self._run(["fetch", "5", "--with-body"])
        self.assertEqual(code, 0)
        self.assertIn("UID 902", body_out)
        self.assertIn("Full body content for issue #1.", body_out)
        self.assertIn("notes.txt (512 B)", body_out)

        code, prev_out = self._run(["fetch", "5", "--preview"])
        self.assertEqual(code, 0)
        _, kwargs = mock_fetch.call_args
        self.assertEqual(kwargs["preview_chars"], 140)
        self.assertIn("PREVIEW", prev_out)
        self.assertIn("Full body content...", prev_out)

    @mock.patch("tmail.cli.read_email")
    def test_read_cli(self, mock_read) -> None:
        from tmail.fetcher import FetchedEmail

        mock_read.return_value = FetchedEmail(
            uid="901",
            sender="Alice <alice@example.com>",
            to="sender@example.com",
            cc="",
            subject="Hello from inbox",
            date="2026-11-30 12:00",
            body_text="Full message body here.",
            attachments=["spec.pdf"],
        )
        code, out = self._run(["read", "901"])
        self.assertEqual(code, 0)
        self.assertIn("Full message body here.", out)
        self.assertIn("spec.pdf", out)

    def test_help_topics_and_help_all(self) -> None:
        code, out = self._run(["help"])
        self.assertEqual(code, 0)
        self.assertIn("CORE WORKFLOW", out)
        self.assertIn("tmail fetch 20", out)

        code, out = self._run(["help", "examples"])
        self.assertEqual(code, 0)
        self.assertIn("t-mail Cookbook", out)

        code, out = self._run(["help", "auth"])
        self.assertEqual(code, 0)
        self.assertIn("PASSWORD RESOLUTION ORDER", out)

        code, out = self._run(["help", "termux"])
        self.assertEqual(code, 0)
        self.assertIn("termux-setup-storage", out)

        code, out = self._run(["help", "send"])
        self.assertEqual(code, 0)
        self.assertIn("Examples:", out)
        self.assertIn("--dry-run", out)

        code, out = self._run(["--help-all"])
        self.assertEqual(code, 0)
        self.assertIn("CORE WORKFLOW", out)
        self.assertIn("t-mail Cookbook", out)
        self.assertIn("termux-setup-storage", out)


if __name__ == "__main__":
    unittest.main()
