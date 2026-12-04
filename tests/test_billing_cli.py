from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import duckdb
import httpx
import pytest

from adspend import cli, wiring
from adspend.core.models import Run
from adspend.settings import Settings
from tests.erpnext_fake import FakeFrappe
from tests.support import SYNTHETIC_ACCOUNTS, FakeApp, json_response

Main = Callable[..., tuple[int, str, str]]
ERPNEXT = "https://erp.test"
APP = "https://app.test"
# client_billing_months as dbt builds it, through 3 December: November has settled.
_BILLING_TABLE = """
CREATE SCHEMA analytics;
CREATE TABLE analytics.analytics.client_billing_months AS
SELECT * FROM (VALUES
    ('kvitka', 'google_ads', DATE '2026-11-01', 315801.51::DECIMAL(38, 2), DATE '{through}'),
    ('kvitka', 'meta', DATE '2026-11-01', 214858.78::DECIMAL(38, 2), DATE '{through}'),
    ('nordic-gear', 'meta', DATE '2026-11-01', 854700.30::DECIMAL(38, 2), DATE '{through}'),
    ('newcomer', 'meta', DATE '2026-11-01', 700.00::DECIMAL(38, 2), DATE '{through}'),
    ('kvitka', 'meta', DATE '2026-12-01', 15000.00::DECIMAL(38, 2), DATE '{through}')
) AS t(client_id, platform, month, spend_uah, through_day)
"""


