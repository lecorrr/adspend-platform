"""The `adspend` command: the fake platforms, ingestion, exchange rates, budgets, account checks,
the daily run that lands the data and builds the models, the monthly billing in ERPNext, and the
assistant: its MCP server over the warehouse, a question from the command line, and its evals."""

import argparse
import logging
import sys
import webbrowser
from collections.abc import Sequence
from contextlib import closing
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import anyio

from adspend import __version__, assistant_cli, billing_cli, loading, transform, wiring
from adspend.connectors.google_oauth import CallbackServer, authorization_request, exchange_code
from adspend.core.accounts import all_accounts
from adspend.core.dates import AGENCY_TIMEZONE, DateWindow, local_today, trailing_window
from adspend.core.errors import AdspendError, ConfigError, ConnectorError
from adspend.core.landing import check_account
from adspend.core.models import AdAccount, Client, Run
from adspend.core.money import from_micros
from adspend.core.platforms import Platform
from adspend.ingest import (
    BudgetsResult,
    ClientsResult,
    FxResult,
    IngestReport,
    WindowFor,
    lookback_windows,
    trailing_windows,
)
from adspend.settings import Settings, load_settings

log = logging.getLogger("adspend")

_SIGN_IN_TIMEOUT_S = 300
_FX_DEFAULT_DAYS = 7
_SEED = 42
# The daily run in synthetic mode lands this many days again each time, so a new warehouse has
# months of history after its first run.
_DAILY_SYNTHETIC_DAYS = 120


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    # httpx logs every request at INFO, with the full URL.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        settings = load_settings()
        if args.accounts:
            if settings.app.url:
                raise ConfigError(
                    "--accounts and ADSPEND_APP__URL both say where the clients come from; "
                    "give one of them"
                )
            settings = settings.model_copy(update={"accounts_file": args.accounts})
        return int(args.handler(args, settings))
    except AdspendError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="adspend", description=__doc__)
    parser.add_argument("--version", action="version", version=f"adspend {__version__}")
    parser.add_argument(
        "--accounts", type=Path, help="accounts file (default: ADSPEND_ACCOUNTS_FILE)"
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    commands = parser.add_subparsers(required=True, metavar="command")

    fake = commands.add_parser("fake-ads", help="serve the fake ad platforms with synthetic data")
    fake.add_argument("--host", default="127.0.0.1")
    fake.add_argument("--port", type=int, default=8070)
    fake.add_argument("--seed", type=int, default=_SEED)
    fake.add_argument(
        "--failure-rate",
        type=_probability,
        default=0.0,
        help="share of data requests answered with the platform's throttling error",
    )
    fake.add_argument("--as-of", type=date.fromisoformat, help="today for the synthetic data")
    fake.set_defaults(handler=_fake_ads)

    demo = commands.add_parser(
        "demo", help="land synthetic data from the fake platforms run in process, no server"
    )
    demo.add_argument(
        "--as-of", type=date.fromisoformat, help="the last day, as today (default: today)"
    )
    demo.add_argument("--days", type=_positive, default=90, help="days up to --as-of")
    demo.add_argument("--seed", type=int, default=_SEED)
    demo.set_defaults(handler=_demo)

    daily = commands.add_parser(
        "daily",
        help="the scheduled run: land the latest data, then build and test the models with dbt",
    )
    daily.set_defaults(handler=_daily)

    ingest = commands.add_parser("ingest", help="fetch campaign results into the landing tables")
    ingest.add_argument("--platform", type=Platform, action="append", choices=list(Platform))
    ingest.add_argument("--client", action="append", help="only this client id (repeatable)")
    _window_arguments(ingest)
    ingest.set_defaults(handler=_ingest)

    fx = commands.add_parser("fx", help="fetch NBU exchange rates into the landing tables")
    _window_arguments(fx)
    fx.set_defaults(handler=_fx)

    budgets = commands.add_parser(
        "budgets",
        help="replace the clients' names and budgets in the landing tables with the app's or the "
        "files'",
    )
    budgets.set_defaults(handler=_budgets)

    accounts = commands.add_parser("accounts", help="check each account against its platform")
    accounts.set_defaults(handler=_accounts)

    totals = commands.add_parser(
        "totals", help="rows, days and spend per account in the landing tables"
    )
    totals.set_defaults(handler=_totals)

    billing_cli.add_commands(commands)
    assistant_cli.add_commands(commands)

    auth = commands.add_parser("auth", help="sign in to Google once and print a refresh token")
    auth.add_argument("platform", choices=["google-ads"])
    auth.add_argument("--no-browser", action="store_true", help="print the URL only")
    auth.set_defaults(handler=_auth)
    return parser


def _window_arguments(parser: argparse.ArgumentParser) -> None:
    group = parser.add_argument_group("window (default: each account's lookback, up to today)")
    group.add_argument("--since", type=date.fromisoformat, help="first day, YYYY-MM-DD")
    group.add_argument("--until", type=date.fromisoformat, help="last day, YYYY-MM-DD")
    group.add_argument("--days", type=_positive, help="the last N days up to today instead")


def _fake_ads(args: argparse.Namespace, settings: Settings) -> int:
    try:
        import uvicorn

        from adspend.fakeads import Failures, create_app
        from adspend.synthetic import SyntheticAds
    except ImportError as e:
        raise ConfigError(loading.FAKEADS_EXTRA) from e
    clients = loading.clients(settings)
    as_of: date | None = args.as_of
    app = create_app(
        SyntheticAds(clients, seed=args.seed),
        as_of=(lambda: as_of) if as_of else None,
        failures=Failures(rate=args.failure_rate, seed=args.seed),
    )
    log.info(
        "fake ad platforms for %d accounts on %s:%d",
        len(all_accounts(clients)),
        args.host,
        args.port,
    )
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0


def _ingest(args: argparse.Namespace, settings: Settings) -> int:
    accounts = _selected(loading.clients(settings), args.platform, args.client)
    if not accounts:
        raise ConfigError("no account matches the --platform and --client filters")
    run = Run.start()
    report = loading.load_accounts(
        settings, run, accounts, _window_for(args, run), wiring.http_client
    )
    return _print_accounts(report, settings)


def _fx(args: argparse.Namespace, settings: Settings) -> int:
    run = Run.start()
    # NBU publishes one rate per Kyiv calendar day.
    window = _fixed_window(args) or trailing_window(
        local_today(run.started_at, "Europe/Kyiv"), args.days or _FX_DEFAULT_DAYS
    )
    wanted = loading.currencies(loading.clients(settings))
    return _print_fx(loading.load_fx(settings, run, window, wanted, wiring.http_client), wanted)


def _budgets(args: argparse.Namespace, settings: Settings) -> int:
    run = Run.start()
    clients = loading.clients(settings)
    budgets = loading.budgets(settings)
    named = _print_clients(loading.land_clients(settings, run, clients))
    return max(named, _print_budgets(loading.land_budgets(settings, run, budgets)))


def _demo(args: argparse.Namespace, settings: Settings) -> int:
    run = Run.start()
    as_of: date = args.as_of or local_today(run.started_at, AGENCY_TIMEZONE)
    clients = loading.clients(settings)
    budgets = loading.budgets(settings)
    landed = loading.land_synthetic(settings, run, clients, as_of, args.days, args.seed)
    named = loading.land_clients(settings, run, clients)
    budgeted = loading.land_budgets(settings, run, budgets)
    return max(
        _print_landed(landed, clients, settings), _print_clients(named), _print_budgets(budgeted)
    )


def _daily(args: argparse.Namespace, settings: Settings) -> int:
    """Land the latest data the way the mode says, then build the models as of the same day.

    Each step runs even when the one before it failed, so the models still refresh with what did
    land; the exit status is 1 when anything failed, which marks the job's execution as failed.
    """
    run = Run.start()
    as_of = local_today(run.started_at, AGENCY_TIMEZONE)
    # Checked before anything lands: a job without dbt or its project is a broken deployment, and
    # one that cannot read its accounts or budgets is a broken configuration.
    build = transform.build_command(settings, as_of)
    try:
        clients = loading.clients(settings)
        budgets = loading.budgets(settings)
    except ConnectorError as e:
        # The app is down or refused the job: there is nothing to land for, today.
        print(f"FAIL clients and budgets: {e}")
        print(f"daily run {run.id} as of {as_of}: landing FAILED, nothing to build")
        return 1
    if settings.mode == "synthetic":
        synthetic = loading.land_synthetic(
            settings, run, clients, as_of, _DAILY_SYNTHETIC_DAYS, _SEED
        )
        landed = _print_landed(synthetic, clients, settings)
    else:
        wanted = loading.currencies(clients)
        rates = trailing_window(as_of, _FX_DEFAULT_DAYS)
        rated = _print_fx(loading.load_fx(settings, run, rates, wanted, wiring.http_client), wanted)
        report = loading.load_accounts(
            settings, run, all_accounts(clients), lookback_windows(run), wiring.http_client
        )
        landed = max(rated, _print_accounts(report, settings))
    landed = max(
        landed,
        _print_clients(loading.land_clients(settings, run, clients)),
        _print_budgets(loading.land_budgets(settings, run, budgets)),
    )
    built = transform.run(build, settings)
    summary = (
        f"daily run {run.id} as of {as_of}: landing {_outcome(landed)}, models {_outcome(built)}"
    )
    if not settings.app.url:
        print(summary)
        return max(landed, built)
    # Pacing as of today covers the days up to yesterday; models that failed may not have
    # refreshed it, so the app hears nothing rather than something stale.
    through_day = as_of - timedelta(days=1)
    if built:
        print(f"skip pacing through {through_day}: the models failed")
        print(f"{summary}, pacing not sent")
        return 1
    sent = _print_published(loading.publish_pacing(settings, through_day))
    if sent:
        print(f"{summary}, pacing {_outcome(sent)}")
        return max(landed, sent)
    alerted = _print_delivered(loading.deliver_alerts(settings))
    print(f"{summary}, pacing {_outcome(sent)}, alerts {_outcome(alerted)}")
    return max(landed, alerted)


def _print_accounts(report: IngestReport, settings: Settings) -> int:
    for result in report.results:
        status = "ok  " if result.ok else "FAIL"
        detail = f"{result.rows} rows" if result.ok else result.error
        print(f"{status} {result.account!s:<34} {result.window}  {detail}")
    loaded = len(report.results) - len(report.failed)
    print(
        f"run {report.run.id}: {loaded} of {len(report.results)} "
        f"accounts loaded into {wiring.landing_name(settings)}"
    )
    return 1 if report.failed else 0


def _print_fx(result: FxResult, wanted: frozenset[str]) -> int:
    if result.error:
        print(f"FAIL exchange rates {result.window}: {result.error}")
        return 1
    print(
        f"ok   exchange rates {result.window}: {result.rows} rows for {', '.join(sorted(wanted))}"
    )
    return 0


def _print_clients(result: ClientsResult) -> int:
    if result.error:
        print(f"FAIL clients: {result.error}")
        return 1
    print(f"ok   clients: {result.rows} named")
    return 0


def _print_budgets(result: BudgetsResult) -> int:
    if result.error:
        print(f"FAIL budgets: {result.error}")
        return 1
    print(f"ok   budgets: {result.rows} months for {result.clients} clients")
    return 0


def _print_published(published: loading.Published) -> int:
    if published.receipt is None:
        print(f"FAIL pacing through {published.through_day}: {published.error}")
        return 1
    receipt = published.receipt
    print(
        f"ok   pacing through {published.through_day}: {published.rows} clients sent to the app; "
        f"alerts {receipt.alerts_opened} opened, {receipt.alerts_resolved} resolved, "
        f"{receipt.alerts_open} open"
    )
    if receipt.unknown_clients:
        print(f"     the app does not know {', '.join(receipt.unknown_clients)}")
    return 0


def _print_delivered(delivered: loading.Delivered) -> int:
    last = delivered.last
    if delivered.error is not None or last is None:
        print(f"FAIL alerts: {delivered.error}")
        return 1
    if not last.delivering:
        print("ok   alerts: the app keeps them on its pages")
        return 0
    if last.waiting == 0 and delivered.given_up == 0:
        print(f"ok   alerts: {delivered.sent} delivered")
        return 0
    counts = f"{delivered.sent} delivered, {last.waiting} waiting, {delivered.given_up} given up"
    if last.waiting:
        print(
            f"FAIL alerts: {counts}: {last.problem or 'no answer yet'}; "
            "the next run tries the waiting ones again"
        )
    else:
        print(f"FAIL alerts: {counts}: {last.problem}; docs/runbooks/alerts.md sends them again")
    return 1


def _print_landed(landed: loading.Landed, clients: tuple[Client, ...], settings: Settings) -> int:
    accounts = _print_accounts(landed.accounts, settings)
    return max(accounts, _print_fx(landed.fx, loading.currencies(clients)))


def _outcome(code: int) -> str:
    return "ok" if code == 0 else "FAILED"


def _accounts(args: argparse.Namespace, settings: Settings) -> int:
    accounts = all_accounts(loading.clients(settings))

    async def go() -> int:
        problems = 0
        async with wiring.http_client(settings) as client:
            sources = wiring.build_sources(
                settings, wiring.http(settings, client), {a.platform for a in accounts}
            )
            for account in accounts:
                try:
                    info = await sources[account.platform].account_info(account)
                    check_account(account, info)
                except AdspendError as e:
                    problems += 1
                    print(f"FAIL {account!s:<34} {e}")
                    continue
                print(
                    f"ok   {account!s:<34} {info.currency}  {info.timezone or '-'}  "
                    f"{info.name or ''}"
                )
        return 1 if problems else 0

    return anyio.run(go)


def _totals(args: argparse.Namespace, settings: Settings) -> int:
    path = settings.data_dir / "landing.duckdb"
    if settings.warehouse == "duckdb" and not path.exists():
        raise ConfigError(f"nothing landed yet: {path} does not exist; run `adspend ingest` first")
    with closing(wiring.landing(settings)) as landing:
        totals = landing.totals()
    for t in totals:
        spend = from_micros(t.spend_micros).quantize(Decimal("0.01"))
        print(
            f"{t.platform + ':' + t.account_id:<34} {t.currency}  {t.rows:>6} rows  "
            f"{t.first_day}..{t.last_day}  spend {spend:>16,}"
        )
    return 0


def _auth(args: argparse.Namespace, settings: Settings) -> int:
    google = settings.google_ads
    secret = google.client_secret.get_secret_value()
    if not google.client_id or not secret:
        raise ConfigError(
            "set ADSPEND_GOOGLE_ADS__CLIENT_ID and ADSPEND_GOOGLE_ADS__CLIENT_SECRET first, "
            "from a Desktop app OAuth client; see docs/setup/accounts.md"
        )
    server = CallbackServer()
    request = authorization_request(google.client_id, server.port)
    print("Sign in with the Google account that can open your test manager account:")
    print(request.url)
    if not args.no_browser:
        webbrowser.open(request.url)
    code = server.wait_for_code(request, timeout_s=_SIGN_IN_TIMEOUT_S)

    async def go() -> str:
        async with wiring.http_client(settings) as client:
            return await exchange_code(
                client, google.token_url, google.client_id, secret, request, code
            )

    refresh_token = anyio.run(go)
    print("\nAdd this line to .env (it is a secret; do not commit or share it):")
    print(f"ADSPEND_GOOGLE_ADS__REFRESH_TOKEN={refresh_token}")
    return 0


def _selected(
    clients: tuple[Client, ...],
    platforms: list[Platform] | None,
    client_ids: list[str] | None,
) -> tuple[AdAccount, ...]:
    known = {client.id for client in clients}
    unknown = set(client_ids or ()) - known
    if unknown:
        raise ConfigError(f"unknown client ids {sorted(unknown)}; the file has {sorted(known)}")
    return tuple(
        account
        for account in all_accounts(clients)
        if (not platforms or account.platform in platforms)
        and (not client_ids or account.client_id in client_ids)
    )


def _window_for(args: argparse.Namespace, run: Run) -> WindowFor:
    fixed = _fixed_window(args)
    if fixed is not None:
        return lambda _account: fixed
    if args.days is not None:
        return trailing_windows(run, args.days)
    return lookback_windows(run)


def _fixed_window(args: argparse.Namespace) -> DateWindow | None:
    if (args.since is None) != (args.until is None):
        raise ConfigError("give --since and --until together")
    if args.since is None:
        return None
    if args.days is not None:
        raise ConfigError("give either --since and --until, or --days")
    try:
        return DateWindow(args.since, args.until)
    except ValueError as e:
        raise ConfigError(str(e)) from e


def _positive(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1, got {number}")
    return number


def _probability(value: str) -> float:
    number = float(value)
    if not 0.0 <= number <= 1.0:
        raise argparse.ArgumentTypeError(f"must be between 0 and 1, got {number}")
    return number


if __name__ == "__main__":
    raise SystemExit(main())
