from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import anyio
import pytest

from adspend.connectors.google_ads import GoogleAdsConfig, GoogleAdsSource
from adspend.connectors.http import Http
from adspend.connectors.meta import MetaConfig, MetaSource
from adspend.connectors.nbu import NbuConfig, NbuRates
from adspend.connectors.tiktok import TikTokConfig, TikTokSource
from adspend.core.accounts import all_accounts
from adspend.core.dates import DateWindow, trailing_window
from adspend.core.errors import AuthError, ConfigError, StorageError
from adspend.core.models import (
    AccountInfo,
    AdAccount,
    Budget,
    CampaignDay,
    Client,
    Fetch,
    FxRate,
    LandedTotal,
    RawPage,
    Run,
)
from adspend.core.platforms import Platform
from adspend.core.ports import CampaignSource
from adspend.ingest import (
    ingest_accounts,
    ingest_budgets,
    ingest_clients,
    ingest_fx,
    lookback_windows,
    trailing_windows,
)
from adspend.storage.duckdb_landing import DuckDBLanding
from adspend.storage.raw_archive import LocalRawArchive
from adspend.synthetic import SyntheticAds
from tests.support import AS_OF, FAKE_URL, NOW, make_account, make_day, to_cents

RUN = Run(id="20261202T093000Z-00000001", started_at=NOW)
WEEK = trailing_window(AS_OF, 7)


def _page(name: str) -> RawPage:
    return RawPage("GET", f"/{name}", {}, 200, NOW, {"name": name})


@dataclass
class StubSource:
    """A platform with canned answers per account id."""

    platform: Platform = Platform.META
    rows: dict[str, list[CampaignDay]] = field(default_factory=dict)
    errors: dict[str, Exception] = field(default_factory=dict)
    currency: str = "USD"
    in_flight: int = 0
    most_in_flight: int = 0

    async def account_info(self, account: AdAccount) -> AccountInfo:
        if account.account_id in self.errors:
            raise self.errors[account.account_id]
        return AccountInfo(currency=self.currency, timezone=None, name=None)

    async def campaign_days(self, account: AdAccount, window: DateWindow) -> Fetch:
        self.in_flight += 1
        self.most_in_flight = max(self.most_in_flight, self.in_flight)
        await anyio.sleep(0.01)
        self.in_flight -= 1
        rows = self.rows.get(account.account_id, [])
        return Fetch(rows=tuple(rows), pages=(_page(account.account_id),))


@dataclass
class MemoryArchive:
    written: list[tuple[str, DateWindow, int]] = field(default_factory=list)

    def write(self, run: Run, name: str, window: DateWindow, pages: Sequence[RawPage]) -> str:
        self.written.append((name, window, len(pages)))
        return f"memory://{name}"


@dataclass
class MemorySink:
    windows: dict[str, list[CampaignDay]] = field(default_factory=dict)
    rates: list[FxRate] = field(default_factory=list)
    budgets: list[Budget] = field(default_factory=list)
    clients: list[Client] = field(default_factory=list)

    def replace_window(
        self, run: Run, account: AdAccount, window: DateWindow, rows: Sequence[CampaignDay]
    ) -> int:
        self.windows[str(account)] = list(rows)
        return len(rows)

    def replace_fx(self, run: Run, window: DateWindow, rates: Sequence[FxRate]) -> int:
        self.rates = list(rates)
        return len(rates)

    def replace_budgets(self, run: Run, budgets: Sequence[Budget]) -> int:
        self.budgets = list(budgets)
        return len(budgets)

    def replace_clients(self, run: Run, clients: Sequence[Client]) -> int:
        self.clients = list(clients)
        return len(clients)

    def totals(self) -> list[LandedTotal]:
        return []

    def close(self) -> None:
        pass


def _accounts(*ids: str) -> list[AdAccount]:
    return [make_account(account_id=account_id) for account_id in ids]


async def test_each_account_is_fetched_archived_and_loaded() -> None:
    accounts = _accounts("1", "2")
    source = StubSource(rows={a.account_id: [make_day(a)] for a in accounts})
    archive, sink = MemoryArchive(), MemorySink()

    report = await ingest_accounts(
        RUN, accounts, {Platform.META: source}, archive, sink, lambda _: WEEK
    )

    assert [(str(r.account), r.rows, r.archive, r.error) for r in report.results] == [
        ("meta:1", 1, "memory://meta/1", None),
        ("meta:2", 1, "memory://meta/2", None),
    ]
    assert report.failed == ()
    assert sorted(sink.windows) == ["meta:1", "meta:2"]


