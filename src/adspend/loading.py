"""Landing runs wired from the settings: the accounts' campaign days, the exchange rates, the
budgets, and synthetic data from the fake platforms run in process. Each returns its report;
printing it is the caller's job."""

from collections.abc import Sequence
from contextlib import closing
from dataclasses import dataclass
from datetime import date

import anyio
import httpx

from adspend import wiring
from adspend.connectors.nbu import NbuRates
from adspend.core.accounts import all_accounts
from adspend.core.dates import DateWindow, trailing_window
from adspend.core.errors import ConfigError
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

# Rates are kept for these on top of the accounts' own currencies, for reporting.
REPORTING_CURRENCIES = frozenset({"UAH", "USD", "EUR"})
FAKEADS_EXTRA = "the fake platforms need their extra: uv sync --extra fakeads"


@dataclass(frozen=True, slots=True)
class Landed:
    """What one landing step did: the accounts' report and the exchange rates' result."""

    accounts: IngestReport
    fx: FxResult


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
