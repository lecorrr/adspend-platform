import os
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest

from adspend.connectors.erpnext import ErpNext, ErpNextConfig, ErpNextInvoices
from adspend.connectors.erpnext_setup import new_key, set_up
from adspend.connectors.http import Http, RetryPolicy
from adspend.core.models import Client
from adspend.fakeads import Failures, create_app
from adspend.synthetic import SyntheticAds
from tests.erpnext_sites import Site, fake_site, real_site
from tests.support import AS_OF, BILLING_USER, Clock, Sleeps, load_clients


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


@pytest.fixture(params=["fake", pytest.param("erpnext", marks=pytest.mark.erpnext)])
def site(request: pytest.FixtureRequest) -> Site:
    """The fake ERPNext, and a real one under `-m erpnext`; tests that need a fault only the
    fake can stage use fake_site() instead."""
    if request.param == "fake":
        return fake_site()
    real = real_site()
    if real is None:
        names = "ADSPEND_TEST_ERPNEXT_URL, _COMPANY, _ADMIN_API_KEY and _ADMIN_API_SECRET"
        if os.environ.get("CI"):
            pytest.fail(f"{names} are not set in the pipeline")
        pytest.skip(f"set {names} to run against a real ERPNext")
    return real


@pytest.fixture
async def admin(site: Site, sleeps: Sleeps) -> AsyncIterator[ErpNext]:
    """The site as its administrator."""
    async with site.client() as client:
        http = Http(client, retry=RetryPolicy(attempts=3), sleep=sleeps, jitter=lambda: 1.0)
        yield ErpNext(ErpNextConfig(site.url, *site.admin_key), http)


@pytest.fixture
async def billing_key(site: Site, admin: ErpNext) -> tuple[str, str]:
    """The site set up for billing, and a fresh key of its billing user."""
    await set_up(admin, site.company, BILLING_USER)
    return await new_key(admin, BILLING_USER)


@pytest.fixture
async def book(
    site: Site, billing_key: tuple[str, str], sleeps: Sleeps
) -> AsyncIterator[ErpNextInvoices]:
    """The site as the billing user sees it."""
    async with site.client() as client:
        http = Http(client, retry=RetryPolicy(attempts=3), sleep=sleeps, jitter=lambda: 1.0)
        yield ErpNextInvoices(ErpNext(ErpNextConfig(site.url, *billing_key), http))
