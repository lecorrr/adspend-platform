"""The `adspend` command: the fake platforms, ingestion, exchange rates, account checks and the
daily run that lands the data and builds the models."""

import argparse
import json
import logging
import os
import shutil
import subprocess
import sys
import webbrowser
from collections.abc import Callable, Sequence
from contextlib import closing
from datetime import date
from decimal import Decimal
from pathlib import Path

import anyio
import httpx

from adspend import __version__
from adspend.connectors.google_ads import GoogleAdsSource
from adspend.connectors.google_oauth import CallbackServer, authorization_request, exchange_code
from adspend.connectors.http import Http, RetryPolicy
from adspend.connectors.meta import MetaSource
from adspend.connectors.nbu import NbuRates
from adspend.connectors.tiktok import TikTokSource
from adspend.core.accounts import all_accounts, parse_accounts
from adspend.core.dates import DateWindow, local_today, trailing_window
from adspend.core.errors import AdspendError, ConfigError
from adspend.core.landing import check_account
from adspend.core.models import AdAccount, Client, Run
from adspend.core.money import from_micros
from adspend.core.platforms import Platform
from adspend.core.ports import CampaignSource, LandingSink, RawArchive
from adspend.ingest import (
    FxResult,
    IngestReport,
    WindowFor,
    ingest_accounts,
    ingest_fx,
    lookback_windows,
    trailing_windows,
)
from adspend.settings import Settings, load_settings
from adspend.storage.duckdb_landing import DuckDBLanding
from adspend.storage.raw_archive import LocalRawArchive

log = logging.getLogger("adspend")

# Rates are kept for these on top of the accounts' own currencies, for reporting.
_REPORTING_CURRENCIES = frozenset({"UAH", "USD", "EUR"})
_SIGN_IN_TIMEOUT_S = 300
_FAKEADS_EXTRA = "the fake platforms need their extra: uv sync --extra fakeads"
_TRANSFORM_EXTRA = (
    "building the models needs dbt: uv sync --extra transform for DuckDB, "
    "or --extra transform-bigquery for BigQuery"
)
_FX_DEFAULT_DAYS = 7
_SEED = 42
# The agency's calendar day: what "today" means for the demo, the daily run and the reports.
_AGENCY_TIMEZONE = "Europe/Kyiv"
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

    accounts = commands.add_parser("accounts", help="check each account against its platform")
    accounts.set_defaults(handler=_accounts)

    totals = commands.add_parser(
        "totals", help="rows, days and spend per account in the landing tables"
    )
    totals.set_defaults(handler=_totals)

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
        raise ConfigError(_FAKEADS_EXTRA) from e
    clients = _clients(settings)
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
    accounts = _selected(_clients(settings), args.platform, args.client)
    if not accounts:
        raise ConfigError("no account matches the --platform and --client filters")
    run = Run.start()
    return _load(settings, run, accounts, _window_for(args, run), _http_client)


def _fx(args: argparse.Namespace, settings: Settings) -> int:
    run = Run.start()
    # NBU publishes one rate per Kyiv calendar day.
    window = _fixed_window(args) or trailing_window(
        local_today(run.started_at, "Europe/Kyiv"), args.days or _FX_DEFAULT_DAYS
    )
    return _load_fx(settings, run, window, _currencies(_clients(settings)), _http_client)


def _demo(args: argparse.Namespace, settings: Settings) -> int:
    run = Run.start()
    as_of: date = args.as_of or local_today(run.started_at, _AGENCY_TIMEZONE)
    return _land_synthetic(settings, run, as_of, args.days, args.seed)


def _daily(args: argparse.Namespace, settings: Settings) -> int:
    """Land the latest data the way the mode says, then build the models as of the same day.

    Each step runs even when the one before it failed, so the models still refresh with what did
    land; the exit status is 1 when anything failed, which marks the job's execution as failed.
    """
    run = Run.start()
    as_of = local_today(run.started_at, _AGENCY_TIMEZONE)
    # Checked before anything lands: a job without dbt or its project is a broken deployment.
    build = _dbt_build(settings, as_of)
    if settings.mode == "synthetic":
        landed = _land_synthetic(settings, run, as_of, _DAILY_SYNTHETIC_DAYS, _SEED)
    else:
        clients = _clients(settings)
        rates = trailing_window(as_of, _FX_DEFAULT_DAYS)
        rated = _load_fx(settings, run, rates, _currencies(clients), _http_client)
        ingested = _load(settings, run, all_accounts(clients), lookback_windows(run), _http_client)
        landed = max(rated, ingested)
    built = _run_dbt(build, settings)
    print(f"daily run {run.id} as of {as_of}: landing {_outcome(landed)}, models {_outcome(built)}")
    return max(landed, built)


