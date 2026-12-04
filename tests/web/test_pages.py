import re
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from django.contrib.admin.models import LogEntry
from django.contrib.auth.models import User
from django.db import connection
from django.test import Client as Browser
from django.test.utils import CaptureQueriesContext
from pytest_django import DjangoAssertNumQueries

from adspend.core.pacing import PacingStatus
from adspend.web.clients.models import Client, MonthlyBudget
from adspend.web.pacing.alerts import receive_pacing
from adspend.web.pacing.models import PacingAlert
from adspend.web.pages import common
from tests.web.conftest import DAY, MONTH, pacing_row

NOW = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)
PAGES = ["/", "/clients/", "/clients/kvitka/", "/alerts/", "/clients/kvitka/budgets/2026-12/"]

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _december(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(common, "today", lambda: date(2026, 12, 3))
    monkeypatch.setattr(common, "now", lambda: NOW)


def _signed_in(user: User) -> Browser:
    browser = Browser()
    browser.force_login(user)
    return browser


def _off_pace(*clients: Client) -> None:
    rows = tuple(pacing_row(client.slug, PacingStatus.OVER) for client in clients)
    receive_pacing(DAY, rows, NOW)


# Who sees what


@pytest.mark.usefixtures("kvitka")
@pytest.mark.parametrize("path", PAGES)
def test_every_page_asks_to_sign_in_first(path: str) -> None:
    answer = Browser().get(path)

    assert answer.status_code == 302
    assert answer["Location"].startswith("/accounts/login/?next=")


@pytest.mark.usefixtures("kvitka")
@pytest.mark.parametrize("path", PAGES)
def test_an_account_without_a_role_sees_nothing(path: str) -> None:
    answer = _signed_in(User.objects.create_user("nobody")).get(path)

    assert answer.status_code == 403


@pytest.mark.usefixtures("kvitka")
@pytest.mark.parametrize("path", PAGES[:4])
def test_a_viewer_reads_every_page(viewer: User, path: str) -> None:
    assert _signed_in(viewer).get(path).status_code == 200


@pytest.mark.parametrize(
    ("who", "status"),
    [("viewer", 403), ("other_manager", 403), ("manager", 200), ("lead", 200)],
)
@pytest.mark.usefixtures("kvitka")
def test_only_the_clients_manager_or_a_lead_opens_its_budget_form(
    request: pytest.FixtureRequest, who: str, status: int
) -> None:
    browser = _signed_in(request.getfixturevalue(who))

    assert browser.get("/clients/kvitka/budgets/2027-01/").status_code == status
    answer = browser.post("/clients/kvitka/budgets/2027-01/", {"amount_uah": "1"})
    assert answer.status_code == (302 if status == 200 else 403)


@pytest.mark.parametrize(
    "path",
    ["/clients/nobody/", "/clients/nobody/budgets/2026-12/", "/clients/kvitka/budgets/2026-13/"],
)
@pytest.mark.usefixtures("kvitka")
def test_a_client_or_month_that_does_not_exist_is_not_found(lead: User, path: str) -> None:
    assert _signed_in(lead).get(path).status_code == 404


# The pages


def test_the_dashboard_shows_the_latest_days_pacing_and_its_alerts(
    viewer: User, kvitka: Client, nordic: Client
) -> None:
    _off_pace(kvitka)

    page = _signed_in(viewer).get("/").content.decode()

    assert "2 December 2026" in page
    assert "Kvitka Flowers" in page
    assert "650\N{THIN SPACE}000" in page
    assert "143.1\N{NO-BREAK SPACE}%" in page
    assert 'class="status status-over"' in page
    assert "1 alert to look at" in page
    # Nordic Gear has neither a budget nor spend that day, and says so.
    assert "Not in this day's pacing" in page
    assert "Nordic Gear" in page


def test_the_dashboard_before_any_pacing_says_when_it_comes(viewer: User) -> None:
    assert "No pacing yet" in _signed_in(viewer).get("/").content.decode()


def _queries(user: User, path: str) -> int:
    browser = _signed_in(user)
    with CaptureQueriesContext(connection) as captured:
        assert browser.get(path).status_code == 200
    return len(captured.captured_queries)


def _more_clients_off_pace(count: int) -> None:
    for n in range(count):
        client = Client.objects.create(slug=f"client-{n}", name=f"Client {n}")
        MonthlyBudget.objects.create(client=client, month=MONTH, amount_uah=Decimal(1))
    rows = tuple(pacing_row(client.slug, PacingStatus.OVER) for client in Client.objects.all())
    receive_pacing(DAY, rows, NOW)


@pytest.mark.parametrize("path", ["/", "/clients/", "/alerts/"])
def test_a_list_asks_as_many_queries_for_ten_clients_as_for_one(
    viewer: User, kvitka: Client, path: str
) -> None:
    _off_pace(kvitka)
    one = _queries(viewer, path)

    _more_clients_off_pace(10)

    assert _queries(viewer, path) == one


def test_the_dashboard_asks_eight_queries(
    viewer: User, kvitka: Client, django_assert_num_queries: DjangoAssertNumQueries
) -> None:
    _off_pace(kvitka)
    browser = _signed_in(viewer)

    # Session, user, the user's and the groups' permissions, then the latest day, its
    # snapshots, the active alerts and the clients without pacing.
    with django_assert_num_queries(8):
        browser.get("/")


def test_the_client_page_shows_its_accounts_budgets_and_this_months_pacing(
    manager: User, kvitka: Client
) -> None:
    _off_pace(kvitka)

    page = _signed_in(manager).get("/clients/kvitka/").content.decode()

    assert "Kvitka | Meta" in page
    assert "1023456789012341" in page
    assert "650\N{THIN SPACE}000.00" in page
    assert 'href="/clients/kvitka/budgets/2027-01/">Set</a>' in page
    assert 'href="/clients/kvitka/budgets/2026-12/">Change</a>' in page
    assert "2 December" in page


@pytest.mark.parametrize(
    ("terms", "said"),
    [
        (
            {
                "fee_percent": Decimal("12.50"),
                "minimum_fee_uah": Decimal(15000),
                "invoices_spend": True,
            },
            [
                "A fee of 12.5\N{NO-BREAK SPACE}% of the month's ad spend,",
                "at least 15\N{THIN SPACE}000.00 UAH.",
                "The agency buys the media and invoices the spend on.",
                "Invoices are due 10 days after the month's end.",
            ],
        ),
        (
            {"fee_percent": Decimal(10), "payment_days": 1},
            [
                "A fee of 10\N{NO-BREAK SPACE}% of the month's ad spend.",
                "The client pays the platforms itself and is invoiced the fee alone.",
                "due 1 day after",
            ],
        ),
        ({}, ["No contract terms: billing skips this client until a lead adds them."]),
    ],
)
def test_the_client_page_says_the_contract_in_words(
    viewer: User, kvitka: Client, terms: dict[str, object], said: list[str]
) -> None:
    Client.objects.filter(pk=kvitka.pk).update(**terms)

    # Lines joined, keeping the no-break and thin spaces the numbers carry.
    page = re.sub(r"[ \n]+", " ", _signed_in(viewer).get("/clients/kvitka/").content.decode())

    for words in said:
        assert words in page


def test_a_viewer_gets_no_links_to_change_budgets(viewer: User, kvitka: Client) -> None:
    page = _signed_in(viewer).get("/clients/kvitka/").content.decode()

    assert "/budgets/" not in page


def test_saving_a_budget_records_who_did_it(manager: User, kvitka: Client) -> None:
    answer = _signed_in(manager).post(
        "/clients/kvitka/budgets/2027-01/", {"amount_uah": "700000.50"}
    )

    assert answer.status_code == 302
    assert answer["Location"] == "/clients/kvitka/"
    budget = MonthlyBudget.objects.get(client=kvitka, month=date(2027, 1, 1))
    assert (budget.amount_uah, budget.updated_by) == (Decimal("700000.50"), manager)
    entry = LogEntry.objects.get()
    assert (entry.user, entry.object_id) == (manager, str(budget.pk))
    assert "January 2027 set to 700000.50 UAH" in entry.get_change_message()


def test_changing_a_budget_replaces_it(manager: User, kvitka: Client) -> None:
    _signed_in(manager).post("/clients/kvitka/budgets/2026-12/", {"amount_uah": "1"})

    assert MonthlyBudget.objects.get(client=kvitka, month=MONTH).amount_uah == Decimal(1)
    assert MonthlyBudget.objects.count() == 1


@pytest.mark.parametrize(
    ("amount", "message"),
    [("-5", "greater than or equal to 0"), ("1.001", "decimal places"), ("lots", "a number")],
)
def test_a_budget_the_rules_refuse_is_shown_back_and_not_saved(
    manager: User, kvitka: Client, amount: str, message: str
) -> None:
    answer = _signed_in(manager).post("/clients/kvitka/budgets/2027-01/", {"amount_uah": amount})

    assert answer.status_code == 200
    assert message in answer.content.decode()
    assert not MonthlyBudget.objects.filter(month=date(2027, 1, 1)).exists()


def test_acknowledging_an_alert_records_who_and_why(manager: User, kvitka: Client) -> None:
    _off_pace(kvitka)
    alert = PacingAlert.objects.get()

    answer = _signed_in(manager).post(f"/alerts/{alert.pk}/acknowledge", {"note": "Paused two"})

    assert answer.status_code == 302
    alert.refresh_from_db()
    assert (alert.state, alert.acknowledged_by, alert.acknowledged_at, alert.note) == (
        "acknowledged",
        manager,
        NOW,
        "Paused two",
    )


@pytest.mark.parametrize(("who", "status"), [("other_manager", 403), ("viewer", 403)])
def test_only_the_clients_manager_or_a_lead_acknowledges_its_alert(
    request: pytest.FixtureRequest, kvitka: Client, who: str, status: int
) -> None:
    _off_pace(kvitka)
    alert = PacingAlert.objects.get()

    answer = _signed_in(request.getfixturevalue(who)).post(f"/alerts/{alert.pk}/acknowledge")

    assert answer.status_code == status
    assert PacingAlert.objects.get().state == "open"


def test_the_alert_list_offers_to_acknowledge_only_what_one_may(
    manager: User, kvitka: Client, nordic: Client
) -> None:
    receive_pacing(
        DAY,
        (
            pacing_row("kvitka", PacingStatus.OVER),
            pacing_row("nordic-gear", PacingStatus.NO_BUDGET),
        ),
        NOW,
    )
    kvitka_alert = PacingAlert.objects.get(client=kvitka)
    nordic_alert = PacingAlert.objects.get(client=nordic)

    page = _signed_in(manager).get("/alerts/").content.decode()

    assert f"/alerts/{kvitka_alert.pk}/acknowledge" in page
    assert f"/alerts/{nordic_alert.pk}/acknowledge" not in page


def test_acknowledging_twice_says_it_was_already_done(manager: User, kvitka: Client) -> None:
    _off_pace(kvitka)
    alert = PacingAlert.objects.get()
    browser = _signed_in(manager)
    browser.post(f"/alerts/{alert.pk}/acknowledge", {"note": "first"})

    answer = browser.post(f"/alerts/{alert.pk}/acknowledge", {"note": "second"}, follow=True)

    assert "Not acknowledged: the alert is acknowledged" in answer.content.decode()
    alert.refresh_from_db()
    assert alert.note == "first"


# Protections


def test_a_form_posted_without_its_csrf_token_is_refused(manager: User, kvitka: Client) -> None:
    browser = Browser(enforce_csrf_checks=True)
    browser.force_login(manager)

    answer = browser.post("/clients/kvitka/budgets/2027-01/", {"amount_uah": "1"})

    assert answer.status_code == 403
    assert not MonthlyBudget.objects.filter(month=date(2027, 1, 1)).exists()


def test_pages_send_the_security_headers(viewer: User) -> None:
    answer = _signed_in(viewer).get("/")

    policy = answer["Content-Security-Policy"]
    assert "default-src 'self'" in policy
    assert "script-src 'self'" in policy
    assert "frame-ancestors 'none'" in policy
    assert answer["X-Frame-Options"] == "DENY"
    assert answer["X-Content-Type-Options"] == "nosniff"
    assert answer["Referrer-Policy"] == "same-origin"


def test_the_health_check_answers_without_the_database(
    django_assert_num_queries: DjangoAssertNumQueries,
) -> None:
    with django_assert_num_queries(0):
        answer = Browser().get("/healthz")

    assert (answer.status_code, answer.content) == (200, b"ok")


def test_five_failed_sign_ins_lock_the_username_out_from_that_address() -> None:
    User.objects.create_user("max", password="a long passphrase for the test")
    browser = Browser()

    for _ in range(4):
        answer = browser.post("/accounts/login/", {"username": "max", "password": "wrong"})
        assert answer.status_code == 200
    fifth = browser.post("/accounts/login/", {"username": "max", "password": "wrong"})
    assert fifth.status_code == 429
    locked = browser.post(
        "/accounts/login/", {"username": "max", "password": "a long passphrase for the test"}
    )

    assert locked.status_code == 429
    assert "Locked out for now" in locked.content.decode()
    other_address = Browser(REMOTE_ADDR="198.51.100.9").post(
        "/accounts/login/", {"username": "max", "password": "a long passphrase for the test"}
    )
    assert other_address.status_code == 302


def test_a_short_or_common_password_is_refused(manager: User) -> None:
    manager.set_password("an old passphrase that is long")
    manager.save()
    browser = _signed_in(manager)

    for weak, message in (
        ("short-one", "at least 15 characters"),
        ("1q2w3e4r5t6y7u8i9o0p", "too common"),
    ):
        answer = browser.post(
            "/accounts/password/",
            {
                "old_password": "an old passphrase that is long",
                "new_password1": weak,
                "new_password2": weak,
            },
        )
        assert message in answer.content.decode()
    manager.refresh_from_db()
    assert manager.check_password("an old passphrase that is long")


def test_passwords_are_stored_with_argon2id() -> None:
    user = User.objects.create_user("max", password="a long passphrase for the test")

    assert user.password.startswith("argon2$argon2id$v=19$m=19456,t=2,p=1$")


def test_a_note_that_is_too_long_is_refused(manager: User, kvitka: Client) -> None:
    _off_pace(kvitka)
    alert = PacingAlert.objects.get()

    answer = _signed_in(manager).post(
        f"/alerts/{alert.pk}/acknowledge", {"note": "x" * 2001}, follow=True
    )

    assert "The note is too long." in answer.content.decode()
    assert PacingAlert.objects.get().state == "open"


def test_everything_has_a_readable_name(kvitka: Client) -> None:
    _off_pace(kvitka)

    assert str(kvitka.accounts.get()) == "Meta 1023456789012341 (Kvitka | Meta)"
    assert str(kvitka.budgets.get()) == "Kvitka Flowers 2026-12: 650000.00 UAH"
    assert str(kvitka.pacing.get()) == "Kvitka Flowers through 2026-12-02: over"
    assert str(kvitka.alerts.get()) == "Kvitka Flowers 2026-12 over budget (open)"


def test_the_stylesheet_is_served() -> None:
    answer = Browser().get("/static/adspend/site.css")

    assert answer.status_code == 200
    assert answer["Content-Type"].startswith("text/css")
    assert b".status-over" in b"".join(answer.streaming_content)  # type: ignore[attr-defined]
