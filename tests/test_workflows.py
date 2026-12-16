"""The rules the GitHub workflows, rulesets and Dependabot keep, which no run on a branch would
show: actions pinned to commits, read-only tokens by default, every deploy taking the traffic,
the ruleset requiring exactly CI's jobs, the watchdog running after the data is due, one uv
version, and images pinned by digest where Dependabot can reach, edit and its exceptions name
them."""

import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import yaml

from adspend.web.config import WebSettings
from tests.support import ROOT

WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
KYIV = ZoneInfo("Europe/Kyiv")
# The registries Dependabot's updates reach: Docker Hub, which an image without a host is
# from, and GitHub's. n8n's own, docker.n8n.io, failed its first run.
DEPENDABOT_REGISTRIES = {None, "ghcr.io"}
# A tag with the digest it stood for: the tag says which release, the digest pins the bytes, and
# Dependabot moves both, a rebuilt image of the same tag included.
PINNED = re.compile(r"[^\s@]+:[^\s@/]+@sha256:[0-9a-f]{64}")


def _load(path: Path) -> dict[Any, Any]:
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _triggers(workflow: dict[Any, Any]) -> dict[str, Any]:
    # YAML 1.1 reads the key `on` as true.
    triggers = workflow.get("on", workflow.get(True))
    assert isinstance(triggers, dict)
    return triggers


def _steps(workflow: dict[Any, Any]) -> list[dict[str, Any]]:
    return [step for job in workflow["jobs"].values() for step in job.get("steps", [])]


def _dockerfile_images() -> list[str]:
    """The images the Dockerfile starts from, without the stages it builds on."""
    images, stages = [], set()
    for line in (ROOT / "Dockerfile").read_text(encoding="utf-8").splitlines():
        found = re.match(r"FROM\s+(\S+)(?:\s+AS\s+(\S+))?", line, re.IGNORECASE)
        if found:
            if found.group(1) not in stages:
                images.append(found.group(1))
            if found.group(2):
                stages.add(found.group(2))
    return images


def _compose_images() -> list[str]:
    """The images of the local stack, without the ones built here."""
    services = _load(ROOT / "compose.yaml")["services"].values()
    return [s["image"] for s in services if not s["image"].startswith("adspend-")]


def _registry(image: str) -> str | None:
    first, _, rest = image.partition("/")
    return first if rest and ("." in first or ":" in first or first == "localhost") else None


def _dependency(image: str) -> str:
    """The image's name as Dependabot calls it: no registry, tag or digest."""
    name = image.split("@", maxsplit=1)[0]
    if _registry(name):
        name = name.partition("/")[2]
    return name.rsplit(":", 1)[0] if ":" in name.rsplit("/", 1)[-1] else name


def _dependabot(ecosystem: str) -> dict[str, Any]:
    updates = _load(ROOT / ".github/dependabot.yml")["updates"]
    return next(update for update in updates if update["package-ecosystem"] == ecosystem)


def test_there_are_workflows() -> None:
    assert {path.name for path in WORKFLOWS} >= {"ci.yml", "deploy.yml", "watchdog.yml"}


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda path: path.name)
def test_every_action_is_pinned_to_a_commit_with_its_version_beside_it(path: Path) -> None:
    uses = re.findall(r"uses:\s*(\S+)(.*)", path.read_text(encoding="utf-8"))

    for action, comment in uses:
        assert re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", action), action
        assert re.fullmatch(r"\s*# v\d+(\.\d+)*", comment), f"{action}: no version comment"


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda path: path.name)
def test_the_token_reads_only_unless_a_job_asks_for_more(path: Path) -> None:
    workflow = _load(path)

    assert workflow["permissions"] == {"contents": "read"}
    assert "pull_request_target" not in _triggers(workflow)


def test_each_deploy_of_a_service_sends_it_all_the_traffic() -> None:
    deploy = _load(ROOT / ".github/workflows/deploy.yml")
    runs = [step["run"] for step in _steps(deploy) if "run" in step]
    updated = [run for run in runs if "gcloud run services update " in run]

    assert len(updated) == 2
    for run in updated:
        service = re.search(r'gcloud run services update "(\$\w+)"', run)
        assert service is not None
        assert f'gcloud run services update-traffic "{service.group(1)}" --to-latest' in run


def test_main_requires_exactly_the_ci_jobs() -> None:
    ruleset = json.loads((ROOT / ".github/rulesets/main.json").read_text(encoding="utf-8"))
    checks = next(r for r in ruleset["rules"] if r["type"] == "required_status_checks")
    required = {check["context"] for check in checks["parameters"]["required_status_checks"]}

    assert required == set(_load(ROOT / ".github/workflows/ci.yml")["jobs"])
    assert {
        check["integration_id"] for check in checks["parameters"]["required_status_checks"]
    } == {
        15368  # GitHub Actions
    }