def _land_synthetic(settings: Settings, run: Run, as_of: date, days: int, seed: int) -> int:
    """Every account's synthetic results and the exchange rates, from the fake platforms run in
    process: no server and no credentials."""
    try:
        from adspend.fakeads import create_app
        from adspend.synthetic import SyntheticAds
    except ImportError as e:
        raise ConfigError(_FAKEADS_EXTRA) from e
    clients = _clients(settings)
    window = trailing_window(as_of, days)
    app = create_app(SyntheticAds(clients, seed=seed), as_of=lambda: as_of)
    fake = settings.model_copy(update={"mode": "synthetic", "fake_ads_url": "http://fake-ads"})

    def in_process(settings: Settings) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), timeout=settings.http_timeout_s
        )

    landed = _load(fake, run, all_accounts(clients), lambda _: window, in_process)
    rated = _load_fx(fake, run, window, _currencies(clients), in_process)
    return max(landed, rated)


def _dbt_build(settings: Settings, as_of: date) -> list[str]:
    """The `dbt build` command for the project in ADSPEND_TRANSFORM_DIR as of the given day. dbt
    comes from this program's own environment, so its adapters are the ones installed with it."""
    project = settings.transform_dir
    if not (project / "dbt_project.yml").is_file():
        raise ConfigError(f"no dbt project in {project}; set ADSPEND_TRANSFORM_DIR")
    dbt = shutil.which("dbt", path=str(_venv_bin()))
    if dbt is None:
        raise ConfigError(_TRANSFORM_EXTRA)
    return [
        dbt,
        "build",
        "--project-dir",
        str(project),
        "--profiles-dir",
        str(project),
        "--vars",
        json.dumps({"as_of": as_of.isoformat()}),
    ]


def _run_dbt(command: list[str], settings: Settings) -> int:
    """0 when every model and test passed, otherwise 1; dbt's own output says what failed."""
    # dbt writes to the same output; what this process printed so far goes first.
    sys.stdout.flush()
    # A fixed command from this environment, no shell.
    built = subprocess.run(command, env=_dbt_environment(settings), check=False)  # noqa: S603
    return 0 if built.returncode == 0 else 1


def _dbt_environment(settings: Settings) -> dict[str, str]:
    """The environment with what transform/profiles.yml and the sources read, taken from these
    settings: dbt reads only the environment, and these may have come from a settings file."""
    bigquery = settings.bigquery
    warehouse = {
        "ADSPEND_WAREHOUSE": settings.warehouse,
        "ADSPEND_DATA_DIR": str(settings.data_dir),
        "ADSPEND_BIGQUERY__LOCATION": bigquery.location,
        "ADSPEND_BIGQUERY__LANDING_DATASET": bigquery.landing_dataset,
        "ADSPEND_BIGQUERY__ANALYTICS_DATASET": bigquery.analytics_dataset,
    }
    if bigquery.project:
        warehouse["ADSPEND_BIGQUERY__PROJECT"] = bigquery.project
    return {**os.environ, **warehouse}


def _venv_bin() -> Path:
    """Where this interpreter's environment keeps its commands; an extra puts dbt there."""
    return Path(sys.executable).parent


def _outcome(code: int) -> str:
    return "ok" if code == 0 else "FAILED"


type HttpClientFor = Callable[[Settings], httpx.AsyncClient]


