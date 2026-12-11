"""`make tag`: the version agrees everywhere, the CHANGELOG section becomes the tag's message with
each item on one line, and the tag is made only on a clean main that is level with its remote."""

import re
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.support import ROOT, load_script

release = load_script("release")

CHANGELOG = """# Changelog

## [Unreleased]

## [0.7.0] - 2026-12-11

The seventh milestone: team standards, wrapped
over two lines.

### Added

- A watchdog that checks the app every
  morning.
  - With a nested item
    that wraps.

```sh
make tag
```

## [0.6.0] - 2026-12-04

### Added

- Older things.
"""


def test_the_section_is_the_releases_own_with_each_item_on_one_line() -> None:
    message = release.unwrap(release.changelog_section(CHANGELOG, "0.7.0"))

    assert message == (
        "The seventh milestone: team standards, wrapped over two lines.\n"
        "\n"
        "### Added\n"
        "\n"
        "- A watchdog that checks the app every morning.\n"
        "  - With a nested item that wraps.\n"
        "\n"
        "```sh\n"
        "make tag\n"
        "```"
    )


def test_the_last_section_runs_to_the_end() -> None:
    assert release.changelog_section(CHANGELOG, "0.6.0") == "### Added\n\n- Older things."


def test_a_release_without_a_section_is_not_tagged() -> None:
    with pytest.raises(release.ReleaseError, match=r"no '## \[0.8.0\] - YYYY-MM-DD' section"):
        release.changelog_section(CHANGELOG, "0.8.0")


def test_a_release_with_an_empty_section_is_not_tagged() -> None:
    changelog = "# Changelog\n\n## [0.8.0] - 2026-12-12\n\n## [0.7.0] - 2026-12-11\n\n- x\n"

    with pytest.raises(release.ReleaseError, match=r"the section for 0\.8\.0 is empty"):
        release.changelog_section(changelog, "0.8.0")


def test_this_repositorys_version_agrees_everywhere() -> None:
    assert release.project_version(ROOT)


def _project(root: Path, version: str = "0.7.0", **override: str) -> None:
    files = {
        "pyproject.toml": f'[project]\nname = "adspend-platform"\nversion = "{version}"\n',
        "src/adspend/__init__.py": f'__version__ = "{version}"\n',
        "transform/dbt_project.yml": f'name: adspend\nversion: "{version}"\n',
        "uv.lock": f'[[package]]\nname = "adspend-platform"\nversion = "{version}"\n',
        "CHANGELOG.md": CHANGELOG,
    }
    for name, text in (files | override).items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")


@pytest.mark.parametrize(
    ("override", "message"),
    [
        (
            {"src/adspend/__init__.py": '__version__ = "0.6.0"\n'},
            "src/adspend/__init__.py says 0.6.0",
        ),
        ({"transform/dbt_project.yml": "name: adspend\n"}, "transform/dbt_project.yml: no version"),
        ({"pyproject.toml": '[project]\nversion = "0.7"\n'}, "'0.7' is not X.Y.Z"),
    ],
)
def test_a_version_that_disagrees_is_named(
    tmp_path: Path, override: dict[str, str], message: str
) -> None:
    _project(tmp_path, **override)

    with pytest.raises(release.ReleaseError, match=message):
        release.project_version(tmp_path)


# Against a real git repository and its remote


def _git(root: Path, *arguments: str) -> str:
    git = shutil.which("git")
    assert git is not None
    done = subprocess.run(  # noqa: S603 - git with the test's arguments
        [git, "-C", str(root), *arguments], capture_output=True, text=True, check=True
    )
    return done.stdout.strip()


@pytest.fixture
def repository(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A clone of a bare remote, with the project committed on main and pushed."""
    for variable, value in {
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
    }.items():
        monkeypatch.setenv(variable, value)
    remote = tmp_path / "remote.git"
    _git(tmp_path, "init", "--quiet", "--bare", "--initial-branch=main", str(remote))
    root = tmp_path / "work"
    _git(tmp_path, "clone", "--quiet", str(remote), str(root))
    _git(root, "symbolic-ref", "HEAD", "refs/heads/main")
    _project(root)
    _git(root, "add", "--all")
    _git(root, "commit", "--quiet", "--message", "Release 0.7.0")
    _git(root, "push", "--quiet", "origin", "main")
    return root


def test_the_tag_is_annotated_with_the_whole_section(repository: Path) -> None:
    assert release.main([], root=repository) == 0

    # Git drops lines that start with "#" from a message unless told not to, and the release
    # notes would lose their "### Added" headings.
    message = _git(repository, "tag", "--list", "--format=%(contents)", "v0.7.0")
    assert message == release.unwrap(release.changelog_section(CHANGELOG, "0.7.0")).strip()
    assert "### Added" in message
    assert _git(repository, "cat-file", "-t", "v0.7.0") == "tag"


def test_a_dry_run_tags_nothing(repository: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert release.main(["--dry-run"], root=repository) == 0

    assert "v0.7.0, once main passes its checks" in capsys.readouterr().out
    assert _git(repository, "tag", "--list") == ""


def _on_a_branch(root: Path) -> None:
    _git(root, "switch", "--quiet", "--create", "feature")


def _uncommitted(root: Path) -> None:
    (root / "notes.txt").write_text("draft", encoding="utf-8")


def _behind(root: Path) -> None:
    _git(root, "commit", "--quiet", "--allow-empty", "--message", "Not pushed")


def _tagged(root: Path) -> None:
    _git(root, "tag", "--annotate", "v0.7.0", "--message", "made by hand")


@pytest.mark.parametrize(
    ("arrange", "message"),
    [
        (_on_a_branch, "releases are tagged on main, and this is feature"),
        (_uncommitted, "there are uncommitted changes"),
        (_behind, "main is at [0-9a-f]{7} and origin/main at [0-9a-f]{7}: pull or push first"),
        (_tagged, "v0.7.0 exists already; a release is never tagged twice"),
    ],
)
def test_the_tag_waits_for_a_clean_main_level_with_its_remote(
    repository: Path,
    capsys: pytest.CaptureFixture[str],
    arrange: Callable[[Path], None],
    message: str,
) -> None:
    arrange(repository)
    tags_before = _git(repository, "tag", "--list")

    assert release.main([], root=repository) == 1

    assert re.search(message, capsys.readouterr().err)
    assert _git(repository, "tag", "--list") == tags_before
