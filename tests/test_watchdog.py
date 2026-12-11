"""The morning watchdog: what it makes of the app's health answer, its retries, the one incident
issue it keeps, and the script run for real against a stub app and a stand-in for `gh`."""

import json
import os
import subprocess
import sys
import threading
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from tests.support import ROOT, load_script

watchdog = load_script("watchdog")

NOW = datetime(2026, 12, 11, 5, 47, tzinfo=UTC)
REPO = "lecorrr/adspend-platform"
OK = {
    "status": "ok",
    "version": "0.7.0",
    "data_through": "2026-12-10",
    "expected_through": "2026-12-10",
}
STALE = OK | {"status": "stale", "data_through": "2026-12-09"}


def _answer(body: object, status: int = 200) -> Any:
    return watchdog.Answer(status, json.dumps(body).encode())


# What an answer means


def test_a_fresh_answer_is_healthy() -> None:
    verdict = watchdog.read_health(_answer(OK))

    assert verdict.healthy
    assert verdict.summary == "version 0.7.0, data through 2026-12-10"


@pytest.mark.parametrize(
    ("body", "summary"),
    [
        (STALE, "the data is stale: the app has pacing through 2026-12-09, and 2026-12-10 is due"),
        (STALE | {"data_through": None}, "the data is stale: the app has no pacing at all, and"),
    ],
)
def test_stale_data_points_at_the_daily_run(body: dict[str, Any], summary: str) -> None:
    verdict = watchdog.read_health(_answer(body))

    assert not verdict.healthy
    assert verdict.summary.startswith(summary)
    assert verdict.runbook == "daily-run-failed"


@pytest.mark.parametrize(
    "body",
    [
        b"<html>Service Unavailable</html>",
        b"[]",
        json.dumps({"status": "ok"}).encode(),
        json.dumps(OK | {"status": "fine"}).encode(),
        json.dumps(OK | {"data_through": "yesterday"}).encode(),
        json.dumps(OK | {"expected_through": 20261210}).encode(),
        # Nothing the app says reaches the issue's markdown unchecked.
        json.dumps(OK | {"version": "[click](https://example.com)"}).encode(),
    ],
)
def test_an_answer_of_another_shape_is_a_problem_with_the_app(body: bytes) -> None:
    verdict = watchdog.read_health(watchdog.Answer(200, body))

    assert not verdict.healthy
    assert verdict.summary == "the app's health answer is not what it should be"
    assert verdict.runbook == "app-down"


# Asking again


class Answers:
    """Hands out canned answers in order, raising the ones that are exceptions."""

    def __init__(self, *answers: Any) -> None:
        self.answers = list(answers)
        self.urls: list[str] = []

    def __call__(self, url: str) -> Any:
        self.urls.append(url)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def test_a_cold_start_is_waited_out() -> None:
    answers = Answers(_answer({}, 503), OSError("timed out"), _answer(OK))
    waits: list[float] = []

    verdict = watchdog.check("https://app.example", answers, waits.append)

    assert verdict.healthy
    assert waits == [60.0, 60.0]
    assert answers.urls == ["https://app.example/api/v1/health"] * 3


@pytest.mark.parametrize(
    ("answers", "attempts", "summary"),
    [
        ([_answer({}, 503)] * 3, 3, "the app answered HTTP 503, 3 times"),
        ([OSError("Connection refused")], 1, "the app did not answer (Connection refused), once"),
    ],
)
def test_an_app_that_never_answers_is_down(answers: list[Any], attempts: int, summary: str) -> None:
    verdict = watchdog.check("https://app.example", Answers(*answers), lambda s: None, attempts)

    assert (verdict.healthy, verdict.summary, verdict.runbook) == (False, summary, "app-down")


def test_a_client_error_is_not_asked_again() -> None:
    answers = Answers(_answer({}, 404))

    verdict = watchdog.check("https://app.example", answers, lambda s: None)

    assert verdict.summary == "the app answered HTTP 404 at /api/v1/health"
    assert len(answers.urls) == 1


