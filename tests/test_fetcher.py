"""Tests for IMAP email fetching, reading, and attachment saving."""

from __future__ import annotations

import tempfile
import unittest
from email.message import EmailMessage
from pathlib import Path
from unittest import mock

from tmail.config import AccountConfig
from tmail.fetcher import FetchError, fetch_emails, list_folders, read_email


def _sample_raw_email(
    *,
    sender: str = "Alice <alice@example.com>",
    to: str = "me@example.com",
    subject: str = "Quarterly Update",
    body: str = "Hello from IMAP!",
    html_only: bool = False,
    attachment: tuple[str, bytes] | None = None,
) -> bytes:
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = to
    msg["Subject"] = subject
    msg["Date"] = "Mon, 30 Nov 2026 10:15:00 +0000"
    if html_only:
        msg.set_content("<h1>Hello</h1><p>HTML only body</p>", subtype="html")
    else:
        msg.set_content(body)
    if attachment:
        filename, payload = attachment
        msg.add_attachment(payload, maintype="text", subtype="plain", filename=filename)
    return msg.as_bytes()


class TestFetcher(unittest.TestCase):
    def setUp(self) -> None:
        self.acct = AccountConfig(
            name="gmail",
            email="me@gmail.com",
            smtp_host="smtp.gmail.com",
            smtp_port=465,
            security="ssl",
            password_mode="store",
            password="apppassword12345",
        )

    @mock.patch("tmail.fetcher.imaplib.IMAP4_SSL")
    def test_fetch_latest_emails_newest_first(self, mock_imap_cls) -> None:
        client = mock_imap_cls.return_value
        client.select.return_value = ("OK", [b"50"])
        client.uid.side_effect = [
            ("OK", [b"101 102 103"]),
            (
                "OK",
                [
                    (
                        b"1 (UID 102 FLAGS (\\Seen) RFC822.SIZE 1200 BODY[HEADER.FIELDS (FROM TO CC SUBJECT DATE)] {80}",
                        b"From: Bob <bob@ex.com>\r\nSubject: Older\r\nDate: Mon, 30 Nov 2026 09:00:00 +0000\r\n\r\n",
                    ),
                    b")",
                    (
                        b"2 (UID 103 FLAGS () RFC822.SIZE 2400 BODY[HEADER.FIELDS (FROM TO CC SUBJECT DATE)] {80}",
                        b"From: Alice <alice@ex.com>\r\nSubject: Newest\r\nDate: Mon, 30 Nov 2026 10:00:00 +0000\r\n\r\n",
                    ),
                    b")",
                ],
            ),
        ]

        emails = fetch_emails(self.acct, count=2)
        self.assertEqual(len(emails), 2)
        self.assertEqual(emails[0].uid, "103")
        self.assertEqual(emails[0].subject, "Newest")
        self.assertFalse(emails[0].seen)
        self.assertEqual(emails[1].uid, "102")
        self.assertTrue(emails[1].seen)
        default_dict = emails[0].to_dict()
        for absent_key in ("body_text", "body_html", "preview", "attachments", "reply_to", "message_id", "references"):
            self.assertNotIn(absent_key, default_dict)
        client.logout.assert_called_once()

    @mock.patch("tmail.fetcher.imaplib.IMAP4_SSL")
    def test_fetch_with_body_single_batch_peek_and_attachments(self, mock_imap_cls) -> None:
        raw_plain = _sample_raw_email(
            sender="Bob <bob@ex.com>",
            subject="Plain With Attachment",
            body="First message plain body.",
            attachment=("report.txt", b"1234567890"),
        )
        raw_html_msg = EmailMessage()
        raw_html_msg["From"] = "Alice <alice@ex.com>"
        raw_html_msg["To"] = "me@example.com"
        raw_html_msg["Reply-To"] = "reply@ex.com"
        raw_html_msg["Message-ID"] = "<msg-202@ex.com>"
        raw_html_msg["References"] = "<msg-100@ex.com>"
        raw_html_msg["Subject"] = "HTML Message"
        raw_html_msg["Date"] = "Mon, 30 Nov 2026 11:00:00 +0000"
        raw_html_msg.set_content("<p>Hello <b>world</b>!</p>", subtype="html")
        raw_html = raw_html_msg.as_bytes()

        client = mock_imap_cls.return_value
        client.select.return_value = ("OK", [b"2"])
        client.uid.side_effect = [
            ("OK", [b"201 202"]),
            (
                "OK",
                [
                    (b"1 (UID 201 FLAGS (\\Seen) RFC822.SIZE 512 BODY[] {512}", raw_plain),
                    b")",
                    (b"2 (UID 202 FLAGS () RFC822.SIZE 420 BODY[] {420}", raw_html),
                    b")",
                ],
            ),
        ]

        emails = fetch_emails(self.acct, count=2, with_body=True)
        client.select.assert_called_once_with("INBOX", readonly=True)
        self.assertEqual(client.uid.call_count, 2)
        self.assertEqual(
            client.uid.call_args_list[1].args,
            ("fetch", "201,202", "(UID FLAGS RFC822.SIZE BODY.PEEK[])"),
        )

        self.assertEqual(len(emails), 2)
        # Newest first: 202 then 201
        newest = emails[0].to_dict()
        self.assertEqual(newest["uid"], "202")
        self.assertEqual(newest["reply_to"], "reply@ex.com")
        self.assertEqual(newest["message_id"], "<msg-202@ex.com>")
        self.assertEqual(newest["references"], "<msg-100@ex.com>")
        self.assertIn("Hello", newest["body_text"])
        self.assertIn("world", newest["body_text"])
        self.assertIn("<p>Hello", newest["body_html"])
        self.assertEqual(newest["attachments"], [])
        self.assertNotIn("preview", newest)

        older = emails[1].to_dict()
        self.assertEqual(older["uid"], "201")
        self.assertEqual(older["body_text"], "First message plain body.")
        self.assertEqual(older["body_html"], "")
        self.assertEqual(
            older["attachments"],
            [{"filename": "report.txt", "content_type": "text/plain", "size": 10}],
        )

    @mock.patch("tmail.fetcher.imaplib.IMAP4_SSL")
    def test_fetch_with_preview_truncates_and_validates(self, mock_imap_cls) -> None:
        raw = _sample_raw_email(
            subject="Long Body",
            body="Line one\n\n   line   two   with extra   text beyond limit",
            attachment=("data.csv", b"a,b\n1,2\n"),
        )
        client = mock_imap_cls.return_value
        client.select.return_value = ("OK", [b"1"])
        client.uid.side_effect = [
            ("OK", [b"301"]),
            (
                "OK",
                [
                    (b"1 (UID 301 FLAGS () RFC822.SIZE 300 BODY[] {300}", raw),
                    b")",
                ],
            ),
        ]

        emails = fetch_emails(self.acct, count=1, preview_chars=25)
        self.assertEqual(len(emails), 1)
        payload = emails[0].to_dict()
        self.assertEqual(payload["preview"], "Line one line two with e…")
        self.assertNotIn("body_text", payload)
        self.assertNotIn("body_html", payload)
        self.assertEqual(
            payload["attachments"],
            [{"filename": "data.csv", "content_type": "text/plain", "size": 8}],
        )

        with self.assertRaises(FetchError):
            fetch_emails(self.acct, count=1, preview_chars=0)
        with self.assertRaises(FetchError):
            fetch_emails(self.acct, count=1, preview_chars=-5)

    @mock.patch("tmail.fetcher.imaplib.IMAP4_SSL")
    def test_read_email_and_save_attachments(self, mock_imap_cls) -> None:
        raw = _sample_raw_email(
            subject="Invoice Attached",
            body="Please see attached.",
            attachment=("invoice.txt", b"Amount: $100"),
        )
        client = mock_imap_cls.return_value
        client.select.return_value = ("OK", [b"1"])
        client.uid.return_value = (
            "OK",
            [(b"1 (UID 500 FLAGS (\\Seen) BODY[] {200}", raw), b")"],
        )

        fetched = read_email(self.acct, "500")
        self.assertEqual(fetched.uid, "500")
        self.assertEqual(fetched.subject, "Invoice Attached")
        self.assertIn("Please see attached.", fetched.body_text)
        self.assertEqual(fetched.attachments, ["invoice.txt"])

        with tempfile.TemporaryDirectory() as tmpdir:
            saved = fetched.save_attachments(Path(tmpdir))
            self.assertEqual(len(saved), 1)
            self.assertEqual(saved[0].read_bytes(), b"Amount: $100")

    @mock.patch("tmail.fetcher.imaplib.IMAP4_SSL")
    def test_read_html_only_email_falls_back_to_plain(self, mock_imap_cls) -> None:
        raw = _sample_raw_email(html_only=True)
        client = mock_imap_cls.return_value
        client.select.return_value = ("OK", [b"1"])
        client.uid.return_value = ("OK", [(b"1 (UID 501 FLAGS () BODY[] {200}", raw), b")"])

        fetched = read_email(self.acct, "501")
        self.assertIn("Hello", fetched.body_text)
        self.assertIn("HTML only body", fetched.body_text)

    @mock.patch("tmail.fetcher.imaplib.IMAP4_SSL")
    def test_list_folders(self, mock_imap_cls) -> None:
        client = mock_imap_cls.return_value
        client.list.return_value = (
            "OK",
            [
                b'(\\HasNoChildren) "/" "INBOX"',
                b'(\\HasNoChildren \\Sent) "/" "[Gmail]/Sent Mail"',
            ],
        )
        folders = list_folders(self.acct)
        self.assertEqual(folders, ["INBOX", "[Gmail]/Sent Mail"])

    def test_invalid_uid_raises(self) -> None:
        with self.assertRaises(FetchError):
            read_email(self.acct, "abc")


if __name__ == "__main__":
    unittest.main()
