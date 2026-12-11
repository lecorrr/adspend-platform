"""The morning check from outside Google Cloud, which keeps one incident issue on GitHub.

It reads the app's /api/v1/health. An app that does not answer, or answers that yesterday's data
is not in yet, opens an issue labelled `incident` and `watchdog`, or comments on the open one,
and exits 1: the workflow fails and GitHub e-mails its owner. A healthy answer closes the open
issue. Retries cover a cold start; issues go through the GitHub CLI, `gh`, with GH_TOKEN.

    python3 scripts/watchdog.py --url https://adspend-web-....run.app --repo OWNER/NAME
    python3 scripts/watchdog.py --url https://adspend-web-....run.app --check-only

Exit codes: 0 healthy, 1 a problem was found (and reported, without --check-only), 2 the
watchdog itself failed.
Standard library only, Python 3.12 or later, so it runs on the runner's own Python.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

HEALTH_PATH = "/api/v1/health"
APP_DOWN = "app-down"
DAILY_RUN_FAILED = "daily-run-failed"
BILLING_BLOCKED = "billing-blocked"
LABELS = {
    "incident": ("B60205", "Something is broken for the people who use it"),
    "watchdog": ("5319E7", "Opened and closed by the morning watchdog"),
}
KYIV = ZoneInfo("Europe/Kyiv")
# HTTPS anywhere; plain HTTP only to this machine, for the tests.
_APP_URL = re.compile(r"https://[A-Za-z0-9.-]+(:\d+)?|http://(127\.0\.0\.1|localhost)(:\d+)?")
_VERSION = re.compile(r"[0-9A-Za-z.+-]{1,40}")
_OPEN_WATCHDOG_ISSUE = (
    "--label",
    "watchdog",
    "--state",
    "open",
    "--json",
    "number",
    "--limit",
    "1",
)
_FETCH_TIMEOUT_S = 30
_GH_TIMEOUT_S = 60


class WatchdogError(Exception):
    """The watchdog could not do its own job: `gh` failed or answered something unexpected."""


@dataclass(frozen=True)
class Answer:
    status: int
    body: bytes


@dataclass(frozen=True)
class Verdict:
    healthy: bool
    # One line, for the issue's title and the workflow's annotation.
    summary: str
    # The runbook to start from, for a problem.
    runbook: str = ""


type Fetch = Callable[[str], Answer]
type Run = Callable[[Sequence[str], str], str]


def fetch(url: str) -> Answer:
    """GET the URL. An HTTP error is an answer too; a network failure raises OSError."""
    request = urllib.request.Request(url, headers={"User-Agent": "adspend-watchdog"})  # noqa: S310
    try:
        with urllib.request.urlopen(request, timeout=_FETCH_TIMEOUT_S) as response:  # noqa: S310
            return Answer(response.status, response.read())
    except urllib.error.HTTPError as e:
        return Answer(e.code, e.read())


def check(
    app_url: str,
    get: Fetch = fetch,
    sleep: Callable[[float], None] = time.sleep,
    attempts: int = 3,
    wait_s: float = 60.0,
) -> Verdict:
    """What the app's health says. A network failure or a 5xx is tried again, `wait_s` apart:
    Cloud Run may be starting an instance."""
    url = app_url + HEALTH_PATH
    problem = ""
    for attempt in range(1, attempts + 1):
        if attempt > 1:
            sleep(wait_s)
        try:
            answer = get(url)
        except OSError as e:
            reason = e.reason if isinstance(e, urllib.error.URLError) else e
            problem = f"the app did not answer ({reason})"
            continue
        if answer.status >= 500:
            problem = f"the app answered HTTP {answer.status}"
            continue
        return read_health(answer)
    tries = "once" if attempts == 1 else f"{attempts} times"
    return Verdict(False, f"{problem}, {tries}", APP_DOWN)


def read_health(answer: Answer) -> Verdict:
    """The verdict on one answer of the app's. Nothing from it reaches the issue unchecked."""
    if answer.status != 200:
        return Verdict(False, f"the app answered HTTP {answer.status} at {HEALTH_PATH}", APP_DOWN)
    try:
        health = json.loads(answer.body)
        status = health["status"]
        through = None if health["data_through"] is None else _day(health["data_through"])
        expected = _day(health["expected_through"])
        version = health["version"]
        if status not in ("ok", "stale") or not _VERSION.fullmatch(version):
            raise ValueError(f"status {status!r}, version {version!r}")
    except (ValueError, TypeError, KeyError):
        return Verdict(False, "the app's health answer is not what it should be", APP_DOWN)
    if status == "ok":
        return Verdict(True, f"version {version}, data through {through}")
    newest = "no pacing at all" if through is None else f"pacing through {through}"
    return Verdict(
        False, f"the data is stale: the app has {newest}, and {expected} is due", DAILY_RUN_FAILED
    )


def _day(value: object) -> date:
    if not isinstance(value, str):
        raise TypeError(f"not a day: {value!r}")
    return date.fromisoformat(value)