# The issue


class Gh:
    """Records each call to `gh` with its input, and answers `issue list` with the open ones."""

    def __init__(self, open_issues: Sequence[int] = ()) -> None:
        self.listed = json.dumps([{"number": number} for number in open_issues])
        self.calls: list[tuple[list[str], str]] = []

    def __call__(self, arguments: Sequence[str], stdin: str) -> str:
        self.calls.append((list(arguments), stdin))
        return self.listed if list(arguments[:2]) == ["issue", "list"] else ""

    def commands(self) -> list[str]:
        return [" ".join(arguments[:2]) for arguments, _ in self.calls]


LINKS = watchdog.Links(REPO, run_url=f"https://github.com/{REPO}/actions/runs/42")


def test_the_first_bad_morning_opens_an_incident_that_links_the_runbooks() -> None:
    gh = Gh()
    stale = watchdog.read_health(_answer(STALE))

    code = watchdog.report(stale, watchdog.Issues(REPO, gh), LINKS, NOW)

    assert code == 1
    assert gh.commands() == ["issue list", "label create", "label create", "issue create"]
    arguments, body = gh.calls[-1]
    assert arguments[arguments.index("--title") + 1] == f"Watchdog: {stale.summary}"
    assert [arguments[i + 1] for i, a in enumerate(arguments) if a == "--label"] == [
        "incident",
        "watchdog",
    ]
    assert "2026-12-11 05:47 UTC (07:47 in Kyiv)" in body
    assert f"https://github.com/{REPO}/blob/main/docs/runbooks/daily-run-failed.md" in body
    assert f"https://github.com/{REPO}/blob/main/docs/runbooks/billing-blocked.md" in body
    assert f"https://github.com/{REPO}/actions/runs/42" in body


def test_a_problem_that_lasts_is_added_to_the_open_issue() -> None:
    gh = Gh(open_issues=[7])

    code = watchdog.report(
        watchdog.read_health(_answer(STALE)), watchdog.Issues(REPO, gh), LINKS, NOW
    )

    assert code == 1
    assert gh.commands() == ["issue list", "issue comment"]
    assert gh.calls[-1][0][2] == "7"


def test_the_first_healthy_morning_closes_the_issue() -> None:
    gh = Gh(open_issues=[7])

    code = watchdog.report(watchdog.read_health(_answer(OK)), watchdog.Issues(REPO, gh), LINKS, NOW)

    assert code == 0
    assert gh.commands() == ["issue list", "issue close"]
    arguments = gh.calls[-1][0]
    assert arguments[2] == "7"
    assert "Healthy again at 2026-12-11 05:47 UTC" in arguments[arguments.index("--comment") + 1]


def test_a_healthy_morning_without_an_issue_only_looks() -> None:
    gh = Gh()

    assert (
        watchdog.report(watchdog.read_health(_answer(OK)), watchdog.Issues(REPO, gh), LINKS, NOW)
        == 0
    )
    assert gh.commands() == ["issue list"]


def test_an_unexpected_listing_from_gh_stops_the_watchdog() -> None:
    def odd(arguments: Sequence[str], stdin: str) -> str:
        return "<html>"

    with pytest.raises(watchdog.WatchdogError, match="gh issue list answered something unexpected"):
        watchdog.Issues(REPO, odd).find_open()


# The script itself, against a stub app and a stand-in `gh` on PATH

FAKE_GH = """#!{python}
import json, os, sys
with open(os.environ["FAKE_GH_LOG"], "a") as log:
    log.write(json.dumps({{"args": sys.argv[1:], "stdin": sys.stdin.read()}}) + "\\n")
if os.environ.get("FAKE_GH_FAIL"):
    print("HTTP 401: Bad credentials", file=sys.stderr)
    sys.exit(1)
if sys.argv[1:3] == ["issue", "list"]:
    print(os.environ.get("FAKE_GH_OPEN", "[]"))
"""


