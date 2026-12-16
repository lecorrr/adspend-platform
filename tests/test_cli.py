import calendar
import json
import shutil
import sys
from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb
import httpx
import pytest

from adspend import cli, loading, transform, wiring
from adspend.connectors.google_oauth import AuthorizationRequest
from adspend.core.models import Client, Run
from adspend.fakeads import Failures, create_app
from adspend.settings import Settings
from adspend.synthetic import SyntheticAds
from tests.google_fakes import FakeBigQuery, FakeStorage
from tests.support import (
    NOW,
    ROOT,
    SYNTHETIC_ACCOUNTS,
    SYNTHETIC_BUDGETS,
    FakeApp,
    json_response,
)

Main = Callable[..., tuple[int, str, str]]


@pytest.fixture
def run(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    clients: tuple[Client, ...],
    failures: Failures,
    tmp_path: Path,
) -> Main:
    """`adspend` with the fake platforms in process and data under the test's directory."""
    app = create_app(SyntheticAds(clients, seed=42), failures=failures)

    def client(settings: Settings) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), timeout=10)

    monkeypatch.setattr(wiring, "http_client", client)
    monkeypatch.setenv("ADSPEND_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ADSPEND_ACCOUNTS_FILE", str(SYNTHETIC_ACCOUNTS))
    monkeypatch.setenv("ADSPEND_BUDGETS_FILE", str(SYNTHETIC_BUDGETS))

    def main(*args: str) -> tuple[int, str, str]:
        code = cli.main(list(args))
        out, err = capsys.readouterr()
        return code, out, err

    return main


def _landed(tmp_path: Path, sql: str) -> list[tuple[Any, ...]]:
    with duckdb.connect(str(tmp_path / "data" / "landing.duckdb"), read_only=True) as db:
        return db.execute(sql).fetchall()


def test_accounts_checks_each_account_against_its_platform(run: Main) -> None:
    code, out, _ = run("accounts")

    assert code == 0
    assert out.count("ok   ") == 8
    assert "meta:1023456789012341" in out


def test_ingest_loads_the_chosen_platform_and_client(run: Main, tmp_path: Path) -> None:
    code, out, _ = run("ingest", "--platform", "meta", "--client", "kvitka", "--days", "3")

    assert code == 0
    assert "1 of 1 accounts loaded" in out
    assert _landed(tmp_path, "SELECT DISTINCT platform, client_id FROM landing_campaign_day") == [
        ("meta", "kvitka")
    ]


def test_ingest_with_a_fixed_window(run: Main, tmp_path: Path) -> None:
    code, _, _ = run(
        "ingest", "--platform", "tiktok", "--since", "2026-10-01", "--until", "2026-10-31"
    )

    assert code == 0
    assert _landed(tmp_path, "SELECT min(day), max(day) FROM landing_campaign_day") == [
        (date(2026, 10, 1), date(2026, 10, 31))
    ]


def test_fx_loads_rates_for_the_accounts_currencies(run: Main, tmp_path: Path) -> None:
    code, out, _ = run("fx", "--days", "2")

    assert code == 0
    assert "for EUR, UAH, USD" in out
    assert _landed(tmp_path, "SELECT count(*) FROM landing_fx_rate") == [(6,)]


