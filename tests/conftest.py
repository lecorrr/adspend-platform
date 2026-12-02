import os
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest

from adspend.connectors.http import Http, RetryPolicy
from adspend.core.models import Client
from adspend.fakeads import Failures, create_app
from adspend.synthetic import SyntheticAds
from tests.support import AS_OF, Clock, Sleeps, load_clients


@pytest.fixture(autouse=True)
def _isolated(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Each test sees only the settings it sets: no ADSPEND_ variables and no .env from the repo."""
    if request.node.get_closest_marker("live"):
        return
    for name in list(os.environ):
        if name.startswith("ADSPEND_"):
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)


@pytest.fixture(scope="session")
def clients() -> tuple[Client, ...]:
    return load_clients()


@pytest.fixture(scope="session")
def ads(clients: tuple[Client, ...]) -> SyntheticAds:
    return SyntheticAds(clients, seed=42)


@pytest.fixture
def failures() -> Failures:
    return Failures()


@pytest.fixture
def sleeps() -> Sleeps:
    return Sleeps()


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def seen() -> list[httpx.Request]:
    """Every request sent through the `http` fixture, in order."""
    return []


@pytest.fixture
async def http(
    ads: SyntheticAds,
    failures: Failures,
    sleeps: Sleeps,
    clock: Clock,
    seen: list[httpx.Request],
) -> AsyncIterator[Http]:
    """The connectors' Http, wired to the fake platforms in process; it never really sleeps."""
    app = create_app(ads, as_of=lambda: AS_OF, failures=failures)

    async def record(request: httpx.Request) -> None:
        seen.append(request)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), event_hooks={"request": [record]}
    ) as client:
        yield Http(
            client, retry=RetryPolicy(attempts=3), sleep=sleeps, jitter=lambda: 1.0, now=clock
        )
