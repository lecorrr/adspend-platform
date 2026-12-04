import gzip
import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import cast

import duckdb
import pytest

from adspend.core.dates import DateWindow, trailing_window
from adspend.core.models import Budget, Client, FxRate, JsonValue, RawPage, Run
from adspend.core.platforms import Platform
from adspend.storage.duckdb_landing import DuckDBLanding
from adspend.storage.raw_archive import LocalRawArchive
from tests.support import AS_OF, NOW, make_account, make_day

RUN = Run(id="20261202T093000Z-00000001", started_at=NOW)
WEEK = trailing_window(AS_OF, 7)


def _page(body: JsonValue) -> RawPage:
    return RawPage(
        method="GET",
        path="/v26.0/act_1/insights",
        params={"after": "x"},
        status=200,
        received_at=NOW,
        body=body,
    )


def test_the_archive_keeps_every_page_exactly_as_received(tmp_path: Path) -> None:
    archive = LocalRawArchive(tmp_path / "raw")
    pages = [_page({"spend": Decimal("0.10"), "n": 1}), _page({"data": []})]

    location = archive.write(RUN, "meta/123", WEEK, pages)

    path = Path(location)
    assert path == tmp_path / "raw/meta/123/2026-11-26_2026-12-02" / f"{RUN.id}.jsonl.gz"
    with gzip.open(path, "rt", encoding="utf-8") as lines:
        records = [json.loads(line) for line in lines]
    assert [r["body"] for r in records] == [{"spend": "0.10", "n": 1}, {"data": []}]
    assert records[0]["received_at"] == NOW.isoformat()
    assert records[0]["params"] == {"after": "x"}
    assert list(path.parent.iterdir()) == [path]


def test_a_failed_archive_write_leaves_no_file(tmp_path: Path) -> None:
    # A date is not JSON: something upstream would have had to go wrong.
    pages = [_page({"data": []}), _page(cast("JsonValue", {"day": AS_OF}))]

    with pytest.raises(TypeError, match="cannot archive a date"):
        LocalRawArchive(tmp_path).write(RUN, "x", WEEK, pages)
    assert [p for p in tmp_path.rglob("*") if p.is_file()] == []


@pytest.fixture
def landing(tmp_path: Path) -> DuckDBLanding:
    return DuckDBLanding(tmp_path / "db" / "landing.duckdb")


def test_replacing_a_window_twice_keeps_one_copy_of_each_row(landing: DuckDBLanding) -> None:
    account = make_account()
    rows = [make_day(account, day=day, spend_micros=1_000_000) for day in WEEK.each_day()]

    with landing:
        assert landing.replace_window(RUN, account, WEEK, rows) == 7
        assert landing.replace_window(RUN, account, WEEK, rows) == 7
        (total,) = landing.totals()
    assert (total.platform, total.account_id, total.currency) == ("meta", account.account_id, "USD")
    assert (total.rows, total.first_day, total.last_day) == (7, WEEK.start, WEEK.end)
    assert total.spend_micros == 7_000_000


def test_replacing_a_window_drops_rows_the_platform_no_longer_reports(
    landing: DuckDBLanding,
) -> None:
    account = make_account()
    old = [make_day(account, day=d, campaign_id=c) for d in WEEK.each_day() for c in ("1", "2")]
    new = [make_day(account, day=d, campaign_id="1") for d in WEEK.each_day()]

    with landing:
        landing.replace_window(RUN, account, WEEK, old)
        landing.replace_window(RUN, account, WEEK, new)
        assert landing.totals()[0].rows == 7


def test_only_the_window_and_the_account_are_replaced(landing: DuckDBLanding) -> None:
    account = make_account()
    other = make_account(platform=Platform.TIKTOK)
    earlier = DateWindow(WEEK.start - timedelta(days=7), WEEK.start - timedelta(days=1))

    with landing:
        landing.replace_window(
            RUN, account, earlier, [make_day(account, day=d) for d in earlier.each_day()]
        )
        landing.replace_window(RUN, other, WEEK, [make_day(other, day=d) for d in WEEK.each_day()])
        landing.replace_window(
            RUN, account, WEEK, [make_day(account, day=d) for d in WEEK.each_day()]
        )
        landing.replace_window(RUN, account, WEEK, [])

        assert [(t.platform, t.rows) for t in landing.totals()] == [("meta", 7), ("tiktok", 7)]


def test_a_failed_replace_leaves_the_previous_rows(landing: DuckDBLanding) -> None:
    account = make_account()
    good = [make_day(account, day=d) for d in WEEK.each_day()]
    repeated = [make_day(account), make_day(account)]

    with landing:
        landing.replace_window(RUN, account, WEEK, good)
        with pytest.raises(duckdb.ConstraintException):
            landing.replace_window(RUN, account, WEEK, repeated)
        assert landing.totals()[0].rows == 7


def test_the_schema_is_migrated_once(tmp_path: Path) -> None:
    path = tmp_path / "landing.duckdb"
    DuckDBLanding(path).close()
    with DuckDBLanding(path):
        pass

    with duckdb.connect(str(path), read_only=True) as db:
        assert db.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall() == [
            ("0001_landing_tables",),
            ("0002_budgets",),
            ("0003_clients",),
        ]