class Issues:
    """The watchdog's incident issue, through `gh`; `run` takes the arguments and the input."""

    def __init__(self, repo: str, run: Run) -> None:
        self.repo = repo
        self.run = run

    def find_open(self) -> int | None:
        listed = self.run(["issue", "list", "--repo", self.repo, *_OPEN_WATCHDOG_ISSUE], "")
        try:
            issues = json.loads(listed)
            return int(issues[0]["number"]) if issues else None
        except (ValueError, TypeError, KeyError, IndexError) as e:
            raise WatchdogError(f"gh issue list answered something unexpected: {listed!r}") from e

    def create(self, title: str, body: str) -> None:
        for name, (color, description) in LABELS.items():
            label = ["label", "create", name, "--repo", self.repo, "--color", color]
            self.run([*label, "--description", description, "--force"], "")
        labels = [part for name in LABELS for part in ("--label", name)]
        self.run(
            ["issue", "create", "--repo", self.repo, "--title", title, "--body-file", "-", *labels],
            body,
        )

    def comment(self, number: int, body: str) -> None:
        self.run(["issue", "comment", str(number), "--repo", self.repo, "--body-file", "-"], body)

    def close(self, number: int, comment: str) -> None:
        close = ["issue", "close", str(number), "--repo", self.repo, "--reason", "completed"]
        self.run([*close, "--comment", comment], "")


def run_gh(arguments: Sequence[str], stdin: str) -> str:
    command = " ".join(arguments[:2])
    try:
        done = subprocess.run(  # noqa: S603 - a fixed program; the arguments are ours
            ["gh", *arguments],  # noqa: S607 - gh from PATH, as the runner provides it
            input=stdin,
            capture_output=True,
            text=True,
            timeout=_GH_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise WatchdogError(f"gh {command} could not run: {e}") from e
    if done.returncode != 0:
        raise WatchdogError(f"gh {command} failed with {done.returncode}: {done.stderr.strip()}")
    return done.stdout


@dataclass(frozen=True)
class Links:
    """Where the issue points: the runbooks on the default branch, and this workflow run."""

    repo: str
    server: str = "https://github.com"
    run_url: str = ""

    def runbook(self, name: str) -> str:
        return f"{self.server}/{self.repo}/blob/main/docs/runbooks/{name}.md"

    def body(self, verdict: Verdict, now: datetime) -> str:
        lines = [
            f"The watchdog found a problem at {when(now)}: {verdict.summary}.",
            "",
            f"Start with [{verdict.runbook}]({self.runbook(verdict.runbook)}). If Google Cloud "
            f"answers that billing is not enabled, see [{BILLING_BLOCKED}]"
            f"({self.runbook(BILLING_BLOCKED)}).",
            "",
            "The watchdog comments here every morning while this lasts, and closes the issue on "
            "the first healthy morning.",
        ]
        if self.run_url:
            lines += ["", f"[This check's run]({self.run_url})"]
        return "\n".join(lines)


def report(verdict: Verdict, issues: Issues, links: Links, now: datetime) -> int:
    """Brings the issue in line with the verdict, and returns the exit code for it."""
    number = issues.find_open()
    if verdict.healthy:
        if number is not None:
            issues.close(number, f"Healthy again at {when(now)}: {verdict.summary}.")
        print(f"ok: {verdict.summary}")
        return 0
    body = links.body(verdict, now)
    if number is None:
        issues.create(f"Watchdog: {verdict.summary}", body)
    else:
        issues.comment(number, body)
    print(f"::error title=adspend watchdog::{verdict.summary}")
    return 1


def when(now: datetime) -> str:
    return f"{now:%Y-%m-%d %H:%M} UTC ({now.astimezone(KYIV):%H:%M} in Kyiv)"


def _app_url(value: str) -> str:
    url = value.rstrip("/")
    if not _APP_URL.fullmatch(url):
        raise argparse.ArgumentTypeError(f"{value!r} is not the app's https:// address")
    return url


def _repo(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", value):
        raise argparse.ArgumentTypeError(f"{value!r} is not OWNER/NAME")
    return value


def _seconds(value: str) -> float:
    seconds = float(value)
    if not 0 <= seconds <= 300:
        raise argparse.ArgumentTypeError(f"{value} is not 0 to 300 seconds")
    return seconds


def _run_url() -> str:
    server = os.environ.get("GITHUB_SERVER_URL", "")
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    run = os.environ.get("GITHUB_RUN_ID", "")
    return f"{server}/{repo}/actions/runs/{run}" if server and repo and run else ""


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check the app and keep its incident issue.")
    parser.add_argument("--url", type=_app_url, required=True, help="the app's address")
    parser.add_argument(
        "--repo", type=_repo, default=os.environ.get("GITHUB_REPOSITORY"), help="OWNER/NAME"
    )
    parser.add_argument("--attempts", type=int, choices=range(1, 6), default=3)
    parser.add_argument("--wait", type=_seconds, default=60.0, help="seconds between attempts")
    parser.add_argument(
        "--check-only", action="store_true", help="say what the app answers; leave the issue be"
    )
    args = parser.parse_args(argv)
    verdict = check(args.url, attempts=args.attempts, wait_s=args.wait)
    if args.check_only:
        print(f"{'ok' if verdict.healthy else 'PROBLEM'}: {verdict.summary}")
        return 0 if verdict.healthy else 1
    if not args.repo:
        parser.error("--repo is needed outside GitHub Actions")
    links = Links(args.repo, os.environ.get("GITHUB_SERVER_URL", "https://github.com"), _run_url())
    try:
        return report(verdict, Issues(args.repo, run_gh), links, datetime.now(UTC))
    except WatchdogError as e:
        print(f"::error title=adspend watchdog::{e}")
        print(f"What it found: {verdict.summary}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
