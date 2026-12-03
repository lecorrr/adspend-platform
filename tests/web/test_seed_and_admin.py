import io
from pathlib import Path

import pytest
from django.contrib.auth.models import Group, User
from django.core.management import CommandError, call_command
from django.test import Client as Browser

from adspend.core.accounts import parse_accounts, parse_accounts_document
from adspend.web.api.documents import budgets_document, clients_document
from adspend.web.clients.models import AdAccount, Client, MonthlyBudget
from adspend.web.clients.roles import LEADS
from tests.support import SYNTHETIC_ACCOUNTS, SYNTHETIC_BUDGETS

pytestmark = pytest.mark.django_db


def _seed() -> str:
    out = io.StringIO()
    call_command("seed_demo", accounts=SYNTHETIC_ACCOUNTS, budgets=SYNTHETIC_BUDGETS, stdout=out)
    return out.getvalue()


def test_the_demo_seed_loads_the_synthetic_clients_and_budgets_once() -> None:
    assert _seed().strip() == "3 clients, 8 ad accounts and 33 budgets loaded"
    _seed()

    assert (Client.objects.count(), AdAccount.objects.count(), MonthlyBudget.objects.count()) == (
        3,
        8,
        33,
    )


def test_the_seeded_app_tells_the_job_exactly_what_the_files_say() -> None:
    _seed()

    from_app = parse_accounts_document(clients_document(), "the app")

    from_file = parse_accounts(SYNTHETIC_ACCOUNTS.read_text(encoding="utf-8"), "the file")
    assert sorted(from_app, key=lambda c: c.id) == sorted(from_file, key=lambda c: c.id)
    assert len(budgets_document()["budgets"]) == 33


def test_a_budget_for_a_client_the_file_lacks_stops_the_seed(tmp_path: Path) -> None:
    budgets = tmp_path / "budgets.csv"
    budgets.write_text("client_id,month,budget_uah\nnobody,2026-12-01,1\n", encoding="utf-8")

    with pytest.raises(CommandError, match="nobody is not a client"):
        call_command(
            "seed_demo", accounts=SYNTHETIC_ACCOUNTS, budgets=budgets, stdout=io.StringIO()
        )
    assert Client.objects.count() == 0


def test_a_missing_file_stops_the_seed(tmp_path: Path) -> None:
    with pytest.raises(CommandError, match="cannot read"):
        call_command("seed_demo", accounts=tmp_path / "none.toml", stdout=io.StringIO())


def test_a_lead_keeps_clients_and_accounts_in_the_admin_and_only_reads_budgets() -> None:
    _seed()
    lead = User.objects.create_user("lida", is_staff=True)
    lead.groups.add(Group.objects.get(name=LEADS))
    browser = Browser()
    browser.force_login(lead)
    kvitka = Client.objects.get(slug="kvitka")
    budget = MonthlyBudget.objects.filter(client=kvitka).first()
    assert budget is not None

    assert browser.get("/admin/clients/client/").status_code == 200
    page = browser.get(f"/admin/clients/client/{kvitka.pk}/change/").content.decode()
    assert 'name="slug"' not in page  # the id cannot change once data has landed under it
    assert browser.get("/admin/clients/adaccount/add/").status_code == 200
    assert browser.get("/admin/clients/monthlybudget/").status_code == 200
    assert browser.get(f"/admin/clients/monthlybudget/{budget.pk}/change/").status_code == 200
    assert browser.post(f"/admin/clients/monthlybudget/{budget.pk}/change/", {}).status_code == 403
    assert browser.get("/admin/pacing/pacingalert/").status_code == 200
    assert browser.get("/admin/auth/user/").status_code == 403


def test_an_account_manager_has_no_admin() -> None:
    manager = User.objects.create_user("max", is_staff=False)
    browser = Browser()
    browser.force_login(manager)

    assert browser.get("/admin/").status_code == 302


def test_a_broken_accounts_file_stops_the_seed(tmp_path: Path) -> None:
    accounts = tmp_path / "accounts.toml"
    accounts.write_text("[[clients]\n", encoding="utf-8")

    with pytest.raises(CommandError, match="not valid TOML"):
        call_command(
            "seed_demo", accounts=accounts, budgets=SYNTHETIC_BUDGETS, stdout=io.StringIO()
        )
