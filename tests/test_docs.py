"""The documentation keeps up with itself: every relative link and anchor resolves, the indexes of
decision records, runbooks and postmortems are complete, the places that name a runbook, the
watchdog's issue and the incident form, name ones that exist, and the changelog links every
release."""

import re
from pathlib import Path

import pytest
import yaml

from tests.support import ROOT, load_script

_SKIP = {"node_modules", "data", "target", "dbt_packages", "logs"}


def _ours(path: Path) -> bool:
    """Not generated or installed: no hidden folder but .github, none of the build folders."""
    parts = path.relative_to(ROOT).parts
    hidden = any(part.startswith(".") and part != ".github" for part in parts)
    return not hidden and not _SKIP.intersection(parts)


MARKDOWN = sorted(path for path in ROOT.rglob("*.md") if _ours(path))
ADR = ROOT / "docs" / "adr"
RUNBOOKS = ROOT / "docs" / "runbooks"
POSTMORTEMS = ROOT / "docs" / "postmortems"
_LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")
_FENCE = re.compile(r"^```.*?^```", re.MULTILINE | re.DOTALL)


def _prose(path: Path) -> str:
    """The file without its fenced code, where brackets are code, not links."""
    return _FENCE.sub("", path.read_text(encoding="utf-8"))


def _slug(heading: str) -> str:
    """The anchor GitHub gives a heading."""
    text = re.sub(r"[^\w\- ]", "", heading.strip().lower())
    return text.replace(" ", "-")


def _anchors(path: Path) -> set[str]:
    return {
        _slug(match.group(1)) for match in re.finditer(r"^#{1,6} (.+)$", _prose(path), re.MULTILINE)
    }


def _names(folder: Path, *leave_out: str) -> set[str]:
    return {path.stem for path in folder.glob("*.md")} - {"README", *leave_out}


def test_the_docs_are_found() -> None:
    assert ROOT / "README.md" in MARKDOWN
    assert RUNBOOKS / "README.md" in MARKDOWN


@pytest.mark.parametrize("path", MARKDOWN, ids=lambda path: str(path.relative_to(ROOT)))
def test_every_relative_link_and_anchor_resolves(path: Path) -> None:
    broken = []
    for target in _LINK.findall(_prose(path)):
        if re.match(r"[a-z]+:", target):  # https:, mailto: and the like
            continue
        file_part, _, anchor = target.partition("#")
        linked = (path.parent / file_part).resolve() if file_part else path
        if not linked.exists():
            broken.append(f"{target}: no such file")
        elif anchor and linked.suffix == ".md" and anchor not in _anchors(linked):
            broken.append(f"{target}: no such heading")

    assert broken == []


def test_every_decision_record_is_listed_with_its_own_status_and_date() -> None:
    rows = re.findall(
        r"^\| (\d+) \| \[(.+?)\]\((\d{4}-[a-z0-9-]+\.md)\) \| (.+?) \| (\d{4}-\d{2}-\d{2}) \|$",
        (ADR / "README.md").read_text(encoding="utf-8"),
        re.MULTILINE,
    )
    records = sorted(path.name for path in ADR.glob("[0-9][0-9][0-9][0-9]-*.md"))

    assert [row[2] for row in rows] == records
    for number, title, name, status, day in rows:
        text = (ADR / name).read_text(encoding="utf-8")
        assert name.startswith(f"{int(number):04d}-")
        assert text.startswith(f"# {number}. {title}\n"), name
        assert f"\nDate: {day}. Status: {status}.\n" in text, name
        assert re.fullmatch(r"proposed|accepted|deprecated|superseded by \d+", status), name
        for section in ("## Context", "## Decision", "## Consequences"):
            assert f"\n{section}\n" in text, f"{name}: {section}"


def test_the_records_are_numbered_without_gaps() -> None:
    numbers = sorted(int(path.name[:4]) for path in ADR.glob("[0-9][0-9][0-9][0-9]-*.md"))

    assert numbers == list(range(1, len(numbers) + 1))


@pytest.mark.parametrize(
    ("folder", "index"),
    [(RUNBOOKS, RUNBOOKS / "README.md"), (POSTMORTEMS, POSTMORTEMS / "README.md")],
    ids=["runbooks", "postmortems"],
)
def test_every_page_is_in_its_index(folder: Path, index: Path) -> None:
    linked = {
        Path(target).stem for target in _LINK.findall(_prose(index)) if target.endswith(".md")
    }

    assert _names(folder) <= linked


def test_the_watchdog_links_runbooks_that_exist() -> None:
    watchdog = load_script("watchdog")

    named = {watchdog.APP_DOWN, watchdog.DAILY_RUN_FAILED, watchdog.BILLING_BLOCKED}
    assert named <= _names(RUNBOOKS)


def test_the_incident_form_offers_every_runbook_for_an_incident() -> None:
    form = yaml.safe_load((ROOT / ".github/ISSUE_TEMPLATE/incident.yml").read_text("utf-8"))
    (choice,) = [part for part in form["body"] if part.get("id") == "runbook"]
    options = set(choice["attributes"]["options"]) - {"none fits; this needs a new one"}

    # The cost review is a routine, not something to start an incident from.
    assert options == _names(RUNBOOKS, "cost-review")


def test_the_changelog_links_every_release() -> None:
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    versions = re.findall(r"^## \[(\d+\.\d+\.\d+)\]", changelog, re.MULTILINE)
    links = dict(re.findall(r"^\[([^\]]+)\]: (\S+)$", changelog, re.MULTILINE))
    repository = "https://github.com/lecorrr/adspend-platform"

    assert versions
    assert links.get("Unreleased") == f"{repository}/compare/v{versions[0]}...HEAD"
    for version in versions:
        assert links.get(version) == f"{repository}/releases/tag/v{version}", version
