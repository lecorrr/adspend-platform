"""The app's tests run against a real Postgres, ADSPEND_TEST_DATABASE_URL. Without one they are
skipped on a laptop, and in CI that is an error: there the database is part of the pipeline.

Users get no usable password unless a test signs in through the form: force_login is enough
everywhere else, and Argon2 is slow on purpose.
"""

import calendar
import os
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from django.contrib.auth.models import Group, User

from adspend.core.pacing import PacingRow, PacingStatus
from adspend.web.api import views
from adspend.web.clients.models import AdAccount, Client, MonthlyBudget
from adspend.web.clients.roles import LEADS, MANAGERS, VIEWERS

DAY = date(2026, 12, 2)
MONTH = date(2026, 12, 1)
_HERE = Path(__file__).parent
# What each status looks like on 2 December for a budget of 650 000.
_SPEND = {
    PacingStatus.ON_TRACK: (Decimal("41000.00"), Decimal("0.978")),
    PacingStatus.OVER: (Decimal("60000.00"), Decimal("1.431")),
    PacingStatus.UNDER: (Decimal("10000.00"), Decimal("0.238")),
    PacingStatus.NO_BUDGET: (Decimal("700.00"), None),
}


# Last, after -m has deselected what will not run: a job that selects other tests alone, such as
# the billing job's `-m erpnext`, needs no database.
@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if os.environ.get("ADSPEND_TEST_DATABASE_URL"):
        return
    ours = [item for item in items if item.path.is_relative_to(_HERE)]
    if not ours:
        return
    if os.environ.get("CI"):
        raise pytest.UsageError("ADSPEND_TEST_DATABASE_URL is not set; the app's tests need it")
    skip = pytest.mark.skip(reason="set ADSPEND_TEST_DATABASE_URL to run the app's tests")
    for item in ours:
        item.add_marker(skip)


def pacing_row(
    client_id: str = "kvitka",
    status: PacingStatus = PacingStatus.ON_TRACK,
    through_day: date = DAY,
) -> PacingRow:
    """A consistent row for the client and day, with amounts that fit the status."""
    spend, pacing = _SPEND[status]
    budgeted = status is not PacingStatus.NO_BUDGET
    days = calendar.monthrange(through_day.year, through_day.month)[1]
    return PacingRow(
        client_id=client_id,
        month=through_day.replace(day=1),
        through_day=through_day,
        days_elapsed=through_day.day,
        days_in_month=days,
        budget_uah=Decimal("650000.00") if budgeted else None,
        spend_to_date_uah=spend,
        expected_to_date_uah=Decimal("41935.48") if budgeted else None,
        pacing=pacing,
        projected_spend_uah=(spend * days / through_day.day).quantize(Decimal("0.01")),
        status=status,
    )


def _user(username: str, role: str | None) -> User:
    user = User.objects.create_user(username)
    if role:
        user.groups.add(Group.objects.get(name=role))
    return user


@pytest.fixture(autouse=True)
def fresh_health_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    # The health check keeps the newest pacing day it read; no test may see another's database.
    monkeypatch.setattr(views, "newest_pacing_day", views.NewestPacingDay())


@pytest.fixture
def viewer(db: None) -> User:
    return _user("vera", VIEWERS)


@pytest.fixture
def manager(db: None) -> User:
    return _user("max", MANAGERS)


@pytest.fixture
def other_manager(db: None) -> User:
    return _user("olena", MANAGERS)


@pytest.fixture
def lead(db: None) -> User:
    return _user("lida", LEADS)


@pytest.fixture
def kvitka(manager: User) -> Client:
    """Managed by `manager`, with a Meta account and a December budget."""
    client = Client.objects.create(slug="kvitka", name="Kvitka Flowers", account_manager=manager)
    AdAccount.objects.create(
        client=client,
        platform="meta",
        account_id="1023456789012341",
        name="Kvitka | Meta",
        currency="UAH",
        timezone="Europe/Kyiv",
    )
    MonthlyBudget.objects.create(client=client, month=MONTH, amount_uah=Decimal("650000.00"))
    return client


@pytest.fixture
def nordic(other_manager: User) -> Client:
    """Managed by `other_manager`, with a Google Ads account and no budget."""
    client = Client.objects.create(
        slug="nordic-gear", name="Nordic Gear", account_manager=other_manager
    )
    AdAccount.objects.create(
        client=client,
        platform="google_ads",
        account_id="5551230002",
        name="Nordic Gear | Google Ads",
        currency="EUR",
        timezone="Europe/Warsaw",
    )
    return client
