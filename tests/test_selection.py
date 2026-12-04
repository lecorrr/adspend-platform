"""Which tests need what: in CI the app's tests must have their database, but only when they are
selected, so a job that runs other tests alone needs none."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).parents[1]


def _collect(*marks: str) -> subprocess.CompletedProcess[str]:
    """Collects the suite in a new pytest, in CI and without the app's database."""
    env = {k: v for k, v in os.environ.items() if k != "ADSPEND_TEST_DATABASE_URL"}
    return subprocess.run(  # noqa: S603  # this interpreter, running pytest on this repository
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", *marks],
        cwd=REPO,
        env={**env, "CI": "true"},
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )


def test_the_erpnext_tests_alone_need_no_app_database() -> None:
    collected = _collect("-m", "erpnext")

    assert collected.returncode == 0, collected.stdout + collected.stderr
    assert all("[erpnext]" in line for line in collected.stdout.splitlines() if "::" in line)


@pytest.mark.parametrize("marks", [(), ("-m", "not live and not erpnext")])
def test_in_ci_the_apps_tests_without_their_database_stop_the_run(marks: tuple[str, ...]) -> None:
    collected = _collect(*marks)

    assert collected.returncode == pytest.ExitCode.USAGE_ERROR
    assert "ADSPEND_TEST_DATABASE_URL is not set; the app's tests need it" in collected.stderr
