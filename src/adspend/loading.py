"""The steps of a run, wired from the settings: where the clients and budgets come from, landing
the accounts' campaign days, the exchange rates, the budgets and synthetic data, and sending the
day's pacing to the app. Each returns its report; printing it is the caller's job."""

import logging
from collections.abc import Awaitable, Callable, Sequence
from contextlib import closing
from dataclasses import dataclass
from datetime import date

import anyio
import httpx

from adspend import wiring
from adspend.connectors.app import AppApi, PacingReceipt
from adspend.connectors.nbu import NbuRates
from adspend.core.accounts import all_accounts
from adspend.core.dates import DateWindow, trailing_window
from adspend.core.errors import ConfigError, ConnectorError, DataError, StorageError
from adspend.core.models import AdAccount, Budget, Client, Run
from adspend.core.ports import LandingSink, RawArchive
from adspend.ingest import (
    BudgetsResult,
    FxResult,
    IngestReport,
    WindowFor,
    ingest_accounts,
    ingest_budgets,
    ingest_fx,
)
from adspend.settings import Settings
from adspend.wiring import HttpClientFor

log = logging.getLogger(__name__)

# Rates are kept for these on top of the accounts' own currencies, for reporting.
REPORTING_CURRENCIES = frozenset({"UAH", "USD", "EUR"})
FAKEADS_EXTRA = "the fake platforms need their extra: uv sync --extra fakeads"


@dataclass(frozen=True, slots=True)
class Landed:
    """What one landing step did: the accounts' report and the exchange rates' result."""

    accounts: IngestReport
    fx: FxResult


@dataclass(frozen=True, slots=True)
class Published:
    """What became of a day's pacing sent to the app."""

    through_day: date
    rows: int = 0
    receipt: PacingReceipt | None = None
    error: str | None = None


def clients(settings: Settings) -> tuple[Client, ...]:
    """The clients and their ad accounts: from the app when ADSPEND_APP__URL is set, otherwise
    from the accounts file."""
    if not settings.app.url:
        return wiring.clients_from_file(settings)
    return _from_app(settings, lambda api: api.clients())


def budgets(settings: Settings) -> tuple[Budget, ...]:
    """The budgets: from the app when ADSPEND_APP__URL is set, otherwise from the budgets file."""
    if not settings.app.url:
        return wiring.budgets_from_file(settings)
    return _from_app(settings, lambda api: api.budgets())


def publish_pacing(settings: Settings, through_day: date) -> Published:
    """Reads the pacing the models just built and sends it to the app for that day.

    The table has to be through that very day: anything else means the build did not refresh it,
    and the app would be told about the wrong day.
    """
    try:
        with closing(wiring.reports(settings)) as reports:
            rows = reports.pacing()
        others = sorted({str(row.through_day) for row in rows if row.through_day != through_day})
        if others:
            stale = f"client_pacing is through {', '.join(others)}, not {through_day}"
            return Published(through_day, error=stale)
        receipt = _from_app(settings, lambda api: api.publish_pacing(through_day, rows))
    except (ConnectorError, DataError, StorageError) as e:
        log.error("pacing through %s was not sent: %s", through_day, e)
        return Published(through_day, error=str(e))
    return Published(through_day, rows=len(rows), receipt=receipt)


def _from_app[T](settings: Settings, call: Callable[[AppApi], Awaitable[T]]) -> T:
    async def go() -> T:
        async with wiring.http_client(settings) as client:
            return await call(wiring.app_api(settings, wiring.http(settings, client)))

    return anyio.run(go)


def currencies(clients: tuple[Client, ...]) -> frozenset[str]:
    return frozenset(a.currency for a in all_accounts(clients)) | REPORTING_CURRENCIES


def load_accounts(
    settings: Settings,
    run: Run,
    accounts: Sequence[AdAccount],
    window_for: WindowFor,
    http_client: HttpClientFor,
) -> IngestReport:
    async def go(sink: LandingSink, archive: RawArchive) -> IngestReport:
        async with http_client(settings) as client:
            sources = wiring.build_sources(
                settings, wiring.http(settings, client), {a.platform for a in accounts}
            )
            return await ingest_accounts(
                run,
                accounts,
                sources,
                archive,
                sink,
                window_for,
                concurrency=settings.concurrency,
            )

    with closing(wiring.landing(settings)) as sink:
        return anyio.run(go, sink, wiring.archive(settings))


def load_fx(
    settings: Settings,
    run: Run,
    window: DateWindow,
    wanted: frozenset[str],
    http_client: HttpClientFor,
) -> FxResult:
    async def go(sink: LandingSink, archive: RawArchive) -> FxResult:
        async with http_client(settings) as client:
            source = NbuRates(settings.nbu_config(), wiring.http(settings, client))
            return await ingest_fx(run, source, archive, sink, window, wanted)

    with closing(wiring.landing(settings)) as sink:
        return anyio.run(go, sink, wiring.archive(settings))


def land_budgets(settings: Settings, run: Run, budgets: Sequence[Budget]) -> BudgetsResult:
    with closing(wiring.landing(settings)) as sink:
        return ingest_budgets(run, budgets, sink)


def land_synthetic(
    settings: Settings, run: Run, clients: tuple[Client, ...], as_of: date, days: int, seed: int
) -> Landed:
    """Every account's synthetic results and the exchange rates, from the fake platforms run in
    process: no server and no credentials."""
    try:
        from adspend.fakeads import create_app
        from adspend.synthetic import SyntheticAds
    except ImportError as e:
        raise ConfigError(FAKEADS_EXTRA) from e
    window = trailing_window(as_of, days)
    app = create_app(SyntheticAds(clients, seed=seed), as_of=lambda: as_of)
    fake = settings.model_copy(update={"mode": "synthetic", "fake_ads_url": "http://fake-ads"})

    def in_process(settings: Settings) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), timeout=settings.http_timeout_s
        )

    report = load_accounts(fake, run, all_accounts(clients), lambda _: window, in_process)
    rates = load_fx(fake, run, window, currencies(clients), in_process)
    return Landed(report, rates)