@pytest.fixture
def app() -> Iterator[tuple[str, dict[str, Any]]]:
    """A stub app whose health answer each test sets."""
    health: dict[str, Any] = dict(OK)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = json.dumps(health).encode() if self.path == "/api/v1/health" else b"{}"
            self.send_response(200 if self.path == "/api/v1/health" else 404)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}", health
    server.shutdown()
    server.server_close()


def _run(
    tmp_path: Path, url: str, *extra: str, **env: str
) -> tuple[subprocess.CompletedProcess[str], list[Any]]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    gh = bin_dir / "gh"
    gh.write_text(FAKE_GH.format(python=sys.executable), encoding="utf-8")
    gh.chmod(0o755)
    log = tmp_path / "gh.log"
    environment = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "FAKE_GH_LOG": str(log),
        **env,
    }
    script = [sys.executable, str(ROOT / "scripts" / "watchdog.py")]
    done = subprocess.run(  # noqa: S603 - this repository's own script
        [*script, "--url", url, "--attempts", "1", *(extra or ("--repo", REPO))],
        env=environment,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    return done, calls


def test_the_script_opens_an_issue_for_stale_data(
    tmp_path: Path, app: tuple[str, dict[str, Any]]
) -> None:
    url, health = app
    health.update(STALE)

    done, calls = _run(tmp_path, url)

    assert done.returncode == 1, done.stderr
    assert "::error title=adspend watchdog::the data is stale" in done.stdout
    assert [call["args"][:2] for call in calls] == [
        ["issue", "list"],
        ["label", "create"],
        ["label", "create"],
        ["issue", "create"],
    ]
    assert "daily-run-failed.md" in calls[-1]["stdin"]


def test_the_script_closes_the_issue_when_healthy(
    tmp_path: Path, app: tuple[str, dict[str, Any]]
) -> None:
    url, _ = app

    done, calls = _run(tmp_path, url, FAKE_GH_OPEN='[{"number": 12}]')

    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "ok: version 0.7.0, data through 2026-12-10"
    assert [call["args"][:3] for call in calls] == [
        ["issue", "list", "--repo"],
        ["issue", "close", "12"],
    ]


def test_when_gh_fails_the_watchdog_fails_and_says_what_it_found(
    tmp_path: Path, app: tuple[str, dict[str, Any]]
) -> None:
    url, health = app
    health.update(STALE)

    done, _ = _run(tmp_path, url, FAKE_GH_FAIL="1")

    assert done.returncode == 2
    assert "gh issue list failed with 1: HTTP 401: Bad credentials" in done.stdout
    assert "What it found: the data is stale" in done.stdout


@pytest.mark.parametrize(
    ("health", "code", "output"),
    [
        (OK, 0, "ok: version 0.7.0, data through 2026-12-10"),
        (STALE, 1, "PROBLEM: the data is stale: the app has pacing through 2026-12-09"),
    ],
)
def test_check_only_says_what_the_app_answers_and_leaves_the_issue_be(
    tmp_path: Path,
    app: tuple[str, dict[str, Any]],
    health: dict[str, Any],
    code: int,
    output: str,
) -> None:
    url, answer = app
    answer.update(health)

    done, calls = _run(tmp_path, url, "--check-only")

    assert done.returncode == code, done.stderr
    assert done.stdout.startswith(output)
    assert calls == []


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("http://adspend.example.com", "is not the app's https:// address"),
        ("https://adspend.example.com/api", "is not the app's https:// address"),
    ],
)
def test_the_script_wants_the_apps_https_address(tmp_path: Path, url: str, message: str) -> None:
    done, calls = _run(tmp_path, url)

    assert done.returncode == 2
    assert message in done.stderr
    assert calls == []