@pytest.fixture
def frappe(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeFrappe:
    """ERPNext at ERPNEXT with an administrator's key, the models built through 3 December, and
    `adspend` reading the synthetic accounts file."""
    fake = FakeFrappe()
    app = FakeApp({})

    def client(settings: Settings) -> httpx.AsyncClient:
        def route(request: httpx.Request) -> httpx.Response:
            return app(request) if request.url.host == "app.test" else fake.handle(request)

        return httpx.AsyncClient(transport=httpx.MockTransport(route), timeout=10)

    monkeypatch.setattr(wiring, "http_client", client)
    fake.app = app  # type: ignore[attr-defined]
    for name, value in {
        "ADSPEND_DATA_DIR": str(tmp_path / "data"),
        "ADSPEND_ACCOUNTS_FILE": str(SYNTHETIC_ACCOUNTS),
        "ADSPEND_ERPNEXT__URL": ERPNEXT,
        "ADSPEND_ERPNEXT__COMPANY": "Adspend Agency",
        "ADSPEND_ERPNEXT__ADMIN_API_KEY": "admin-key",
        "ADSPEND_ERPNEXT__ADMIN_API_SECRET": "admin-secret",
    }.items():
        monkeypatch.setenv(name, value)
    _models_built_through(tmp_path, "2026-12-03")
    return fake


def _models_built_through(tmp_path: Path, day: str) -> None:
    (tmp_path / "data").mkdir(exist_ok=True)
    path = tmp_path / "data" / "analytics.duckdb"
    path.unlink(missing_ok=True)
    with duckdb.connect(str(path)) as db:
        db.execute(_BILLING_TABLE.format(through=day))


@pytest.fixture
def run(capsys: pytest.CaptureFixture[str]) -> Main:
    def main(*args: str) -> tuple[int, str, str]:
        code = cli.main(list(args))
        out, err = capsys.readouterr()
        return code, out, err

    return main


@pytest.fixture
def billing_user(
    frappe: FakeFrappe, run: Main, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """ERPNext set up, and the billing user's key from its file in the environment, as the
    guide says to do."""
    code, _, err = run("erpnext", "setup")
    assert code == 0, err
    for line in (tmp_path / "data" / "erpnext-billing.env").read_text().splitlines():
        name, value = line.split("=", 1)
        monkeypatch.setenv(name, value)


def test_setup_writes_the_billing_users_key_for_its_owner_alone_and_never_shows_it(
    run: Main, frappe: FakeFrappe, tmp_path: Path
) -> None:
    code, out, _ = run("erpnext", "setup")

    key_file = tmp_path / "data" / "erpnext-billing.env"
    assert code == 0
    assert key_file.stat().st_mode & 0o777 == 0o600
    lines = key_file.read_text().splitlines()
    assert [line.split("=")[0] for line in lines] == [
        "ADSPEND_ERPNEXT__API_KEY",
        "ADSPEND_ERPNEXT__API_SECRET",
    ]
    for line in lines:
        assert line.split("=")[1] not in out
    assert "ok   user adspend-billing@example.com: created" in out
    assert f"written to {key_file}, readable by you alone" in out


def test_setup_again_keeps_the_key_unless_asked_for_a_new_one(
    run: Main, frappe: FakeFrappe, tmp_path: Path
) -> None:
    run("erpnext", "setup")
    key_file = tmp_path / "data" / "erpnext-billing.env"
    first = key_file.read_text()
    key_file.chmod(0o644)

    _, kept, _ = run("erpnext", "setup")
    code, _, _ = run("erpnext", "setup", "--new-key")

    assert "it has one; --new-key gives it another" in kept
    assert code == 0
    assert key_file.read_text() != first
    assert key_file.stat().st_mode & 0o777 == 0o600


def test_setup_without_an_administrators_key_names_what_is_missing(
    run: Main, frappe: FakeFrappe, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ADSPEND_ERPNEXT__ADMIN_API_SECRET")

    code, _, err = run("erpnext", "setup")

    assert code == 2
    assert "Setting ERPNext up needs ADSPEND_ERPNEXT__ADMIN_API_SECRET" in err
    assert "docs/setup/erpnext.md" in err


def test_setup_that_cannot_write_the_key_says_how_to_get_another(
    run: Main, frappe: FakeFrappe, tmp_path: Path
) -> None:
    (tmp_path / "data" / "erpnext-billing.env").mkdir()

    code, _, err = run("erpnext", "setup")

    assert code == 2
    assert "cannot write the billing user's key to" in err
    assert "--new-key" in err


@pytest.mark.usefixtures("billing_user")
def test_a_dry_run_shows_the_statements_and_sends_nothing(run: Main, frappe: FakeFrappe) -> None:
    sent = len(frappe.requests)

    code, out, _ = run("bill", "--month", "2026-11", "--dry-run")

    assert code == 0
    assert len(frappe.requests) == sent
    assert "skip newcomer         no billing terms; spent 700.00 UAH" in out
    assert "skip demo-store       no spend in November 2026" in out
    assert "kvitka           Kvitka Flowers, due 2026-12-10: 596,992.83 UAH" in out
    assert "fee          66,332.54  Agency fee, November 2026: 12.5% of 530,660.29" in out
    assert out.rstrip().endswith("November 2026: 2 statements; dry run, nothing sent")


@pytest.mark.usefixtures("billing_user")
def test_bill_makes_the_drafts_and_running_it_again_changes_nothing(
    run: Main, frappe: FakeFrappe
) -> None:
    code, out, _ = run("bill", "--month", "2026-11")
    _, again, _ = run("bill", "--month", "2026-11")

    assert code == 0
    assert "ok   kvitka           created ACC-SINV-2026-00001, 596,992.83 UAH" in out
    assert "ok   nordic-gear      created ACC-SINV-2026-00002, 85,470.03 UAH" in out
    assert out.rstrip().endswith("November 2026: 2 statements, 2 created; 2 clients skipped")
    assert again.rstrip().endswith("2 statements, 2 unchanged; 2 clients skipped")
    assert {invoice["customer"] for invoice in frappe.invoices()} == {
        "Kvitka Flowers",
        "Nordic Gear",
    }


@pytest.mark.usefixtures("billing_user")
def test_bill_marks_what_needs_a_person_and_fails_on_what_failed(
    run: Main, frappe: FakeFrappe
) -> None:
    run("bill", "--month", "2026-11")
    frappe.submit("ACC-SINV-2026-00001")
    frappe.edit("Sales Invoice", "ACC-SINV-2026-00002", remarks="checked")
    frappe.failures["GET /api/v2/document/Sales Invoice"] = httpx.Response(
        417, json={"errors": [{"type": "ValidationError", "message": "Something broke"}]}
    )

    code, out, _ = run("bill", "--month", "2026-11")

    assert code == 1
    assert "FAIL kvitka           failed: ERPNext: HTTP 417 on GET /document/Sales Invoice" in out
    assert "NOTE nordic-gear      edited ACC-SINV-2026-00002: Administrator saved it last" in out
    assert out.rstrip().endswith("2 statements, 1 edited, 1 failed; 2 clients skipped")


@pytest.mark.usefixtures("billing_user")
def test_bill_defaults_to_last_month_in_kyiv(
    run: Main, frappe: FakeFrappe, monkeypatch: pytest.MonkeyPatch
) -> None:
    start = Run.start
    # 00:30 on 1 December in Kyiv is still 30 November in UTC.
    monkeypatch.setattr(
        Run,
        "start",
        staticmethod(lambda now=None: start(datetime(2026, 11, 30, 22, 30, tzinfo=UTC))),
    )

    code, out, _ = run("bill", "--dry-run")

    assert code == 0
    assert out.rstrip().endswith("November 2026: 2 statements; dry run, nothing sent")


@pytest.mark.usefixtures("billing_user")
def test_a_month_that_has_not_settled_is_not_billed(
    run: Main, frappe: FakeFrappe, tmp_path: Path
) -> None:
    _models_built_through(tmp_path, "2026-12-02")

    code, _, err = run("bill", "--month", "2026-11")

    assert code == 2
    assert err.strip() == (
        "error: November 2026 has not settled: the warehouse runs through 2026-12-02, and "
        "billing waits until it runs through 2026-12-03, 3 days after the month, because the "
        "platforms revise recent days"
    )
    assert frappe.invoices() == []


@pytest.mark.usefixtures("billing_user")
def test_bill_takes_the_terms_from_the_app_when_it_has_one(
    run: Main, frappe: FakeFrappe, monkeypatch: pytest.MonkeyPatch
) -> None:
    app: FakeApp = frappe.app  # type: ignore[attr-defined]
    app.answers["/api/v1/billing-terms"] = [
        json_response(
            200,
            {
                "clients": [
                    {
                        "id": "newcomer",
                        "name": "Newcomer",
                        "billing": {"fee_percent": "20", "invoices_spend": False},
                    }
                ]
            },
        )
    ]
    monkeypatch.setenv("ADSPEND_APP__URL", APP)
    monkeypatch.setenv("ADSPEND_APP__TOKEN", "local-app-token")

    code, out, _ = run("bill", "--month", "2026-11", "--dry-run")

    assert code == 0
    assert "newcomer         Newcomer, due 2026-12-10: 140.00 UAH" in out
    assert out.rstrip().endswith("November 2026: 1 statement; dry run, nothing sent")
    assert "skip kvitka           no billing terms; spent 530,660.29 UAH" in out
    (request,) = app.requests
    assert request.headers["authorization"] == "Bearer local-app-token"


def test_bill_without_the_billing_users_key_names_what_is_missing(
    run: Main, frappe: FakeFrappe
) -> None:
    code, _, err = run("bill", "--month", "2026-11")

    assert code == 2
    assert "Billing needs ADSPEND_ERPNEXT__API_KEY, ADSPEND_ERPNEXT__API_SECRET" in err


@pytest.mark.parametrize("month", ["2026-13", "November", "2026-11-01"])
def test_a_month_is_year_and_month(run: Main, month: str) -> None:
    with pytest.raises(SystemExit):
        run("bill", "--month", month)
