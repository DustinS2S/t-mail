"""Zero-dependency release version bump and Homebrew formula updater for t-mail."""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path
from typing import Optional, Sequence, Tuple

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


def _git_output(args: Sequence[str]) -> str:
    res = subprocess.run(["git", *args], check=True, capture_output=True, text=True)
    return res.stdout


def _collect_tags() -> Sequence[str]:
    out = _git_output(["tag", "--list", "v*"])
    return [line.strip() for line in out.splitlines() if line.strip()]


def _collect_commit_messages(last_tag: Optional[str]) -> Sequence[str]:
    rev_range = f"{last_tag}..HEAD" if last_tag else "HEAD"
    args = ["log", rev_range, "--format=%s%n%b%x1e"]
    if not last_tag:
        args.insert(1, "-n")
        args.insert(2, "20")
    out = _git_output(args)
    return [entry.strip() for entry in out.split("\x1e") if entry.strip()]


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
            fh.write(f"changed={'true' if changed else 'false'}\n")
    return 0


def _cmd_formula(args: argparse.Namespace) -> int:
    changed = update_homebrew_formula(Path(args.path), args.version, args.sha256)
    print(f"Updated formula {args.path} for v{args.version.lstrip('v')} (changed={changed}).")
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

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
