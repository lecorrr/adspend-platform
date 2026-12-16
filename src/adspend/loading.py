"""The steps of a run, wired from the settings: where the clients, budgets and contract terms
come from, landing the accounts' campaign days, the exchange rates, the budgets and synthetic
data, sending the day's pacing to the app, and billing a month in ERPNext and setting it up for
that. Each returns its report; printing it is the caller's job."""

import logging
import os
import time
from collections.abc import Awaitable, Callable, Sequence
from contextlib import closing
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import anyio
import httpx

from adspend import wiring
from adspend.connectors import erpnext_setup
from adspend.connectors.app import AlertDelivery, AppApi, PacingReceipt
from adspend.connectors.nbu import NbuRates
from adspend.core.accounts import all_accounts
from adspend.core.billing import (
    BillingTerms,
    MonthStatements,
    Statement,
    check_settled,
    parse_billing_terms_toml,
    statements,
)
from adspend.core.dates import DateWindow, trailing_window
from adspend.core.errors import ConfigError, ConnectorError, DataError, StorageError
from adspend.core.models import AdAccount, Budget, Client, Run
from adspend.core.ports import LandingSink, RawArchive
from adspend.ingest import (
    BudgetsResult,
    ClientsResult,
    FxResult,
    IngestReport,
    WindowFor,
    ingest_accounts,
    ingest_budgets,
    ingest_clients,
    ingest_fx,
)
from adspend.invoicing import InvoiceResult, invoice_statements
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


@dataclass(frozen=True, slots=True)
class Delivered:
    """What became of the alerts the app was asked to deliver, over all the requests."""

    last: AlertDelivery | None = None
    sent: int = 0
    given_up: int = 0
    error: str | None = None


# The waits before the daily run asks again while notices wait: each at least the relay's own
# wait after that many failed attempts (30 s, then twice as long), so each request finds them
# due. Seven minutes in all, and only when something failed.
DELIVERY_RETRY_WAITS_S = (60.0, 120.0, 240.0)
# How the run waits between them; the tests replace it.
pause = time.sleep


@dataclass(frozen=True, slots=True)
class ErpNextSetup:
    steps: tuple[erpnext_setup.Step, ...]
    # Where the billing user's new key went; None when it kept the one it had.
    key_file: Path | None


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


def billing_terms(settings: Settings) -> tuple[BillingTerms, ...]:
    """The clients' contract terms: from the app when ADSPEND_APP__URL is set, otherwise from the
    billing tables of the accounts file."""
    if not settings.app.url:
        return parse_billing_terms_toml(
            wiring.read_text(settings.accounts_file, "accounts file"), str(settings.accounts_file)
        )
    return _from_app(settings, lambda api: api.billing_terms())


def month_statements(settings: Settings, month: date) -> MonthStatements:
    """The month's statements, from the spend the models hold, once the month has settled."""
    with closing(wiring.reports(settings)) as reports:
        spend = reports.billing_month(month)
    check_settled(spend, settings.billing.settle_days)
    return statements(month, billing_terms(settings), spend.rows)


def send_statements(settings: Settings, to_send: Sequence[Statement]) -> tuple[InvoiceResult, ...]:
    """Each statement as a draft invoice in ERPNext, as the billing user."""

    async def go() -> tuple[InvoiceResult, ...]:
        async with wiring.http_client(settings) as client:
            book = wiring.invoice_book(settings, wiring.http(settings, client))
            return await invoice_statements(book, settings.erpnext.company, to_send)

    return anyio.run(go)


def set_up_erpnext(settings: Settings, key_file: Path, new_key: bool) -> ErpNextSetup:
    """What billing needs in ERPNext, with an administrator's key; and a key for the billing
    user when it has none or `new_key` asks for one, written to `key_file` for its owner alone."""
    user = settings.erpnext.billing_user

    async def go() -> ErpNextSetup:
        async with wiring.http_client(settings) as client:
            api = wiring.erpnext_admin(settings, wiring.http(settings, client))
            steps = await erpnext_setup.set_up(api, settings.erpnext.company, user)
            if not new_key and await erpnext_setup.has_key(api, user):
                return ErpNextSetup(steps, None)
            key, secret = await erpnext_setup.new_key(api, user)
        _write_key_file(key_file, key, secret)
        return ErpNextSetup(steps, key_file)

    return anyio.run(go)


def _write_key_file(path: Path, key: str, secret: str) -> None:
    """The two lines for .env, in a file only its owner can read, never on screen: output gets
    pasted into tickets and chats."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        written = path.with_name(f"{path.name}.new")
        handle = os.open(written, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            # O_CREAT's mode applies to a new file only.
            os.fchmod(file.fileno(), 0o600)
            file.write(f"ADSPEND_ERPNEXT__API_KEY={key}\nADSPEND_ERPNEXT__API_SECRET={secret}\n")
        written.replace(path)
    except OSError as e:
        raise ConfigError(
            f"cannot write the billing user's key to {path}: {e.strerror}; run "
            "`adspend erpnext setup --new-key` with a --key-file that can be written"
        ) from e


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


def deliver_alerts(settings: Settings) -> Delivered:
    """Asks the app to deliver the alert notices the pacing just opened or resolved, and asks
    again a few times while some wait; the next day's run tries what still waits."""
    answers: list[AlertDelivery] = []

    def ask() -> AlertDelivery:
        answers.append(_from_app(settings, lambda api: api.deliver_alerts()))
        return answers[-1]

    try:
        delivery = ask()
        for wait_s in DELIVERY_RETRY_WAITS_S:
            if not delivery.delivering or delivery.waiting == 0:
                break
            pause(wait_s)
            delivery = ask()
    except ConnectorError as e:
        log.error("the app was not asked to deliver its alerts: %s", e)
        error: str | None = str(e)
    else:
        error = None
    return Delivered(
        last=answers[-1] if answers else None,
        sent=sum(answer.sent for answer in answers),
        given_up=sum(answer.given_up for answer in answers),
        error=error,
    )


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


def land_clients(settings: Settings, run: Run, clients: Sequence[Client]) -> ClientsResult:
    """The clients' names, so the models and the assistant can call a client by its name."""
    with closing(wiring.landing(settings)) as sink:
        return ingest_clients(run, clients, sink)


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
