"""Zero-dependency release version bump and Homebrew formula updater for t-mail."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Set, Tuple

_SEMVER_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
_BREAKING_PREFIX_RE = re.compile(r"(?m)^[a-z]+(\([^)]+\))?!:")
_FEAT_PREFIX_RE = re.compile(r"(?mi)^feat(\([^)]+\))?:")
_PYPROJECT_VERSION_RE = re.compile(r'(?m)^(version\s*=\s*")([^"]+)(")')
_INIT_VERSION_RE = re.compile(r'(?m)^(__version__\s*=\s*")([^"]+)(")')
_FORMULA_URL_RE = re.compile(
    r'(?m)^(\s*url\s+")https://github\.com/DustinS2S/t-mail/archive/refs/tags/v[^"]+\.tar\.gz(")'
)
_FORMULA_SHA_RE = re.compile(r'(?m)^(\s*sha256\s+")[0-9a-fA-F]*(")')
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_CLOSING_ISSUE_RE = re.compile(r"(?i)\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s+#(\d+)\b")
_MERGE_PR_RE = re.compile(r"Merge pull request #(\d+)")
_SQUASH_PR_RE = re.compile(r"\(#(\d+)\)")


def parse_semver(version: str) -> Tuple[int, int, int]:
    """Parse a semantic version string like '0.4.0' or 'v0.4.0' into a 3-tuple."""
    match = _SEMVER_RE.match(version.strip())
    if not match:
        raise ValueError(f"Invalid semantic version: {version!r}")
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def format_semver(parts: Tuple[int, int, int]) -> str:
    """Format a 3-tuple semantic version as 'MAJOR.MINOR.PATCH'."""
    return f"{parts[0]}.{parts[1]}.{parts[2]}"


def bump_semver(version: str, bump_kind: str) -> str:
    """Increment a semantic version by 'patch', 'minor', or 'major'."""
    major, minor, patch = parse_semver(version)
    kind = bump_kind.strip().lower()
    if kind == "major":
        return format_semver((major + 1, 0, 0))
    if kind == "minor":
        return format_semver((major, minor + 1, 0))
    if kind == "patch":
        return format_semver((major, minor, patch + 1))
    raise ValueError(f"Unsupported bump kind: {bump_kind!r}")


def detect_bump_kind(commit_messages: Sequence[str]) -> str:
    """Determine bump level ('major', 'minor', or 'patch') from commit messages."""
    has_minor = False
    for msg in commit_messages:
        if not msg:
            continue
        if "BREAKING CHANGE" in msg or _BREAKING_PREFIX_RE.search(msg):
            return "major"
        if _FEAT_PREFIX_RE.search(msg):
            has_minor = True
    return "minor" if has_minor else "patch"


def _highest_semver_tag(existing_tags: Sequence[str]) -> Optional[Tuple[str, Tuple[int, int, int]]]:
    best_tag: Optional[str] = None
    best_parts: Optional[Tuple[int, int, int]] = None
    for raw_tag in existing_tags:
        tag = raw_tag.strip()
        if not tag:
            continue
        try:
            parts = parse_semver(tag)
        except ValueError:
            continue
        if best_parts is None or parts > best_parts:
            best_parts = parts
            best_tag = tag
    if best_tag is None or best_parts is None:
        return None
    return best_tag, best_parts


def determine_next_version(
    current_version: str,
    existing_tags: Sequence[str],
    commit_messages: Sequence[str],
    requested_bump: str = "auto",
) -> str:
    """Compute the next unique semantic version given current files, tags, and commits."""
    current_parts = parse_semver(current_version)
    current_norm = format_semver(current_parts)

    highest = _highest_semver_tag(existing_tags)
    if highest is not None:
        _, highest_parts = highest
        base_parts = max(current_parts, highest_parts)
    else:
        highest_parts = None
        base_parts = current_parts
    base_version = format_semver(base_parts)

    mode = requested_bump.strip().lower()
    if mode in ("patch", "minor", "major"):
        candidate = bump_semver(base_version, mode)
    elif mode == "auto":
        if highest_parts is not None and current_parts > highest_parts:
            candidate = current_norm
        else:
            candidate = bump_semver(base_version, detect_bump_kind(commit_messages))
    else:
        raise ValueError(f"Unsupported requested bump mode: {requested_bump!r}")

    normalized_tags = set()
    for raw_tag in existing_tags:
        tag = raw_tag.strip()
        if not tag:
            continue
        normalized_tags.add(tag)
        try:
            normalized_tags.add(f"v{format_semver(parse_semver(tag))}")
        except ValueError:
            pass

    while f"v{candidate}" in normalized_tags:
        candidate = bump_semver(candidate, "patch")

    return candidate


def read_pyproject_version(path: Path) -> str:
    """Read the [project].version string from pyproject.toml."""
    content = path.read_text(encoding="utf-8")
    match = _PYPROJECT_VERSION_RE.search(content)
    if not match:
        raise ValueError(f"Could not find version field in {path}")
    return match.group(2)


def _write_lf(path: Path, text: str) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def write_version_files(pyproject_path: Path, init_path: Path, new_version: str) -> bool:
    """Update version strings in pyproject.toml and src/tmail/__init__.py."""
    normalized = format_semver(parse_semver(new_version))

    pyproject_text = pyproject_path.read_text(encoding="utf-8")
    new_pyproject, count_py = _PYPROJECT_VERSION_RE.subn(rf"\g<1>{normalized}\g<3>", pyproject_text, count=1)
    if count_py != 1:
        raise ValueError(f"Could not find version field in {pyproject_path}")

    init_text = init_path.read_text(encoding="utf-8")
    new_init, count_init = _INIT_VERSION_RE.subn(rf"\g<1>{normalized}\g<3>", init_text, count=1)
    if count_init != 1:
        raise ValueError(f"Could not find __version__ field in {init_path}")

    changed = False
    if new_pyproject != pyproject_text:
        _write_lf(pyproject_path, new_pyproject)
        changed = True
    if new_init != init_text:
        _write_lf(init_path, new_init)
        changed = True
    return changed


def update_homebrew_formula(formula_path: Path, version: str, sha256: str) -> bool:
    """Update url and sha256 in a Homebrew Formula/t-mail.rb file."""
    normalized = format_semver(parse_semver(version))
    cleaned_sha = sha256.strip().lower()
    if not _SHA256_RE.match(cleaned_sha):
        raise ValueError(f"Invalid SHA256 digest: {sha256!r}")

    formula_text = formula_path.read_text(encoding="utf-8")
    target_url = f"https://github.com/DustinS2S/t-mail/archive/refs/tags/v{normalized}.tar.gz"
    updated, count_url = _FORMULA_URL_RE.subn(rf"\g<1>{target_url}\g<2>", formula_text, count=1)
    if count_url != 1:
        raise ValueError(f"Could not find release tarball url line in {formula_path}")

    updated, count_sha = _FORMULA_SHA_RE.subn(rf"\g<1>{cleaned_sha}\g<2>", updated, count=1)
    if count_sha != 1:
        raise ValueError(f"Could not find sha256 line in {formula_path}")

    if updated != formula_text:
        _write_lf(formula_path, updated)
        return True
    return False


def extract_closing_issue_numbers(texts: Sequence[str]) -> List[int]:
    """Extract sorted unique positive issue numbers referenced by closing keywords."""
    found: Set[int] = set()
    for text in texts:
        if not text:
            continue
        for match in _CLOSING_ISSUE_RE.finditer(text):
            num = int(match.group(1))
            if num > 0:
                found.add(num)
    return sorted(found)


def extract_pr_numbers(commit_messages: Sequence[str]) -> List[int]:
    """Extract sorted unique positive PR numbers from merge or squash commit messages."""
    found: Set[int] = set()
    for msg in commit_messages:
        if not msg:
            continue
        for pattern in (_MERGE_PR_RE, _SQUASH_PR_RE):
            for match in pattern.finditer(msg):
                num = int(match.group(1))
                if num > 0:
                    found.add(num)
    return sorted(found)


def build_release_issue_comment(repo: str, version: str, tag: str) -> str:
    """Build the markdown comment notifying a closed issue of its release & upgrade paths."""
    norm_tag = tag if tag.startswith("v") else f"v{tag}"
    norm_ver = version.lstrip("v")
    return (
        f"Released in **[t-mail {norm_tag}](https://github.com/{repo}/releases/tag/{norm_tag})** "
        f"(`v{norm_ver}`)! \U0001f389\n\n"
        "You can upgrade now:\n"
        "- **Homebrew (macOS / Linux):** `brew update && brew upgrade dustins2s/tap/t-mail`\n"
        "- **uv:** `uv tool install --upgrade git+https://github.com/DustinS2S/t-mail.git`\n"
        "- **pip / Termux:** `pip install --upgrade git+https://github.com/DustinS2S/t-mail.git`"
    )


def has_release_comment(comments: Sequence[Dict[str, object]], tag: str) -> bool:
    """Return True if any issue comment already links the given release tag."""
    norm_tag = tag if tag.startswith("v") else f"v{tag}"
    marker = f"releases/tag/{norm_tag}"
    for comment in comments:
        body = str(comment.get("body", "") or "")
        if marker in body:
            return True
    return False


def _git_output(args: Sequence[str]) -> str:
    res = subprocess.run(["git", *args], check=True, capture_output=True, text=True)
    return res.stdout


def _collect_tags() -> Sequence[str]:
    out = _git_output(["tag", "--list", "v*"])
    return [line.strip() for line in out.splitlines() if line.strip()]


def _collect_commit_messages(last_tag: Optional[str], end_ref: str = "HEAD") -> Sequence[str]:
    rev_range = f"{last_tag}..{end_ref}" if last_tag else end_ref
    args = ["log", rev_range, "--format=%s%n%b%x1e"]
    if not last_tag:
        args.insert(1, "-n")
        args.insert(2, "20")
    out = _git_output(args)
    return [entry.strip() for entry in out.split("\x1e") if entry.strip()]


def _gh_json(args: Sequence[str]) -> Optional[Dict[str, object]]:
    res = subprocess.run(["gh", *args], capture_output=True, text=True)
    if res.returncode != 0 or not res.stdout.strip():
        return None
    try:
        data = json.loads(res.stdout)
        return data if isinstance(data, dict) else None
    except json.JSONDecodeError:
        return None


def _cmd_bump(args: argparse.Namespace) -> int:
    pyproject_path = Path(args.pyproject)
    init_path = Path(args.init)

    current_version = read_pyproject_version(pyproject_path)
    existing_tags = _collect_tags()
    highest = _highest_semver_tag(existing_tags)
    last_tag = highest[0] if highest else None
    commit_messages = _collect_commit_messages(last_tag)

    next_version = determine_next_version(
        current_version=current_version,
        existing_tags=existing_tags,
        commit_messages=commit_messages,
        requested_bump=args.requested,
    )
    changed = write_version_files(pyproject_path, init_path, next_version)
    tag = f"v{next_version}"

    print(
        f"Current version: {current_version} | Last tag: {last_tag or 'none'} | "
        f"Next version: {next_version} ({tag}) | Files changed: {changed}"
    )

    if args.github_output:
        out_path = Path(args.github_output)
        with out_path.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(f"version={next_version}\n")
            fh.write(f"tag={tag}\n")
            fh.write(f"prev_tag={last_tag or ''}\n")
            fh.write(f"changed={'true' if changed else 'false'}\n")
    return 0


def _cmd_formula(args: argparse.Namespace) -> int:
    changed = update_homebrew_formula(Path(args.path), args.version, args.sha256)
    print(f"Updated formula {args.path} for v{args.version.lstrip('v')} (changed={changed}).")
    return 0


def _cmd_notify_issues(args: argparse.Namespace) -> int:
    prev_tag = args.prev_tag.strip() or None
    commits = _collect_commit_messages(prev_tag, end_ref=args.tag)
    issue_numbers: Set[int] = set(extract_closing_issue_numbers(commits))

    for pr_num in extract_pr_numbers(commits):
        pr_data = _gh_json(
            [
                "pr",
                "view",
                str(pr_num),
                "--repo",
                args.repo,
                "--json",
                "body,closingIssuesReferences",
            ]
        )
        if not pr_data:
            continue
        refs = pr_data.get("closingIssuesReferences")
        if isinstance(refs, list):
            for item in refs:
                if isinstance(item, dict) and isinstance(item.get("number"), int) and item["number"] > 0:
                    issue_numbers.add(item["number"])
        body = str(pr_data.get("body", "") or "")
        issue_numbers.update(extract_closing_issue_numbers([body]))

    if not issue_numbers:
        print(f"No closing issues found between {prev_tag or 'start'} and {args.tag}.")
        return 0

    comment_body = build_release_issue_comment(args.repo, args.version, args.tag)
    for num in sorted(issue_numbers):
        issue_data = _gh_json(
            [
                "issue",
                "view",
                str(num),
                "--repo",
                args.repo,
                "--json",
                "state,comments",
            ]
        )
        if not issue_data:
            print(f"Skipping #{num}: could not inspect issue.")
            continue
        state = str(issue_data.get("state", "")).upper()
        if state != "CLOSED":
            print(f"Skipping #{num}: issue state is {state} (not CLOSED).")
            continue
        comments = issue_data.get("comments")
        if isinstance(comments, list) and has_release_comment(comments, args.tag):
            print(f"Skipping #{num}: already has release comment for {args.tag}.")
            continue
        if args.dry_run:
            print(f"[dry-run] Would comment on #{num} for {args.tag}:\n{comment_body}")
            continue
        subprocess.run(
            ["gh", "issue", "comment", str(num), "--repo", args.repo, "--body", comment_body],
            check=True,
        )
        print(f"Commented on closed issue #{num} for {args.tag}.")

    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Automate t-mail version bumps and Homebrew formula updates.")
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_bump = sub.add_parser("bump", help="Compute and write the next semantic version")
    p_bump.add_argument(
        "--requested",
        choices=["auto", "patch", "minor", "major"],
        default="auto",
        help="Requested bump strategy (default: auto)",
    )
    p_bump.add_argument("--pyproject", default="pyproject.toml", help="Path to pyproject.toml")
    p_bump.add_argument("--init", default="src/tmail/__init__.py", help="Path to src/tmail/__init__.py")
    p_bump.add_argument("--github-output", default=None, help="Path to $GITHUB_OUTPUT file")
    p_bump.set_defaults(func=_cmd_bump)

    p_formula = sub.add_parser("formula", help="Update Homebrew Formula/t-mail.rb url and sha256")
    p_formula.add_argument("--path", required=True, help="Path to Formula/t-mail.rb")
    p_formula.add_argument("--version", required=True, help="Release version (e.g. 0.4.1)")
    p_formula.add_argument("--sha256", required=True, help="64-hex SHA256 of release tarball")
    p_formula.set_defaults(func=_cmd_formula)

    p_notify = sub.add_parser("notify-issues", help="Comment release upgrade instructions on closed issues")
    p_notify.add_argument("--repo", required=True, help="GitHub repository (owner/name)")
    p_notify.add_argument("--version", required=True, help="Release version (e.g. 0.4.1)")
    p_notify.add_argument("--tag", required=True, help="Release tag (e.g. v0.4.1)")
    p_notify.add_argument("--prev-tag", default="", help="Previous release tag (optional)")
    p_notify.add_argument("--dry-run", action="store_true", help="Print actions without posting comments")
    p_notify.set_defaults(func=_cmd_notify_issues)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
