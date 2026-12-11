"""Tags a release on main, after its pull request is merged: `make tag`.

It checks that the version is the same in every file that carries it, that CHANGELOG.md has its
section, and that main is clean and level with the remote. Then it makes the annotated tag
vX.Y.Z, whose message is that section with each paragraph and list item on one line, because
GitHub keeps line breaks in release notes. `gh release create vX.Y.Z --notes-from-tag` publishes
it.

    python3 scripts/release.py [--dry-run] [--remote origin]

Standard library only.
"""

import argparse
import re
import subprocess
import sys
import tomllib
from collections.abc import Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_VERSION = re.compile(r"\d+\.\d+\.\d+")
# Where else the version is written, and how to find it there.
_ALSO_CARRY_THE_VERSION = {
    "src/adspend/__init__.py": r'^__version__ = "([^"]+)"$',
    "transform/dbt_project.yml": r'^version: "([^"]+)"$',
    "uv.lock": r'^name = "adspend-platform"\nversion = "([^"]+)"$',
}
_GIT_TIMEOUT_S = 60


class ReleaseError(Exception):
    """Something to fix before the release can be tagged; the message says what."""


def project_version(root: Path) -> str:
    """The version in pyproject.toml, once every other file that carries it agrees."""
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    version = str(project["version"])
    if not _VERSION.fullmatch(version):
        raise ReleaseError(f"pyproject.toml: {version!r} is not X.Y.Z")
    for name, pattern in _ALSO_CARRY_THE_VERSION.items():
        found = re.search(pattern, (root / name).read_text(encoding="utf-8"), re.MULTILINE)
        if found is None:
            raise ReleaseError(f"{name}: no version found")
        if found.group(1) != version:
            raise ReleaseError(f"{name} says {found.group(1)}, and pyproject.toml {version}")
    return version


def changelog_section(changelog: str, version: str) -> str:
    """The text under `## [version] - YYYY-MM-DD`, up to the next release's heading."""
    heading = re.search(
        rf"^## \[{re.escape(version)}\] - \d{{4}}-\d{{2}}-\d{{2}}$", changelog, re.MULTILINE
    )
    if heading is None:
        raise ReleaseError(f"CHANGELOG.md has no '## [{version}] - YYYY-MM-DD' section")
    rest = changelog[heading.end() :]
    following = re.search(r"^## \[", rest, re.MULTILINE)
    section = (rest[: following.start()] if following else rest).strip()
    if not section:
        raise ReleaseError(f"CHANGELOG.md: the section for {version} is empty")
    return section


def unwrap(markdown: str) -> str:
    """Each paragraph and list item on one line. Headings, blank lines, the indent of a list
    item and fenced code stay as they were."""
    lines: list[str] = []
    fenced = False
    for line in markdown.splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            fenced = not fenced
            lines.append(line.rstrip())
            continue
        starts_anew = fenced or not stripped or stripped.startswith(("- ", "* ", "#"))
        previous = lines[-1] if lines else ""
        if starts_anew or not previous.strip() or previous.lstrip().startswith(("#", "```")):
            lines.append(line.rstrip())
        else:
            lines[-1] = f"{previous} {stripped}"
    return "\n".join(lines)


def git(root: Path, arguments: Sequence[str], stdin: str = "") -> str:
    try:
        done = subprocess.run(  # noqa: S603 - git with our own arguments
            ["git", "-C", str(root), *arguments],  # noqa: S607 - git from PATH
            input=stdin,
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ReleaseError(f"git {arguments[0]} could not run: {e}") from e
    if done.returncode != 0:
        raise ReleaseError(f"git {' '.join(arguments)}: {done.stderr.strip()}")
    return done.stdout.strip()


def check_main(root: Path, remote: str, tag: str) -> None:
    """On main, nothing uncommitted, level with the remote, and the tag not taken."""
    branch = git(root, ["rev-parse", "--abbrev-ref", "HEAD"])
    if branch != "main":
        raise ReleaseError(f"releases are tagged on main, and this is {branch}")
    if git(root, ["status", "--porcelain"]):
        raise ReleaseError("there are uncommitted changes; commit or stash them first")
    git(root, ["fetch", "--quiet", remote, "main"])
    head = git(root, ["rev-parse", "HEAD"])
    remote_head = git(root, ["rev-parse", f"{remote}/main"])
    if head != remote_head:
        raise ReleaseError(
            f"main is at {head[:7]} and {remote}/main at {remote_head[:7]}: pull or push first"
        )
    taken_here = git(root, ["tag", "--list", tag])
    taken_there = git(root, ["ls-remote", "--tags", remote, f"refs/tags/{tag}"])
    if taken_here or taken_there:
        raise ReleaseError(f"{tag} exists already; a release is never tagged twice")


def main(argv: Sequence[str] | None = None, root: Path = ROOT) -> int:
    parser = argparse.ArgumentParser(description="Tag the release on main.")
    parser.add_argument("--dry-run", action="store_true", help="check and show the message only")
    parser.add_argument("--remote", default="origin")
    args = parser.parse_args(argv)
    try:
        version = project_version(root)
        tag = f"v{version}"
        changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
        message = unwrap(changelog_section(changelog, version))
        if args.dry_run:
            print(f"{tag}, once main passes its checks:\n\n{message}")
            return 0
        check_main(root, args.remote, tag)
        # Verbatim: git's default cleanup drops lines that start with "#", the section's headings.
        git(root, ["tag", "--annotate", "--cleanup=verbatim", tag, "--file", "-"], message)
    except ReleaseError as e:
        print(f"not tagged: {e}", file=sys.stderr)
        return 1
    print(f"tagged {tag}. Next:\n  git push {args.remote} {tag}")
    print(f"  gh release create {tag} --notes-from-tag")
    return 0


if __name__ == "__main__":
    sys.exit(main())