def _load(
    settings: Settings,
    run: Run,
    accounts: Sequence[AdAccount],
    window_for: WindowFor,
    http_client: HttpClientFor,
) -> int:
    async def go(sink: LandingSink, archive: RawArchive) -> IngestReport:
        async with http_client(settings) as client:
            sources = build_sources(
                settings, _http(settings, client), {a.platform for a in accounts}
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

    with closing(_landing(settings)) as sink:
        report = anyio.run(go, sink, _archive(settings))
    for result in report.results:
        status = "ok  " if result.ok else "FAIL"
        detail = f"{result.rows} rows" if result.ok else result.error
        print(f"{status} {result.account!s:<34} {result.window}  {detail}")
    print(
        f"run {run.id}: {len(report.results) - len(report.failed)} of {len(report.results)} "
        f"accounts loaded into {_landing_name(settings)}"
    )
    return 1 if report.failed else 0


def _load_fx(
    settings: Settings,
    run: Run,
    window: DateWindow,
    currencies: frozenset[str],
    http_client: HttpClientFor,
) -> int:
    async def go(sink: LandingSink, archive: RawArchive) -> FxResult:
        async with http_client(settings) as client:
            source = NbuRates(settings.nbu_config(), _http(settings, client))
            return await ingest_fx(run, source, archive, sink, window, currencies)

    with closing(_landing(settings)) as sink:
        result = anyio.run(go, sink, _archive(settings))
    if result.error:
        print(f"FAIL exchange rates {window}: {result.error}")
        return 1
    print(f"ok   exchange rates {window}: {result.rows} rows for {', '.join(sorted(currencies))}")
    return 0


def _currencies(clients: tuple[Client, ...]) -> frozenset[str]:
    return frozenset(a.currency for a in all_accounts(clients)) | _REPORTING_CURRENCIES


def _accounts(args: argparse.Namespace, settings: Settings) -> int:
    accounts = all_accounts(_clients(settings))

    async def go() -> int:
        problems = 0
        async with _http_client(settings) as client:
            sources = build_sources(
                settings, _http(settings, client), {a.platform for a in accounts}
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
    with closing(_landing(settings)) as landing:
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
        async with _http_client(settings) as client:
            return await exchange_code(
                client, google.token_url, google.client_id, secret, request, code
            )

    refresh_token = anyio.run(go)
    print("\nAdd this line to .env (it is a secret; do not commit or share it):")
    print(f"ADSPEND_GOOGLE_ADS__REFRESH_TOKEN={refresh_token}")
    return 0


def _clients(settings: Settings) -> tuple[Client, ...]:
    path = settings.accounts_file
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        raise ConfigError(f"cannot read the accounts file {path}: {e.strerror}") from e
    return parse_accounts(text, source=str(path))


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


def build_sources(
    settings: Settings, http: Http, platforms: set[Platform]
) -> dict[Platform, CampaignSource]:
    """Connectors only for the platforms in use, so credentials are needed only for those."""
    sources: dict[Platform, CampaignSource] = {}
    for platform in platforms:
        if platform is Platform.GOOGLE_ADS:
            sources[platform] = GoogleAdsSource(settings.google_ads_config(), http)
        elif platform is Platform.META:
            sources[platform] = MetaSource(settings.meta_config(), http)
        else:
            sources[platform] = TikTokSource(settings.tiktok_config(), http)
    return sources


def _landing(settings: Settings) -> LandingSink:
    if settings.warehouse == "duckdb":
        return DuckDBLanding(settings.data_dir / "landing.duckdb")
    project = settings.bigquery_project()
    try:
        from google.cloud import bigquery

        from adspend.storage.bigquery_landing import BigQueryLanding
    except ImportError as e:
        raise ConfigError("the BigQuery warehouse needs its extra: uv sync --extra gcp") from e
    client = _google_client(
        lambda: bigquery.Client(project=project, location=settings.bigquery.location)
    )
    return BigQueryLanding(client, settings.bigquery.landing_dataset, settings.bigquery.location)


def _archive(settings: Settings) -> RawArchive:
    if settings.archive == "local":
        return LocalRawArchive(settings.data_dir / "raw")
    bucket = settings.gcs_bucket()
    try:
        import google.cloud.storage as gcs

        from adspend.storage.gcs_archive import GcsRawArchive
    except ImportError as e:
        raise ConfigError("the Cloud Storage archive needs its extra: uv sync --extra gcp") from e
    client = _google_client(lambda: gcs.Client(project=settings.bigquery.project or None))
    return GcsRawArchive(client.bucket(bucket), settings.gcs.prefix)


def _google_client[T](create: Callable[[], T]) -> T:
    from google.auth.exceptions import DefaultCredentialsError

    try:
        return create()
    except DefaultCredentialsError as e:
        raise ConfigError(
            "no Google Cloud credentials: run `gcloud auth application-default login`; "
            "see docs/setup/google-cloud.md"
        ) from e


def _landing_name(settings: Settings) -> str:
    if settings.warehouse == "bigquery":
        return f"BigQuery {settings.bigquery.project}.{settings.bigquery.landing_dataset}"
    return str(settings.data_dir / "landing.duckdb")


def _http(settings: Settings, client: httpx.AsyncClient) -> Http:
    return Http(client, retry=RetryPolicy(attempts=settings.retry_attempts))


def _http_client(settings: Settings) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=settings.http_timeout_s,
        headers={"User-Agent": f"adspend-platform/{__version__}"},
    )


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
