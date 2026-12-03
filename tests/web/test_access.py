import pytest
from django.contrib.auth.models import AnonymousUser, Group, User
from django.test import RequestFactory, override_settings

from adspend.web.clients.access import can_manage, client_ip, managed_clients
from adspend.web.clients.models import Client
from adspend.web.clients.roles import LEADS, MANAGERS, ROLES, VIEWERS

pytestmark = pytest.mark.django_db


def test_migrate_gives_each_role_exactly_its_permissions() -> None:
    for name, permissions in ROLES.items():
        group = Group.objects.get(name=name)
        held = {f"{p.content_type.app_label}.{p.codename}" for p in group.permissions.all()}
        assert held == set(permissions), name
    assert "clients.manage_any_client" not in ROLES[MANAGERS]
    assert not any(
        "delete" in permission for permissions in ROLES.values() for permission in permissions
    )


@pytest.mark.parametrize(
    ("who", "manages"),
    [
        ("anonymous", set()),
        ("viewer", set()),
        ("manager", {"kvitka"}),
        ("other_manager", {"nordic-gear"}),
        ("lead", {"kvitka", "nordic-gear"}),
        ("inactive_lead", set()),
        ("manager_without_the_role", set()),
    ],
)
def test_who_may_set_a_clients_budgets_and_handle_its_alerts(
    request: pytest.FixtureRequest, kvitka: Client, nordic: Client, who: str, manages: set[str]
) -> None:
    user = _who(request, who)

    assert {c.slug for c in (kvitka, nordic) if can_manage(user, c)} == manages
    assert set(managed_clients(user).values_list("slug", flat=True)) == manages


def _who(request: pytest.FixtureRequest, who: str) -> User | AnonymousUser:
    if who == "anonymous":
        return AnonymousUser()
    fixture = {"inactive_lead": "lead", "manager_without_the_role": "manager"}.get(who, who)
    user = request.getfixturevalue(fixture)
    assert isinstance(user, User)
    if who == "inactive_lead":
        user.is_active = False
        user.save()
    if who == "manager_without_the_role":
        # Still the client's account manager, but no longer in the Account managers group.
        user.groups.clear()
    # A fresh instance, so no permission cached on the old one hides the change.
    return User.objects.get(pk=user.pk)


@pytest.mark.parametrize(
    ("proxies", "forwarded", "remote", "seen"),
    [
        (0, "", "203.0.113.7", "203.0.113.7"),
        (0, "198.51.100.1", "203.0.113.7", "203.0.113.7"),
        (1, "203.0.113.7", "169.254.1.1", "203.0.113.7"),
        # A forged entry on the left is ignored: the front end appended the real address.
        (1, "1.2.3.4, 203.0.113.7", "169.254.1.1", "203.0.113.7"),
        (2, "203.0.113.7, 35.191.0.1", "169.254.1.1", "203.0.113.7"),
        (1, "", "169.254.1.1", "169.254.1.1"),
    ],
)
def test_the_sign_in_lockout_counts_by_the_address_the_proxies_saw(
    proxies: int, forwarded: str, remote: str, seen: str
) -> None:
    request = RequestFactory().get(
        "/accounts/login/", headers={"X-Forwarded-For": forwarded} if forwarded else {}
    )
    request.META["REMOTE_ADDR"] = remote

    with override_settings(ADSPEND_PROXIES=proxies):
        assert client_ip(request) == seen


def test_a_lead_needs_the_role_not_just_staff_status(kvitka: Client) -> None:
    staff = User.objects.create_user("stan", is_staff=True)

    assert not can_manage(staff, kvitka)
    staff.groups.add(Group.objects.get(name=LEADS))
    assert can_manage(User.objects.get(pk=staff.pk), kvitka)


def test_a_viewer_reads_but_changes_nothing(viewer: User) -> None:
    assert viewer.has_perm("clients.view_client")
    assert not viewer.has_perm("clients.change_monthlybudget")
    assert Group.objects.get(name=VIEWERS).user_set.get() == viewer
