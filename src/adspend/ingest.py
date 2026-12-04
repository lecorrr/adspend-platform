"""The ingest use case: fetch each account's window, archive it, replace it in the landing tables;
and the exchange rates and the budgets beside them.

An account that fails does not stop the others; the run reports every failure, and the caller
exits non-zero. Raw responses are archived before the rows are checked, so a refused batch can
still be inspected.
"""

import logging
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

import anyio
from anyio import to_thread

from adspend.core.dates import DateWindow, local_today, trailing_window
from adspend.core.errors import AdspendError, ConfigError
from adspend.core.landing import check_account, check_rows
from adspend.core.models import AdAccount, Budget, Client, Run
from adspend.core.platforms import Platform
from adspend.core.ports import CampaignSource, FxSource, LandingSink, RawArchive

log = logging.getLogger(__name__)

type WindowFor = Callable[[AdAccount], DateWindow]


@dataclass(frozen=True, slots=True)
class AccountResult:
    account: AdAccount
    window: DateWindow
    rows: int = 0
    archive: str | None = None
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None


@dataclass(frozen=True, slots=True)
class IngestReport:
    run: Run
    results: tuple[AccountResult, ...]

    @property
    def failed(self) -> tuple[AccountResult, ...]:
        return tuple(result for result in self.results if not result.ok)


@dataclass(frozen=True, slots=True)
class FxResult:
    window: DateWindow
    rows: int = 0
    archive: str | None = None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class BudgetsResult:
    rows: int = 0
    clients: int = 0
    error: str | None = None


@dataclass(frozen=True, slots=True)
class ClientsResult:
    rows: int = 0
    error: str | None = None


def lookback_windows(run: Run) -> WindowFor:
    """Each account's own lookback, ending on today in the account's time zone."""

    def window_for(account: AdAccount) -> DateWindow:
        today = local_today(run.started_at, account.timezone)
        return trailing_window(today, account.lookback_days)

    return window_for


def trailing_windows(run: Run, days: int) -> WindowFor:
    def window_for(account: AdAccount) -> DateWindow:
        return trailing_window(local_today(run.started_at, account.timezone), days)

    return window_for


async def ingest_accounts(
    run: Run,
    accounts: Sequence[AdAccount],
    sources: Mapping[Platform, CampaignSource],
    archive: RawArchive,
    sink: LandingSink,
    window_for: WindowFor,
    concurrency: int = 4,
) -> IngestReport:
    missing = {account.platform for account in accounts} - set(sources)
    if missing:
        raise ConfigError(f"no connector for {', '.join(sorted(missing))}")
    limiter = anyio.CapacityLimiter(concurrency)
    results: dict[str, AccountResult] = {}

    async def ingest_one(account: AdAccount) -> None:
        async with limiter:
            results[str(account)] = await _ingest_account(
                run, account, sources[account.platform], archive, sink, window_for(account)
            )

    async with anyio.create_task_group() as group:
        for account in accounts:
            group.start_soon(ingest_one, account)
    return IngestReport(run=run, results=tuple(results[str(a)] for a in accounts))


async def ingest_fx(
    run: Run,
    source: FxSource,
    archive: RawArchive,
    sink: LandingSink,
    window: DateWindow,
    currencies: frozenset[str],
) -> FxResult:
    try:
        rates, pages = await source.rates(window, currencies)
        location = await to_thread.run_sync(archive.write, run, "nbu", window, pages)
        count = await to_thread.run_sync(sink.replace_fx, run, window, rates)
    except AdspendError as e:
        log.error("exchange rates %s failed: %s", window, e)
        return FxResult(window=window, error=str(e))
    log.info("exchange rates %s: %d rows", window, count)
    return FxResult(window=window, rows=count, archive=location)


def ingest_budgets(run: Run, budgets: Sequence[Budget], sink: LandingSink) -> BudgetsResult:
    """Replaces the budgets in the landing tables with these."""
    try:
        count = sink.replace_budgets(run, budgets)
    except AdspendError as e:
        log.error("budgets failed: %s", e)
        return BudgetsResult(error=str(e))
    clients = len({budget.client_id for budget in budgets})
    log.info("budgets: %d months for %d clients", count, clients)
    return BudgetsResult(rows=count, clients=clients)


def ingest_clients(run: Run, clients: Sequence[Client], sink: LandingSink) -> ClientsResult:
    """Replaces the clients' ids and names in the landing tables with these."""
    try:
        count = sink.replace_clients(run, clients)
    except AdspendError as e:
        log.error("clients failed: %s", e)
        return ClientsResult(error=str(e))
    log.info("clients: %d named", count)
    return ClientsResult(rows=count)


async def _ingest_account(
    run: Run,
    account: AdAccount,
    source: CampaignSource,
    archive: RawArchive,
    sink: LandingSink,
    window: DateWindow,
) -> AccountResult:
    started = time.monotonic()
    try:
        check_account(account, await source.account_info(account))
        fetch = await source.campaign_days(account, window)
        location = await to_thread.run_sync(
            archive.write, run, f"{account.platform}/{account.account_id}", window, fetch.pages
        )
        check_rows(account, window, fetch.rows)
        count = await to_thread.run_sync(sink.replace_window, run, account, window, fetch.rows)
    except AdspendError as e:
        log.error("%s %s failed: %s", account, window, e)
        return AccountResult(account=account, window=window, error=str(e))
    log.info("%s %s: %d rows in %.1f s", account, window, count, time.monotonic() - started)
    return AccountResult(account=account, window=window, rows=count, archive=location)
