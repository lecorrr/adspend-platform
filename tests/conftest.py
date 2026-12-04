import os
import socket
import threading
import time
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import pytest

from adspend import loading, transform
from adspend.connectors.erpnext import ErpNext, ErpNextConfig, ErpNextInvoices
from adspend.connectors.erpnext_setup import new_key, set_up
from adspend.connectors.http import Http, RetryPolicy
from adspend.core.models import Client, Run
from adspend.fakeads import Failures, create_app
from adspend.settings import Settings
from adspend.synthetic import SyntheticAds
from tests.erpnext_sites import Site, fake_site, real_site
from tests.support import (
    AS_OF,
    BILLING_USER,
    EVAL_ACCOUNTS,
    EVAL_AS_OF,
    ROOT,
    SYNTHETIC_BUDGETS,
    Clock,
    Sleeps,
    load_clients,
)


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
def eval_warehouse(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The eval warehouse as `make eval-data` builds it, through the real dbt models: the eval
    clients' synthetic data as of 4 December 2026. Built once; every reader opens it read-only."""
    settings = Settings(
        _env_file=None,
        warehouse="duckdb",
        data_dir=tmp_path_factory.mktemp("eval") / "data",
        accounts_file=EVAL_ACCOUNTS,
        budgets_file=SYNTHETIC_BUDGETS,
        transform_dir=ROOT / "transform",
    )
    run = Run.start()
    clients = loading.clients(settings)
    landed = loading.land_synthetic(settings, run, clients, EVAL_AS_OF, 126, seed=42)
    assert not landed.accounts.failed
    assert loading.land_clients(settings, run, clients).error is None
    assert loading.land_budgets(settings, run, loading.budgets(settings)).error is None
    built = transform.run(transform.build_command(settings, EVAL_AS_OF), settings)
    assert built == 0, "dbt could not build the eval warehouse; its output is above"
    return settings.data_dir / "analytics.duckdb"


@dataclass
class McpServer:
    """The warehouse's MCP server on a local port, and the Authorization header of each request
    it was sent, so a test can see what a caller proved."""

    url: str
    authorizations: list[str] = field(default_factory=list)


@pytest.fixture(scope="session")
def warehouse_mcp(eval_warehouse: Path) -> Iterator[McpServer]:
    """The eval warehouse's tools on a free local port, stateless and with JSON answers, as
    `adspend mcp --http` serves them; its URL ends in /mcp. Served by uvicorn in a thread."""
    import uvicorn
    from starlette.types import Receive, Scope, Send

    from adspend.storage.duckdb_warehouse import DuckDBWarehouse
    from adspend.warehouse_tools import build_server

    tools = build_server(DuckDBWarehouse(eval_warehouse)).streamable_http_app(
        stateless_http=True, json_response=True, host="127.0.0.1"
    )
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    served = McpServer(f"http://127.0.0.1:{port}/mcp")

    async def recording(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            headers = dict(scope["headers"])
            served.authorizations.append(headers.get(b"authorization", b"").decode())
        await tools(scope, receive, send)

    server = uvicorn.Server(
        uvicorn.Config(recording, host="127.0.0.1", port=port, log_level="warning", lifespan="on")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        if time.monotonic() > deadline or not thread.is_alive():
            pytest.fail("the MCP server did not start")
        time.sleep(0.05)
    yield served
    server.should_exit = True
    thread.join(timeout=10)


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