def test_ci_runs_on_every_pull_request() -> None:
    triggers = _triggers(_load(ROOT / ".github/workflows/ci.yml"))

    assert "pull_request" in triggers
    assert triggers["pull_request"] is None  # no branch or path filter that could skip it


def _watchdog_runs(day: date) -> list[datetime]:
    """When the watchdog runs on a day, in Kyiv."""
    schedules = _triggers(_load(ROOT / ".github/workflows/watchdog.yml"))["schedule"]
    runs = []
    for schedule in schedules:
        minute, hour, *_ = schedule["cron"].split()
        utc = datetime(day.year, day.month, day.day, int(hour), int(minute), tzinfo=ZoneInfo("UTC"))
        runs.append(utc.astimezone(KYIV))
    return sorted(runs)


@pytest.mark.parametrize(
    "day",
    [date(2026, 1, 15), date(2026, 7, 15)],
    ids=["winter, UTC+2", "summer, UTC+3"],
)
def test_the_watchdog_looks_after_the_data_is_due(day: date) -> None:
    first, *_ = runs = _watchdog_runs(day)
    due = WebSettings.model_fields["data_due"].default

    assert all(run.time() >= due for run in runs)
    # And early enough that the same morning's problem is reported the same morning.
    assert first - first.replace(hour=due.hour, minute=due.minute) < timedelta(hours=2)


def test_the_watchdog_runs_again_later_in_the_morning() -> None:
    # GitHub may start a scheduled run late, or drop it when it is busy, so one run a morning
    # can leave a day unwatched.
    first, *later = _watchdog_runs(date(2026, 1, 15))

    assert later
    assert later[0] - first >= timedelta(hours=1)


def test_the_workflows_install_the_uv_the_image_is_built_with() -> None:
    (uv_image,) = [image for image in _dockerfile_images() if _dependency(image) == "astral-sh/uv"]
    built_with = uv_image.split("@", maxsplit=1)[0].rsplit(":", 1)[1]
    installed = [
        step.get("with", {}).get("version")
        for path in WORKFLOWS
        for step in _steps(_load(path))
        if step.get("uses", "").startswith("astral-sh/setup-uv@")
    ]

    assert installed
    assert set(installed) == {built_with}, f"the Dockerfile has uv {built_with}"


@pytest.mark.parametrize(
    "images", [_dockerfile_images(), _compose_images()], ids=["Dockerfile", "compose.yaml"]
)
def test_every_image_comes_from_a_registry_dependabot_reaches(images: list[str]) -> None:
    assert images
    for image in images:
        assert _registry(image) in DEPENDABOT_REGISTRIES, image


@pytest.mark.parametrize(
    "images", [_dockerfile_images(), _compose_images()], ids=["Dockerfile", "compose.yaml"]
)
def test_every_image_is_pinned_by_its_tag_and_digest(images: list[str]) -> None:
    assert images
    assert [image for image in images if not PINNED.fullmatch(image)] == []


def test_no_workflow_starts_containers_of_its_own() -> None:
    # A service or job container's image would be pinned where Dependabot does not look; CI's
    # Postgres comes from compose.yaml instead.
    containers = [
        f"{path.name}: {name}"
        for path in WORKFLOWS
        for name, job in _load(path)["jobs"].items()
        if "services" in job or "container" in job
    ]

    assert containers == []


@pytest.mark.parametrize(
    ("ecosystem", "images"),
    [("docker", _dockerfile_images()), ("docker-compose", _compose_images())],
    ids=["Dockerfile", "compose.yaml"],
)
def test_dependabots_exceptions_name_images_it_updates(ecosystem: str, images: list[str]) -> None:
    exceptions = {rule["dependency-name"] for rule in _dependabot(ecosystem).get("ignore", [])}

    assert exceptions <= {_dependency(image) for image in images}


def test_every_image_line_of_the_local_stack_names_the_image_in_full() -> None:
    # Dependabot edits an image line as text, and cannot follow a YAML anchor or alias there.
    lines = (ROOT / "compose.yaml").read_text(encoding="utf-8").splitlines()
    images = [
        line.split("image:", 1)[1].strip() for line in lines if line.strip().startswith("image:")
    ]

    assert images
    assert [image for image in images if image.startswith(("&", "*"))] == []


def test_each_image_of_the_local_stack_has_one_version() -> None:
    versions: dict[str, set[str]] = {}
    for image in _compose_images():
        versions.setdefault(_dependency(image), set()).add(image)

    assert {name: tags for name, tags in versions.items() if len(tags) > 1} == {}