def test_the_clients_names_are_replaced_as_a_whole(landing: DuckDBLanding, tmp_path: Path) -> None:
    with landing:
        assert (
            landing.replace_clients(RUN, [Client("a", "Alpha", ()), Client("b", "Beta", ())]) == 2
        )
        assert landing.replace_clients(RUN, [Client("b", "Бета", ())]) == 1

    with duckdb.connect(str(tmp_path / "db" / "landing.duckdb"), read_only=True) as db:
        stored = db.execute("SELECT client_id, client_name, run_id FROM landing_client").fetchall()
    assert stored == [("b", "Бета", RUN.id)]


def test_a_failed_clients_replace_leaves_the_previous_names(
    landing: DuckDBLanding, tmp_path: Path
) -> None:
    with landing:
        landing.replace_clients(RUN, [Client("a", "Alpha", ())])
        with pytest.raises(duckdb.ConstraintException):
            landing.replace_clients(RUN, [Client("b", "Beta", ()), Client("b", "Beta", ())])

    with duckdb.connect(str(tmp_path / "db" / "landing.duckdb"), read_only=True) as db:
        assert db.execute("SELECT client_id FROM landing_client").fetchall() == [("a",)]


def test_budgets_are_replaced_as_a_whole(landing: DuckDBLanding, tmp_path: Path) -> None:
    december = [Budget("acme", date(2026, 12, 1), 1_000_000), Budget("beta", date(2026, 12, 1), 0)]

    with landing:
        assert landing.replace_budgets(RUN, december) == 2
        assert landing.replace_budgets(RUN, december[:1]) == 1

    with duckdb.connect(str(tmp_path / "db" / "landing.duckdb"), read_only=True) as db:
        stored = db.execute(
            "SELECT client_id, month, budget_micros, run_id FROM landing_budget"
        ).fetchall()
    assert stored == [("acme", date(2026, 12, 1), 1_000_000, RUN.id)]


def test_no_budgets_empty_the_table(landing: DuckDBLanding) -> None:
    with landing:
        landing.replace_budgets(RUN, [Budget("acme", date(2026, 12, 1), 1)])
        assert landing.replace_budgets(RUN, []) == 0


def test_a_failed_budget_replace_leaves_the_previous_budgets(
    landing: DuckDBLanding, tmp_path: Path
) -> None:
    budget = Budget("acme", date(2026, 12, 1), 1_000_000)

    with landing:
        landing.replace_budgets(RUN, [budget])
        with pytest.raises(duckdb.ConstraintException):
            landing.replace_budgets(RUN, [budget, budget])

    with duckdb.connect(str(tmp_path / "db" / "landing.duckdb"), read_only=True) as db:
        assert db.execute("SELECT count(*) FROM landing_budget").fetchall() == [(1,)]


def test_exchange_rates_are_replaced_by_window(landing: DuckDBLanding, tmp_path: Path) -> None:
    rates = [FxRate(d, c, Decimal("41.5")) for d in WEEK.each_day() for c in ("USD", "EUR")]

    with landing:
        assert landing.replace_fx(RUN, WEEK, rates) == 14
        assert landing.replace_fx(RUN, WEEK, rates[:2]) == 2

    with duckdb.connect(str(tmp_path / "db" / "landing.duckdb"), read_only=True) as db:
        stored = db.execute("SELECT day, currency, uah_per_unit FROM landing_fx_rate").fetchall()
    assert sorted(stored) == [
        (date(2026, 11, 26), "EUR", Decimal("41.500000")),
        (date(2026, 11, 26), "USD", Decimal("41.500000")),
    ]


def test_stored_rows_keep_every_field(landing: DuckDBLanding, tmp_path: Path) -> None:
    account = make_account(currency="UAH")
    row = make_day(account, conversions=1.5, extra={"clicks_all": 30, "actions": {"lead": "2"}})

    with landing:
        landing.replace_window(RUN, account, WEEK, [row])

    with duckdb.connect(str(tmp_path / "db" / "landing.duckdb"), read_only=True) as db:
        (stored,) = db.execute(
            "SELECT client_id, campaign_name, currency, impressions, clicks, spend_micros, "
            "conversions, conversion_value_micros, extra, run_id, epoch(loaded_at) "
            "FROM landing_campaign_day"
        ).fetchall()
    assert stored[:8] == ("acme", "Campaign", "UAH", 1000, 20, 12_340_000, 1.5, 99_000_000)
    assert json.loads(stored[8]) == {"clicks_all": 30, "actions": {"lead": "2"}}
    assert stored[9] == RUN.id
    assert stored[10] > datetime(2026, 1, 1, tzinfo=UTC).timestamp()


def test_a_failed_disk_write_leaves_no_partial_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def disk_full(self: Path, data: bytes) -> int:
        self.touch()
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(Path, "write_bytes", disk_full)

    with pytest.raises(OSError, match="No space left"):
        LocalRawArchive(tmp_path).write(RUN, "x", WEEK, [_page({"data": []})])
    assert [p for p in tmp_path.rglob("*") if p.is_file()] == []
