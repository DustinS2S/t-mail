"""Tests for automated release version bumping and Homebrew formula updates."""

from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

_SCRIPT_PATH = Path(__file__).resolve().parent.parent / ".github" / "scripts" / "bump_version.py"
_SPEC = importlib.util.spec_from_file_location("bump_version", _SCRIPT_PATH)
assert _SPEC is not None and _SPEC.loader is not None
bump_version = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = bump_version
_SPEC.loader.exec_module(bump_version)


class TestReleaseAutomation(unittest.TestCase):
    def test_auto_bump_levels_from_commits(self) -> None:
        self.assertEqual(
            bump_version.determine_next_version("0.4.0", ["v0.4.0"], ["Fix edge case"]),
            "0.4.1",
        )
        self.assertEqual(
            bump_version.determine_next_version("0.4.0", ["v0.4.0"], ["feat: add --with-body"]),
            "0.5.0",
        )
        self.assertEqual(
            bump_version.determine_next_version(
                "0.4.0",
                ["v0.4.0"],
                ["feat(cli): redesign output\n\nBREAKING CHANGE: JSON keys changed"],
            ),
            "1.0.0",
        )
        self.assertEqual(
            bump_version.determine_next_version("0.4.0", ["v0.4.0"], ["refactor!: drop old flag"]),
            "1.0.0",
        )

    def test_manual_bump_ahead_of_tag_is_preserved(self) -> None:
        self.assertEqual(
            bump_version.determine_next_version(
                "0.5.0",
                ["v0.4.0"],
                ["feat: manual release prep"],
                requested_bump="auto",
            ),
            "0.5.0",
        )

    def test_explicit_overrides_and_tag_collision_avoidance(self) -> None:
        self.assertEqual(
            bump_version.determine_next_version("0.4.0", ["v0.4.0"], ["chore: tweak"], requested_bump="minor"),
            "0.5.0",
        )
        self.assertEqual(
            bump_version.determine_next_version("0.4.0", ["v0.4.0"], ["chore: tweak"], requested_bump="major"),
            "1.0.0",
        )
        self.assertEqual(
            bump_version.determine_next_version(
                "0.4.0",
                ["v0.4.0", "v0.4.1", "v0.4.2"],
                ["Fix bug"],
                requested_bump="patch",
            ),
            "0.4.3",
        )

    def test_write_version_files_updates_pyproject_and_init(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            pyproject = root / "pyproject.toml"
            init_py = root / "__init__.py"
            pyproject.write_text(
                '[project]\nname = "t-mail"\nversion = "0.4.0"\ndependencies = []\n',
                encoding="utf-8",
            )
            init_py.write_text(
                '"""t-mail"""\n\n__version__ = "0.4.0"\n__all__ = ["__version__"]\n',
                encoding="utf-8",
            )

            changed = bump_version.write_version_files(pyproject, init_py, "0.4.1")
            self.assertTrue(changed)
            self.assertEqual(bump_version.read_pyproject_version(pyproject), "0.4.1")
            self.assertIn('__version__ = "0.4.1"', init_py.read_text(encoding="utf-8"))

            changed_again = bump_version.write_version_files(pyproject, init_py, "0.4.1")
            self.assertFalse(changed_again)

    def test_update_homebrew_formula_and_validation(self) -> None:
        fixture = (
            'class TMail < Formula\n'
            '  desc "Lightweight, zero-dependency CLI email client"\n'
            '  homepage "https://github.com/DustinS2S/t-mail"\n'
            '  url "https://github.com/DustinS2S/t-mail/archive/refs/tags/v0.4.0.tar.gz"\n'
            '  sha256 "2aa6367aea1aec5a04cc9b8154e47f41c5d8b39190be392753ef7a6911147670"\n'
            '  license "MIT"\n'
            'end\n'
        )
        new_sha = "a" * 64
        with tempfile.TemporaryDirectory() as tmpdir:
            formula = Path(tmpdir) / "t-mail.rb"
            formula.write_text(fixture, encoding="utf-8")

            changed = bump_version.update_homebrew_formula(formula, "0.4.1", new_sha)
            self.assertTrue(changed)
            updated = formula.read_text(encoding="utf-8")
            self.assertIn(
                'url "https://github.com/DustinS2S/t-mail/archive/refs/tags/v0.4.1.tar.gz"',
                updated,
            )
            self.assertIn(f'sha256 "{new_sha}"', updated)

            self.assertFalse(bump_version.update_homebrew_formula(formula, "0.4.1", new_sha))

            with self.assertRaises(ValueError):
                bump_version.update_homebrew_formula(formula, "0.4.2", "not-a-sha")

            broken = Path(tmpdir) / "broken.rb"
            broken.write_text('class TMail < Formula\nend\n', encoding="utf-8")
            with self.assertRaises(ValueError):
                bump_version.update_homebrew_formula(broken, "0.4.2", new_sha)

    def test_extract_closing_issue_and_pr_numbers(self) -> None:
        texts = [
            "Fixes #1 and closes #2\nResolved #10, also see #3 (not a close)",
            "fix #1 again; resolves #10",
        ]
        self.assertEqual(bump_version.extract_closing_issue_numbers(texts), [1, 2, 10])

        commits = [
            "Merge pull request #2 from DustinS2S/issue/1-fetch-with-body",
            "Add feature (#15)",
            "Regular commit without PR",
        ]
        self.assertEqual(bump_version.extract_pr_numbers(commits), [2, 15])

    def test_build_release_issue_comment_and_idempotency(self) -> None:
        comment = bump_version.build_release_issue_comment("DustinS2S/t-mail", "0.4.1", "v0.4.1")
        self.assertIn("https://github.com/DustinS2S/t-mail/releases/tag/v0.4.1", comment)
        self.assertIn("brew update && brew upgrade dustins2s/tap/t-mail", comment)
        self.assertIn("uv tool install --upgrade", comment)
        self.assertIn("pip install --upgrade", comment)

        self.assertFalse(bump_version.has_release_comment([{"body": "Linked PR #2"}], "v0.4.1"))
        self.assertTrue(bump_version.has_release_comment([{"body": comment}], "v0.4.1"))
        self.assertFalse(bump_version.has_release_comment([{"body": comment}], "v0.4.2"))


if __name__ == "__main__":
    unittest.main()
