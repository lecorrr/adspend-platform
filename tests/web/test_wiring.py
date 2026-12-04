"""The app's entry points and small parts: manage, WSGI, the roles' self-check, the clock."""

from datetime import date, datetime

import pytest
from django.apps import apps
from django.core.exceptions import ImproperlyConfigured, PermissionDenied
from django.test import RequestFactory

from adspend.core.errors import ConfigError
from adspend.web import manage
from adspend.web.clients import roles
from adspend.web.pages import common


def test_the_manage_command_turns_a_configuration_error_into_exit_status_2(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(argv: list[str]) -> None:
        raise ConfigError("invalid app settings: ADSPEND_WEB_DATABASE_URL: Field required")

    monkeypatch.setattr("django.core.management.execute_from_command_line", broken)

    assert manage.main() == 2
    assert "ADSPEND_WEB_DATABASE_URL: Field required" in capsys.readouterr().err


def test_the_manage_command_runs_django(monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[list[str]] = []
    monkeypatch.setattr("django.core.management.execute_from_command_line", ran.append)

    assert manage.main() == 0
    assert len(ran) == 1


def test_gunicorn_finds_the_wsgi_application() -> None:
    from adspend.web.wsgi import application

    assert callable(application)


@pytest.mark.django_db
def test_a_role_that_names_a_permission_no_model_has_stops_migrate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(roles, "ROLES", {"Odd": ("clients.fly_client",)})

    with pytest.raises(ImproperlyConfigured, match=r"clients\.fly_client"):
        roles.ensure_roles(apps.get_app_config("assistant"))


def test_a_page_without_a_signed_in_user_is_refused() -> None:
    from django.contrib.auth.models import AnonymousUser

    request = RequestFactory().get("/")
    request.user = AnonymousUser()

    with pytest.raises(PermissionDenied):
        common.signed_in_id(request)


def test_the_clock_is_the_agencys() -> None:
    assert isinstance(common.now(), datetime)
    assert common.now().tzinfo is not None
    assert isinstance(common.today(), date)