def test_budgets_replace_the_ones_that_landed_before(
    run: Main, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, out, _ = run("budgets")

    assert code == 0
    assert out.splitlines() == [
        "ok   clients: 3 named",
        "ok   budgets: 33 months for 3 clients",
    ]
    fewer = tmp_path / "budgets.csv"
    fewer.write_text("client_id,month,budget_uah\nkvitka,2026-12-01,1.50\n", encoding="utf-8")
    monkeypatch.setenv("ADSPEND_BUDGETS_FILE", str(fewer))

    assert run("budgets")[0] == 0
    assert _landed(tmp_path, "SELECT client_id, month, budget_micros FROM landing_budget") == [
        ("kvitka", date(2026, 12, 1), 1_500_000)
    ]


def test_the_clients_names_land_beside_the_budgets(
    run: Main, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert run("budgets")[0] == 0
    assert _landed(tmp_path, "SELECT client_id, client_name FROM landing_client ORDER BY 1") == [
        ("demo-store", "Demo Store (US)"),
        ("kvitka", "Kvitka Flowers"),
        ("nordic-gear", "Nordic Gear"),
    ]
    renamed = tmp_path / "accounts.toml"
    renamed.write_text(
        SYNTHETIC_ACCOUNTS.read_text(encoding="utf-8").replace(
            'name = "Kvitka Flowers"', 'name = "Квітка"'
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("ADSPEND_ACCOUNTS_FILE", str(renamed))

    assert run("budgets")[0] == 0
    assert _landed(
        tmp_path, "SELECT client_name FROM landing_client WHERE client_id = 'kvitka'"
    ) == [("Квітка",)]


def test_a_failed_account_makes_the_run_fail(run: Main, tmp_path: Path) -> None:
    accounts = tmp_path / "accounts.toml"
    accounts.write_text(
        SYNTHETIC_ACCOUNTS.read_text(encoding="utf-8")
        + '\n[[clients]]\nid = "gone"\nname = "Gone"\n\n[[clients.accounts]]\n'
        'platform = "google_ads"\naccount_id = "111-222-3333"\nname = "Gone"\n'
        'currency = "USD"\ntimezone = "UTC"\n',
        encoding="utf-8",
    )

    code, out, _ = run("--accounts", str(accounts), "ingest", "--days", "2")

    assert code == 1
    assert "FAIL google_ads:1112223333" in out
    assert "8 of 9 accounts loaded" in out


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["ingest", "--since", "2026-10-01"], "give --since and --until together"),
        (["ingest", "--since", "2026-10-01", "--until", "2026-10-02", "--days", "3"], "either"),
        (["ingest", "--since", "2026-10-02", "--until", "2026-10-01"], "starts after it ends"),
        (["ingest", "--client", "nobody"], "unknown client ids ['nobody']"),
        (["--accounts", "missing.toml", "accounts"], "cannot read the accounts file missing.toml"),
        (["auth", "google-ads"], "set ADSPEND_GOOGLE_ADS__CLIENT_ID"),
    ],
)
def test_a_bad_request_exits_with_a_message(run: Main, args: list[str], message: str) -> None:
    code, _, err = run(*args)

    assert code == 2
    assert message in err


def test_live_mode_without_credentials_exits_with_the_missing_variable(
    run: Main, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ADSPEND_MODE", "live")

    code, _, err = run("ingest", "--platform", "tiktok")

    assert code == 2
    assert "ADSPEND_TIKTOK__ACCESS_TOKEN" in err


def test_fake_ads_serves_the_accounts_on_the_given_port(
    run: Main, monkeypatch: pytest.MonkeyPatch
) -> None:
    served: dict[str, Any] = {}
    monkeypatch.setattr("uvicorn.run", lambda app, **options: served.update(app=app, **options))

    code, _, _ = run("fake-ads", "--port", "8099", "--failure-rate", "0.1", "--as-of", "2026-12-01")

    assert code == 0
    assert (served["host"], served["port"]) == ("127.0.0.1", 8099)


@pytest.mark.parametrize("args", [["fake-ads", "--failure-rate", "2"], ["ingest", "--days", "0"]])
def test_out_of_range_options_are_refused_by_the_parser(run: Main, args: list[str]) -> None:
    with pytest.raises(SystemExit) as raised:
        run(*args)
    assert raised.value.code == 2


def _with_unknown_account(tmp_path: Path) -> Path:
    accounts = tmp_path / "accounts.toml"
    accounts.write_text(
        SYNTHETIC_ACCOUNTS.read_text(encoding="utf-8")
        + '\n[[clients]]\nid = "gone"\nname = "Gone"\n\n[[clients.accounts]]\n'
        'platform = "meta"\naccount_id = "555"\nname = "Gone"\n'
        'currency = "USD"\ntimezone = "UTC"\n',
        encoding="utf-8",
    )
    return accounts


def test_accounts_reports_an_account_the_platform_does_not_know(run: Main, tmp_path: Path) -> None:
    code, out, _ = run("--accounts", str(_with_unknown_account(tmp_path)), "accounts")

    assert code == 1
    assert "FAIL meta:555" in out
    assert out.count("ok   ") == 8


def test_fx_fails_when_the_bank_stays_unavailable(
    run: Main, failures: Failures, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ADSPEND_RETRY_ATTEMPTS", "2")
    failures.script.extend(["server"] * 2)

    code, out, _ = run("fx", "--days", "1")

    assert code == 1
    assert "FAIL exchange rates" in out


def test_auth_prints_the_refresh_token_to_put_in_env(
    run: Main, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[str] = []

    class SignedIn:
        port = 8765

        def wait_for_code(self, request: AuthorizationRequest, timeout_s: float) -> str:
            return "4/code"

    def token_endpoint(settings: Settings) -> httpx.AsyncClient:
        answer = json_response(200, {"access_token": "a", "refresh_token": "1//refresh"})
        return httpx.AsyncClient(transport=httpx.MockTransport(lambda _: answer))

    monkeypatch.setenv("ADSPEND_GOOGLE_ADS__CLIENT_ID", "client.apps.googleusercontent.com")
    monkeypatch.setenv("ADSPEND_GOOGLE_ADS__CLIENT_SECRET", "secret")
    monkeypatch.setattr(cli, "CallbackServer", SignedIn)
    monkeypatch.setattr(wiring, "http_client", token_endpoint)
    monkeypatch.setattr("webbrowser.open", opened.append)

    code, out, _ = run("auth", "google-ads")

    assert code == 0
    assert out.splitlines()[-1] == "ADSPEND_GOOGLE_ADS__REFRESH_TOKEN=1//refresh"
    assert opened == [out.splitlines()[1]]
    assert opened[0].startswith("https://accounts.google.com/o/oauth2/v2/auth?")


def test_totals_summarise_what_landed(run: Main) -> None:
    assert run("ingest", "--client", "demo-store", "--days", "5")[0] == 0

    code, out, _ = run("totals")

    assert code == 0
    lines = out.splitlines()
    assert len(lines) == 3
    assert all(" USD " in line and " rows " in line and "spend" in line for line in lines)


def test_totals_before_any_ingest_say_what_to_do(run: Main) -> None:
    code, _, err = run("totals")

    assert code == 2
    assert "run `adspend ingest` first" in err


def _google_cloud(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ADSPEND_WAREHOUSE", "bigquery")
    monkeypatch.setenv("ADSPEND_ARCHIVE", "gcs")
    monkeypatch.setenv("ADSPEND_BIGQUERY__PROJECT", "adspend-demo")
    monkeypatch.setenv("ADSPEND_GCS__BUCKET", "adspend-raw")


def test_ingest_into_bigquery_and_cloud_storage(run: Main, monkeypatch: pytest.MonkeyPatch) -> None:
    warehouse, storage = FakeBigQuery(), FakeStorage()
    _google_cloud(monkeypatch)
    monkeypatch.setattr("google.cloud.bigquery.Client", lambda **_: warehouse)
    monkeypatch.setattr("google.cloud.storage.Client", lambda **_: storage)

    code, out, _ = run("ingest", "--days", "2")

    assert code == 0
    assert "8 of 8 accounts loaded into BigQuery adspend-demo.adspend_landing" in out
    assert len(warehouse.merges()) == 8
    assert len(storage.buckets["adspend-raw"].objects) == 8
    assert all(name.startswith("raw/") for name in storage.buckets["adspend-raw"].objects)
    assert warehouse.closed


def test_totals_from_bigquery(run: Main, monkeypatch: pytest.MonkeyPatch) -> None:
    total = {
        "platform": "tiktok",
        "account_id": "7301",
        "currency": "USD",
        "row_count": 270,
        "first_day": date(2026, 9, 4),
        "last_day": date(2026, 12, 2),
        "spend_micros": 12_622_950_000,
    }
    _google_cloud(monkeypatch)
    monkeypatch.setattr("google.cloud.bigquery.Client", lambda **_: FakeBigQuery(totals=[total]))

    code, out, _ = run("totals")

    assert code == 0
    assert out.split() == [
        "tiktok:7301",
        "USD",
        "270",
        "rows",
        "2026-09-04..2026-12-02",
        "spend",
        "12,622.95",
    ]


def test_missing_google_credentials_say_how_to_sign_in(
    run: Main, monkeypatch: pytest.MonkeyPatch
) -> None:
    from google.auth.exceptions import DefaultCredentialsError

    def no_credentials(**_: object) -> FakeBigQuery:
        raise DefaultCredentialsError("Your default credentials were not found.")

    _google_cloud(monkeypatch)
    monkeypatch.setattr("google.cloud.bigquery.Client", no_credentials)

    code, _, err = run("totals")

    assert code == 2
    assert "gcloud auth application-default login" in err


def test_the_demo_lands_the_same_numbers_on_every_machine(run: Main) -> None:
    code, out, _ = run("demo", "--as-of", "2026-12-02", "--days", "90")

    assert code == 0
    assert "8 of 8 accounts loaded" in out
    assert "exchange rates 2026-09-04..2026-12-02: 270 rows" in out
    assert "ok   clients: 3 named" in out
    assert "ok   budgets: 33 months for 3 clients" in out
    totals = {line.split()[0]: line.split()[-1] for line in run("totals")[1].splitlines()}
    assert len(totals) == 8
    # The synthetic data is a function of the seed and the dates; a change here is deliberate.
    assert totals["google_ads:5551230001"] == "900,712.68"


TRANSFORM = str(ROOT / "transform")
# The variables transform/profiles.yml and the sources read.
DBT_SETTINGS = (
    "ADSPEND_WAREHOUSE",
    "ADSPEND_DATA_DIR",
    "ADSPEND_BIGQUERY__PROJECT",
    "ADSPEND_BIGQUERY__LOCATION",
    "ADSPEND_BIGQUERY__LANDING_DATASET",
    "ADSPEND_BIGQUERY__ANALYTICS_DATASET",
)


@pytest.fixture
def dbt(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A dbt in the program's environment that records its arguments and the settings it saw,
    and exits with FAKE_DBT_EXIT; the daily run is checked here, the models by dbt build."""
    bin_dir = tmp_path / "venv-bin"
    bin_dir.mkdir()
    calls = tmp_path / "dbt-calls.jsonl"
    script = bin_dir / "dbt"
    script.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        f"names = {DBT_SETTINGS!r}\n"
        "seen = {name: os.environ.get(name) for name in names}\n"
        f"with open({str(calls)!r}, 'a', encoding='utf-8') as out:\n"
        "    out.write(json.dumps({'args': sys.argv[1:], 'settings': seen}) + '\\n')\n"
        "sys.exit(int(os.environ.get('FAKE_DBT_EXIT', '0')))\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    monkeypatch.setattr(transform, "venv_bin", lambda: bin_dir)
    monkeypatch.setenv("ADSPEND_TRANSFORM_DIR", TRANSFORM)
    return calls


@pytest.fixture
def on_2_december(monkeypatch: pytest.MonkeyPatch) -> None:
    start = Run.start
    monkeypatch.setattr(Run, "start", staticmethod(lambda now=None: start(NOW)))


def _dbt_calls(calls: Path) -> list[dict[str, Any]]:
    if not calls.exists():
        return []
    return [json.loads(line) for line in calls.read_text(encoding="utf-8").splitlines()]


def _live_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    """Live mode; the fake platforms in process stand in for the real hosts."""
    monkeypatch.setenv("ADSPEND_MODE", "live")
    for name in (
        "ADSPEND_GOOGLE_ADS__CLIENT_ID",
        "ADSPEND_GOOGLE_ADS__CLIENT_SECRET",
        "ADSPEND_GOOGLE_ADS__REFRESH_TOKEN",
        "ADSPEND_META__ACCESS_TOKEN",
        "ADSPEND_TIKTOK__ACCESS_TOKEN",
    ):
        monkeypatch.setenv(name, "sandbox")


def _build_as_of(day: str) -> list[str]:
    vars_ = json.dumps({"as_of": day})
    return ["build", "--project-dir", TRANSFORM, "--profiles-dir", TRANSFORM, "--vars", vars_]


@pytest.mark.usefixtures("on_2_december")
def test_daily_lands_synthetic_data_then_builds_the_models_as_of_that_day(
    run: Main, dbt: Path, tmp_path: Path
) -> None:
    code, out, _ = run("daily")

    assert code == 0
    assert "8 of 8 accounts loaded" in out
    # 120 days up to 2 December in Kyiv, for the campaigns and the rates alike.
    assert "exchange rates 2026-08-05..2026-12-02" in out
    assert _landed(tmp_path, "SELECT min(day), max(day) FROM landing_campaign_day") == [
        (date(2026, 8, 5), date(2026, 12, 2))
    ]
    [call] = _dbt_calls(dbt)
    assert call["args"] == _build_as_of("2026-12-02")
    assert call["settings"]["ADSPEND_WAREHOUSE"] == "duckdb"
    assert call["settings"]["ADSPEND_DATA_DIR"] == str(tmp_path / "data")
    assert "ok   clients: 3 named" in out
    assert "ok   budgets: 33 months for 3 clients" in out
    assert _landed(tmp_path, "SELECT count(*) FROM landing_budget") == [(33,)]
    assert _landed(tmp_path, "SELECT count(*) FROM landing_client") == [(3,)]
    assert out.rstrip().endswith("as of 2026-12-02: landing ok, models ok")


def test_daily_reports_as_of_the_day_in_kyiv(
    run: Main, dbt: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    start = Run.start
    # 00:30 on 2 December in Kyiv.
    late = datetime(2026, 12, 1, 22, 30, tzinfo=UTC)
    monkeypatch.setattr(Run, "start", staticmethod(lambda now=None: start(late)))

    code, out, _ = run("daily")

    assert code == 0
    assert "exchange rates 2026-08-05..2026-12-02" in out
    assert [call["args"] for call in _dbt_calls(dbt)] == [_build_as_of("2026-12-02")]


@pytest.mark.usefixtures("on_2_december")
def test_daily_still_builds_the_models_when_an_account_fails(
    run: Main, dbt: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _live_credentials(monkeypatch)

    code, out, _ = run("--accounts", str(_with_unknown_account(tmp_path)), "daily")

    assert code == 1
    assert "FAIL meta:555" in out
    assert len(_dbt_calls(dbt)) == 1
    assert out.rstrip().endswith("landing FAILED, models ok")


def test_daily_fails_when_a_model_or_a_test_fails(
    run: Main, dbt: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_DBT_EXIT", "2")

    code, out, _ = run("daily")

    assert code == 1
    assert out.rstrip().endswith("landing ok, models FAILED")


@pytest.mark.usefixtures("on_2_december")
def test_daily_in_live_mode_fetches_the_rates_and_each_accounts_lookback(
    run: Main, dbt: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _live_credentials(monkeypatch)

    code, out, _ = run("daily")

    assert code == 0
    assert "exchange rates 2026-11-26..2026-12-02" in out
    assert "8 of 8 accounts loaded" in out
    assert [call["args"] for call in _dbt_calls(dbt)] == [_build_as_of("2026-12-02")]


@pytest.mark.usefixtures("on_2_december")
def test_daily_points_dbt_at_the_warehouse_named_in_the_settings_file(
    run: Main, dbt: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    mounted = tmp_path / "adspend.env"
    mounted.write_text(
        "ADSPEND_WAREHOUSE=bigquery\nADSPEND_ARCHIVE=gcs\n"
        "ADSPEND_BIGQUERY__PROJECT=adspend-demo\nADSPEND_BIGQUERY__ANALYTICS_DATASET=reports\n"
        "ADSPEND_GCS__BUCKET=adspend-raw\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("ADSPEND_ENV_FILE", str(mounted))
    warehouse, storage = FakeBigQuery(), FakeStorage()
    monkeypatch.setattr("google.cloud.bigquery.Client", lambda **_: warehouse)
    monkeypatch.setattr("google.cloud.storage.Client", lambda **_: storage)

    code, _, _ = run("daily")

    assert code == 0
    # One per account, one for the rates, one for the clients and one for the budgets.
    targets = [merge.sql.split("`")[1].rsplit(".", 1)[1] for merge in warehouse.merges()]
    assert sorted(set(targets)) == [
        "landing_budget",
        "landing_campaign_day",
        "landing_client",
        "landing_fx_rate",
    ]
    assert len(targets) == 11
    [call] = _dbt_calls(dbt)
    assert {
        name: call["settings"][name] for name in DBT_SETTINGS if name != "ADSPEND_DATA_DIR"
    } == {
        "ADSPEND_WAREHOUSE": "bigquery",
        "ADSPEND_BIGQUERY__PROJECT": "adspend-demo",
        "ADSPEND_BIGQUERY__LOCATION": "US",
        "ADSPEND_BIGQUERY__LANDING_DATASET": "adspend_landing",
        "ADSPEND_BIGQUERY__ANALYTICS_DATASET": "reports",
    }


def test_daily_without_dbt_stops_before_landing_anything(
    run: Main, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(transform, "venv_bin", lambda: tmp_path)
    monkeypatch.setenv("ADSPEND_TRANSFORM_DIR", TRANSFORM)

    code, _, err = run("daily")

    assert code == 2
    assert "needs dbt: uv sync --extra transform" in err
    assert not (tmp_path / "data").exists()


@pytest.mark.parametrize(
    ("budgets", "message"),
    [
        ("client_id,month,budget_uah\nkvitka,2026-12-02,1\n", "budgets.csv, line 2: month"),
        (None, "cannot read the budgets file"),
    ],
)
def test_daily_with_a_broken_budgets_file_stops_before_landing_anything(
    run: Main,
    dbt: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    budgets: str | None,
    message: str,
) -> None:
    path = tmp_path / "budgets.csv"
    if budgets is not None:
        path.write_text(budgets, encoding="utf-8")
    monkeypatch.setenv("ADSPEND_BUDGETS_FILE", str(path))

    code, out, err = run("daily")

    assert code == 2
    assert message in err
    assert out == ""
    assert not (tmp_path / "data").exists()
    assert _dbt_calls(dbt) == []


def test_daily_without_the_dbt_project_names_the_setting(
    run: Main, dbt: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("ADSPEND_TRANSFORM_DIR", str(tmp_path / "nowhere"))

    code, _, err = run("daily")

    assert code == 2
    assert "no dbt project in" in err
    assert "ADSPEND_TRANSFORM_DIR" in err
    assert _dbt_calls(dbt) == []


def test_dbt_is_looked_up_beside_this_interpreter() -> None:
    assert transform.venv_bin() == Path(sys.executable).parent
    # The development environment installs the transform extra, so its dbt is there.
    assert shutil.which("dbt", path=str(transform.venv_bin())) is not None


APP_URL = "https://app.test"
KVITKA_IN_THE_APP = {
    "clients": [
        {
            "id": "kvitka",
            "name": "Kvitka Flowers",
            "accounts": [
                {
                    "platform": "meta",
                    "account_id": "1023456789012341",
                    "name": "Kvitka | Meta",
                    "currency": "UAH",
                    "timezone": "Europe/Kyiv",
                    "lookback_days": None,
                    "conversions": None,
                }
            ],
        }
    ]
}
KVITKA_BUDGET = {
    "budgets": [{"client_id": "kvitka", "month": "2026-12-01", "budget_uah": "650000"}]
}
RECEIPT = {"clients": 1, "unknown_clients": [], "alerts": {"opened": 1, "resolved": 0, "open": 1}}
DELIVERED = {"delivering": True, "sent": 1, "given_up": 0, "waiting": 0, "problem": ""}
WAITING = {
    "delivering": True,
    "sent": 0,
    "given_up": 0,
    "waiting": 1,
    "problem": "Telegram answered 400: Bad Request: chat not found",
}
_PACING_TABLE = """
CREATE TABLE analytics.main.client_pacing AS
SELECT 'kvitka' AS client_id, DATE '{month}' AS month, DATE '{day}' AS through_day,
    {elapsed}::BIGINT AS days_elapsed, {days}::BIGINT AS days_in_month,
    650000.000000::DECIMAL(38, 6) AS budget_uah, 25000.50::DECIMAL(38, 2) AS spend_to_date_uah,
    20967.74::DOUBLE AS expected_to_date_uah, 1.192::DOUBLE AS pacing,
    775015.50::DOUBLE AS projected_spend_uah, 'over' AS status
"""


def _models_built_through(tmp_path: Path, day: str) -> None:
    """client_pacing as dbt would have left it; the fake dbt builds nothing."""
    through = date.fromisoformat(day)
    sql = _PACING_TABLE.format(
        month=through.replace(day=1),
        day=through,
        elapsed=through.day,
        days=calendar.monthrange(through.year, through.month)[1],
    )
    (tmp_path / "data").mkdir(exist_ok=True)
    with duckdb.connect(str(tmp_path / "data" / "analytics.duckdb")) as db:
        db.execute(sql)


@pytest.fixture
def app(monkeypatch: pytest.MonkeyPatch) -> FakeApp:
    """The app at APP_URL with kvitka and its budget, accepting the day's pacing."""
    fake = FakeApp(
        {
            "/api/v1/clients": [json_response(200, KVITKA_IN_THE_APP)],
            "/api/v1/budgets": [json_response(200, KVITKA_BUDGET)],
            "/api/v1/pacing/2026-12-01": [json_response(200, RECEIPT)],
            "/api/v1/alerts/deliver": [json_response(200, DELIVERED)],
        }
    )

    def client(settings: Settings) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(fake), timeout=10)

    monkeypatch.setattr(wiring, "http_client", client)
    monkeypatch.setenv("ADSPEND_APP__URL", APP_URL)
    monkeypatch.setenv("ADSPEND_APP__TOKEN", "local-app-token")
    return fake


@pytest.mark.usefixtures("on_2_december")
def test_daily_with_the_app_lands_its_clients_and_budgets_and_sends_the_pacing(
    run: Main, dbt: Path, app: FakeApp, tmp_path: Path
) -> None:
    _models_built_through(tmp_path, "2026-12-01")

    code, out, _ = run("daily")

    assert code == 0, out
    assert "1 of 1 accounts loaded" in out
    assert "ok   budgets: 1 months for 1 clients" in out
    assert (
        "ok   pacing through 2026-12-01: 1 clients sent to the app; "
        "alerts 1 opened, 0 resolved, 1 open"
    ) in out
    assert "ok   alerts: 1 delivered" in out
    assert out.rstrip().endswith("landing ok, models ok, pacing ok, alerts ok")
    assert _landed(tmp_path, "SELECT DISTINCT client_id FROM landing_campaign_day") == [("kvitka",)]
    assert _landed(tmp_path, "SELECT client_id, month, budget_micros FROM landing_budget") == [
        ("kvitka", date(2026, 12, 1), 650_000_000_000)
    ]
    assert [(r.method, r.url.path) for r in app.requests] == [
        ("GET", "/api/v1/clients"),
        ("GET", "/api/v1/budgets"),
        ("PUT", "/api/v1/pacing/2026-12-01"),
        ("POST", "/api/v1/alerts/deliver"),
    ]
    assert {r.headers["Authorization"] for r in app.requests} == {"Bearer local-app-token"}
    (sent,) = json.loads(app.requests[-2].content)["rows"]
    assert (sent["client_id"], sent["spend_to_date_uah"], sent["pacing"]) == (
        "kvitka",
        "25000.50",
        "1.192",
    )


@pytest.fixture
def pauses(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The daily run's waits between its requests to deliver, recorded instead of waited."""
    waits: list[float] = []
    monkeypatch.setattr(loading, "pause", waits.append)
    return waits


@pytest.mark.usefixtures("on_2_december")
def test_daily_asks_again_while_alerts_wait_waiting_longer_each_time(
    run: Main, dbt: Path, app: FakeApp, tmp_path: Path, pauses: list[float]
) -> None:
    _models_built_through(tmp_path, "2026-12-01")
    app.answers["/api/v1/alerts/deliver"] = [
        json_response(200, WAITING),
        json_response(200, WAITING),
        json_response(200, DELIVERED),
    ]

    code, out, _ = run("daily")

    assert code == 0, out
    assert pauses == [60.0, 120.0]
    assert "ok   alerts: 1 delivered" in out
    assert out.rstrip().endswith("pacing ok, alerts ok")


@pytest.mark.usefixtures("on_2_december")
def test_daily_fails_when_alerts_still_wait_after_its_last_try(
    run: Main, dbt: Path, app: FakeApp, tmp_path: Path, pauses: list[float]
) -> None:
    _models_built_through(tmp_path, "2026-12-01")
    app.answers["/api/v1/alerts/deliver"] = [json_response(200, WAITING)]

    code, out, _ = run("daily")

    assert code == 1
    assert pauses == [60.0, 120.0, 240.0]
    assert [r.url.path for r in app.requests].count("/api/v1/alerts/deliver") == 4
    assert (
        "FAIL alerts: 0 delivered, 1 waiting, 0 given up: Telegram answered 400: Bad Request: "
        "chat not found; the next run tries the waiting ones again"
    ) in out
    assert out.rstrip().endswith("pacing ok, alerts FAILED")


@pytest.mark.parametrize(
    ("answer", "line", "code"),
    [
        (
            json_response(200, DELIVERED | {"delivering": False, "sent": 0}),
            "ok   alerts: the app keeps them on its pages",
            0,
        ),
        (
            json_response(503, {"error": "starting"}),
            "FAIL alerts: the app: HTTP 503 on POST /api/v1/alerts/deliver: starting",
            1,
        ),
        (
            json_response(200, WAITING | {"waiting": 0, "given_up": 1}),
            "FAIL alerts: 0 delivered, 0 waiting, 1 given up: Telegram answered 400: Bad Request: "
            "chat not found; docs/runbooks/alerts.md sends them again",
            1,
        ),
        (
            json_response(200, {"delivering": True}),
            "FAIL alerts: the app: unexpected answer to POST /api/v1/alerts/deliver",
            1,
        ),
    ],
)
@pytest.mark.usefixtures("on_2_december")
@pytest.mark.usefixtures("dbt")
def test_daily_says_what_became_of_the_alerts_without_waiting(
    run: Main,
    app: FakeApp,
    tmp_path: Path,
    pauses: list[float],
    monkeypatch: pytest.MonkeyPatch,
    answer: httpx.Response,
    line: str,
    code: int,
) -> None:
    _models_built_through(tmp_path, "2026-12-01")
    app.answers["/api/v1/alerts/deliver"] = [answer]
    monkeypatch.setenv("ADSPEND_RETRY_ATTEMPTS", "1")

    result, out, _ = run("daily")

    assert result == code, out
    assert line in out
    assert pauses == []


@pytest.mark.usefixtures("on_2_december")
def test_daily_lands_nothing_when_the_app_cannot_be_reached(
    run: Main, dbt: Path, app: FakeApp, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app.answers["/api/v1/clients"] = [json_response(503, {"error": "starting"})]
    monkeypatch.setenv("ADSPEND_RETRY_ATTEMPTS", "1")

    code, out, _ = run("daily")

    assert code == 1
    assert "FAIL clients and budgets: the app: HTTP 503 on GET /api/v1/clients: starting" in out
    assert out.rstrip().endswith("landing FAILED, nothing to build")
    assert not (tmp_path / "data").exists()
    assert _dbt_calls(dbt) == []


@pytest.mark.usefixtures("on_2_december")
def test_daily_sends_no_pacing_when_the_models_failed(
    run: Main, dbt: Path, app: FakeApp, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _models_built_through(tmp_path, "2026-12-01")
    monkeypatch.setenv("FAKE_DBT_EXIT", "1")

    code, out, _ = run("daily")

    assert code == 1
    assert "skip pacing through 2026-12-01: the models failed" in out
    assert out.rstrip().endswith("models FAILED, pacing not sent")
    assert all(request.method == "GET" for request in app.requests)


@pytest.mark.usefixtures("on_2_december")
def test_daily_sends_no_pacing_for_another_day_than_yesterday(
    run: Main, dbt: Path, app: FakeApp, tmp_path: Path
) -> None:
    _models_built_through(tmp_path, "2026-11-30")

    code, out, _ = run("daily")

    assert code == 1
    assert (
        "FAIL pacing through 2026-12-01: client_pacing is through 2026-11-30, not 2026-12-01"
    ) in out
    assert out.rstrip().endswith("models ok, pacing FAILED")
    assert all(request.method == "GET" for request in app.requests)


@pytest.mark.usefixtures("on_2_december")
def test_clients_the_app_does_not_know_are_named(
    run: Main, dbt: Path, app: FakeApp, tmp_path: Path
) -> None:
    _models_built_through(tmp_path, "2026-12-01")
    receipt = {**RECEIPT, "unknown_clients": ["gone-client"]}
    app.answers["/api/v1/pacing/2026-12-01"] = [json_response(200, receipt)]

    code, out, _ = run("daily")

    assert code == 0
    assert "the app does not know gone-client" in out


def test_the_accounts_option_and_the_app_cannot_both_name_the_clients(
    run: Main, app: FakeApp
) -> None:
    code, _, err = run("--accounts", str(SYNTHETIC_ACCOUNTS), "accounts")

    assert code == 2
    assert "--accounts and ADSPEND_APP__URL both say where the clients come from" in err
    assert app.requests == []


def test_budgets_from_the_app_replace_the_landed_ones(
    run: Main, app: FakeApp, tmp_path: Path
) -> None:
    code, out, _ = run("budgets")

    assert code == 0
    assert out.splitlines() == ["ok   clients: 1 named", "ok   budgets: 1 months for 1 clients"]
    assert [r.url.path for r in app.requests] == ["/api/v1/clients", "/api/v1/budgets"]


@pytest.mark.usefixtures("on_2_december")
def test_pacing_the_app_refuses_fails_the_run_with_its_reason(
    run: Main, dbt: Path, app: FakeApp, tmp_path: Path
) -> None:
    _models_built_through(tmp_path, "2026-12-01")
    refusal = json_response(400, {"error": "kvitka: days_elapsed is 1, not 2"})
    app.answers["/api/v1/pacing/2026-12-01"] = [refusal]

    code, out, _ = run("daily")

    assert code == 1
    assert "FAIL pacing through 2026-12-01: the app: HTTP 400 on PUT" in out
    assert "days_elapsed is 1, not 2" in out


@pytest.mark.usefixtures("on_2_december")
def test_daily_on_bigquery_sends_the_pacing_bigquery_built(
    run: Main, dbt: Path, app: FakeApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    pacing = {
        "client_id": "kvitka",
        "month": date(2026, 12, 1),
        "through_day": date(2026, 12, 1),
        "days_elapsed": 1,
        "days_in_month": 31,
        "budget_uah": None,
        "spend_to_date_uah": Decimal("100.00"),
        "expected_to_date_uah": None,
        "pacing": None,
        "projected_spend_uah": Decimal("3100.00"),
        "status": "no_budget",
    }
    warehouse, storage = FakeBigQuery(pacing=[pacing]), FakeStorage()
    monkeypatch.setattr("google.cloud.bigquery.Client", lambda **_: warehouse)
    monkeypatch.setattr("google.cloud.storage.Client", lambda **_: storage)
    for name, value in {
        "ADSPEND_WAREHOUSE": "bigquery",
        "ADSPEND_ARCHIVE": "gcs",
        "ADSPEND_BIGQUERY__PROJECT": "adspend-demo",
        "ADSPEND_GCS__BUCKET": "adspend-raw",
    }.items():
        monkeypatch.setenv(name, value)

    code, out, _ = run("daily")

    assert code == 0, out
    assert any("adspend_analytics.client_pacing" in s.sql for s in warehouse.statements)
    (sent,) = json.loads(app.requests[-2].content)["rows"]
    assert (sent["status"], sent["budget_uah"]) == ("no_budget", None)