async def test_a_failing_account_does_not_stop_the_others() -> None:
    accounts = _accounts("1", "2", "3")
    source = StubSource(
        rows={a.account_id: [make_day(a)] for a in accounts},
        errors={"2": AuthError("meta", "code 190: token expired")},
    )
    sink = MemorySink()

    report = await ingest_accounts(
        RUN, accounts, {Platform.META: source}, MemoryArchive(), sink, lambda _: WEEK
    )

    assert [r.ok for r in report.results] == [True, False, True]
    (failed,) = report.failed
    assert failed.error == "meta: code 190: token expired"
    assert sorted(sink.windows) == ["meta:1", "meta:3"]


async def test_a_currency_the_platform_disagrees_with_loads_nothing() -> None:
    (account,) = _accounts("1")
    source = StubSource(rows={"1": [make_day(account)]}, currency="EUR")
    archive, sink = MemoryArchive(), MemorySink()

    report = await ingest_accounts(
        RUN, [account], {Platform.META: source}, archive, sink, lambda _: WEEK
    )

    assert "reports currency EUR, the configuration says USD" in (report.results[0].error or "")
    assert archive.written == []
    assert sink.windows == {}


async def test_a_refused_batch_is_archived_but_not_loaded() -> None:
    (account,) = _accounts("1")
    outside = make_day(account, day=WEEK.start - timedelta(days=1))
    archive, sink = MemoryArchive(), MemorySink()

    report = await ingest_accounts(
        RUN,
        [account],
        {Platform.META: StubSource(rows={"1": [make_day(account), outside]})},
        archive,
        sink,
        lambda _: WEEK,
    )

    assert "outside the requested window" in (report.results[0].error or "")
    assert archive.written == [("meta/1", WEEK, 1)]
    assert sink.windows == {}


@dataclass
class RefusingSink(MemorySink):
    refuse: str = ""

    def replace_window(
        self, run: Run, account: AdAccount, window: DateWindow, rows: Sequence[CampaignDay]
    ) -> int:
        if account.account_id == self.refuse:
            raise StorageError("BigQuery: replacing meta:2 failed: 503 Service Unavailable")
        return super().replace_window(run, account, window, rows)


async def test_a_warehouse_failure_fails_only_that_account() -> None:
    accounts = _accounts("1", "2", "3")
    source = StubSource(rows={a.account_id: [make_day(a)] for a in accounts})
    sink = RefusingSink(refuse="2")

    report = await ingest_accounts(
        RUN, accounts, {Platform.META: source}, MemoryArchive(), sink, lambda _: WEEK
    )

    assert [r.ok for r in report.results] == [True, False, True]
    assert "503 Service Unavailable" in (report.failed[0].error or "")
    assert sorted(sink.windows) == ["meta:1", "meta:3"]


async def test_a_platform_without_a_connector_stops_the_run_before_any_call() -> None:
    accounts = [*_accounts("1"), make_account(Platform.TIKTOK, account_id="7")]
    source = StubSource()

    with pytest.raises(ConfigError, match="no connector for tiktok"):
        await ingest_accounts(
            RUN, accounts, {Platform.META: source}, MemoryArchive(), MemorySink(), lambda _: WEEK
        )
    assert source.most_in_flight == 0


async def test_a_bug_is_not_reported_as_an_account_failure() -> None:
    accounts = _accounts("1")
    source = StubSource(errors={"1": RuntimeError("a bug")})

    with pytest.raises(BaseExceptionGroup) as raised:
        await ingest_accounts(
            RUN, accounts, {Platform.META: source}, MemoryArchive(), MemorySink(), lambda _: WEEK
        )
    assert raised.group_contains(RuntimeError, match="a bug")


async def test_no_more_accounts_run_at_once_than_allowed() -> None:
    accounts = _accounts(*(str(n) for n in range(10)))
    source = StubSource()

    report = await ingest_accounts(
        RUN,
        accounts,
        {Platform.META: source},
        MemoryArchive(),
        MemorySink(),
        lambda _: WEEK,
        concurrency=3,
    )

    assert len(report.results) == 10
    assert source.most_in_flight == 3


def test_windows_follow_each_accounts_lookback_and_time_zone() -> None:
    late = Run(id="x", started_at=NOW.replace(hour=23, minute=30))
    kyiv = make_account(Platform.GOOGLE_ADS, timezone="Europe/Kyiv", lookback_days=30)
    los_angeles = make_account(timezone="America/Los_Angeles", lookback_days=7)

    by_lookback = lookback_windows(late)
    fixed = trailing_windows(late, 3)

    assert by_lookback(kyiv) == trailing_window(AS_OF + timedelta(days=1), 30)
    assert by_lookback(los_angeles) == trailing_window(AS_OF, 7)
    assert fixed(kyiv) == trailing_window(AS_OF + timedelta(days=1), 3)


@dataclass
class StubRates:
    error: Exception | None = None

    async def rates(
        self, window: DateWindow, currencies: frozenset[str]
    ) -> tuple[tuple[FxRate, ...], tuple[RawPage, ...]]:
        if self.error:
            raise self.error
        rates = tuple(FxRate(day, "USD", Decimal("41.5")) for day in window.each_day())
        return rates, (_page("nbu"),)


async def test_exchange_rates_are_archived_and_loaded() -> None:
    archive, sink = MemoryArchive(), MemorySink()

    result = await ingest_fx(RUN, StubRates(), archive, sink, WEEK, frozenset({"USD"}))

    assert (result.rows, result.archive, result.error) == (7, "memory://nbu", None)
    assert archive.written == [("nbu", WEEK, 1)]
    assert len(sink.rates) == 7


async def test_a_failed_rate_fetch_is_reported() -> None:
    error = AuthError("nbu", "HTTP 403")
    sink = MemorySink()

    result = await ingest_fx(RUN, StubRates(error), MemoryArchive(), sink, WEEK, frozenset({"USD"}))

    assert result.error == "nbu: HTTP 403"
    assert sink.rates == []


async def test_every_micro_of_spend_lands_exactly(
    http: Http, ads: SyntheticAds, clients: tuple[Client, ...], tmp_path: Path
) -> None:
    sources: dict[Platform, CampaignSource] = {
        Platform.GOOGLE_ADS: GoogleAdsSource(
            GoogleAdsConfig(FAKE_URL, "v26", f"{FAKE_URL}/token", "id", "secret", "refresh"), http
        ),
        Platform.META: MetaSource(MetaConfig(FAKE_URL, "v26.0", "token"), http),
        Platform.TIKTOK: TikTokSource(TikTokConfig(FAKE_URL, "token"), http),
    }
    accounts = all_accounts(clients)
    window = trailing_window(AS_OF, 45)

    with DuckDBLanding(tmp_path / "landing.duckdb") as sink:
        report = await ingest_accounts(
            RUN, accounts, sources, LocalRawArchive(tmp_path / "raw"), sink, lambda _: window
        )
        fx = await ingest_fx(
            RUN,
            NbuRates(NbuConfig(FAKE_URL), http),
            LocalRawArchive(tmp_path / "raw"),
            sink,
            window,
            frozenset({"USD", "EUR", "UAH"}),
        )
        totals = {(t.platform, t.account_id): (t.rows, t.spend_micros) for t in sink.totals()}

    assert report.failed == ()
    assert fx.rows == 45 * 3
    for account in accounts:
        days = ads.results(account, window, AS_OF)
        # Google Ads reports cost in micros; Meta and TikTok report money in cents.
        exact = account.platform is Platform.GOOGLE_ADS
        spend = sum(d.spend_micros if exact else to_cents(d.spend_micros) for d in days)
        assert totals[(account.platform.value, account.account_id)] == (len(days), spend)
    archived = sorted(
        p.relative_to(tmp_path / "raw").parts[0] for p in (tmp_path / "raw").rglob("*.gz")
    )
    assert archived == ["google_ads"] * 3 + ["meta"] * 3 + ["nbu"] + ["tiktok"] * 2


def test_budgets_are_replaced_and_counted_per_client() -> None:
    sink = MemorySink()
    budgets = [
        Budget("acme", date(2026, 11, 1), 1),
        Budget("acme", date(2026, 12, 1), 2),
        Budget("beta", date(2026, 12, 1), 3),
    ]

    result = ingest_budgets(RUN, budgets, sink)

    assert (result.rows, result.clients, result.error) == (3, 2, None)
    assert sink.budgets == budgets


def test_a_warehouse_failure_on_the_budgets_is_reported() -> None:
    class Refusing(MemorySink):
        def replace_budgets(self, run: Run, budgets: Sequence[Budget]) -> int:
            raise StorageError("BigQuery: replacing the budgets failed: 503")

    result = ingest_budgets(RUN, [Budget("acme", date(2026, 12, 1), 1)], Refusing())

    assert result.error == "BigQuery: replacing the budgets failed: 503"
    assert result.rows == 0


def test_the_clients_names_are_replaced_and_counted() -> None:
    sink = MemorySink()
    clients = [Client("acme", "Acme", ()), Client("beta", "Бета", ())]

    result = ingest_clients(RUN, clients, sink)

    assert (result.rows, result.error) == (2, None)
    assert sink.clients == clients


def test_a_warehouse_failure_on_the_clients_is_reported() -> None:
    class Refusing(MemorySink):
        def replace_clients(self, run: Run, clients: Sequence[Client]) -> int:
            raise StorageError("BigQuery: replacing the clients failed: 503")

    result = ingest_clients(RUN, [Client("acme", "Acme", ())], Refusing())

    assert (result.rows, result.error) == (0, "BigQuery: replacing the clients failed: 503")
