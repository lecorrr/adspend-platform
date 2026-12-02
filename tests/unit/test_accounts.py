from textwrap import dedent

import pytest

from adspend.core.accounts import all_accounts, normalize_account_id, parse_accounts
from adspend.core.errors import ConfigError
from adspend.core.models import DEFAULT_CONVERSIONS, ConversionSpec
from adspend.core.platforms import Platform
from tests.support import load_clients

ACCOUNT = """
[[clients]]
id = "acme"
name = "Acme"

[[clients.accounts]]
platform = "{platform}"
account_id = "{account_id}"
name = "Acme ads"
currency = "{currency}"
timezone = "{timezone}"
{extra}
"""


def _toml(
    platform: str = "meta",
    account_id: str = "act_123",
    currency: str = "USD",
    timezone: str = "Europe/Kyiv",
    extra: str = "",
) -> str:
    return ACCOUNT.format(
        platform=platform, account_id=account_id, currency=currency, timezone=timezone, extra=extra
    )


def test_the_synthetic_accounts_parse_with_ids_as_the_apis_expect_them() -> None:
    clients = load_clients()
    accounts = all_accounts(clients)

    assert [client.id for client in clients] == ["kvitka", "nordic-gear", "demo-store"]
    assert len(accounts) == 8
    assert {a.account_id for a in accounts if a.platform is Platform.GOOGLE_ADS} == {
        "5551230001",
        "5551230002",
        "5551230003",
    }
    assert "1023456789012341" in {a.account_id for a in accounts}


def test_defaults_come_from_the_platform() -> None:
    (client,) = parse_accounts(_toml(), "accounts.toml")
    (account,) = client.accounts

    assert account.conversions == DEFAULT_CONVERSIONS[Platform.META]
    assert account.lookback_days == 7
    assert account.client_id == "acme"
    assert str(account) == "meta:123"


def test_conversions_and_lookback_can_be_set_per_account() -> None:
    extra = 'lookback_days = 14\nconversions = { count = ["conversion"] }'
    (client,) = parse_accounts(_toml(platform="tiktok", account_id="7301", extra=extra), "x")

    assert client.accounts[0].conversions == ConversionSpec(count=("conversion",), value=())
    assert client.accounts[0].lookback_days == 14


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("[[clients]\n", "not valid TOML"),
        ("clients = []", "clients: .* at least 1 item"),
        ('[[clients]]\nid = "acme"\nname = "Acme"\naccounts = []', "accounts: "),
        (_toml().replace('name = "Acme"\n', 'name = "Acme"\nowner = "x"\n'), "owner: Extra inputs"),
        (_toml(currency="usd"), "ISO 4217"),
        (_toml(timezone="Europe/Kiev2"), "unknown time zone"),
        (_toml(extra="lookback_days = 0"), "lookback_days"),
        (_toml(extra="lookback_days = 91"), "lookback_days"),
        (_toml().replace('id = "acme"', 'id = "Acme Ltd"'), "lowercase letters"),
        (_toml(platform="snapchat"), "platform"),
        (_toml(platform="google_ads", account_id="555-123-000"), "10 digits"),
        (
            _toml(
                platform="google_ads",
                account_id="5551230001",
                extra='conversions = { count = ["x"] }',
            ),
            "remove `conversions`",
        ),
        (_toml(account_id="act_12x"), "digits, optionally after act_"),
        (_toml(platform="tiktok", account_id="73-01"), "TikTok advertiser id is digits"),
        (_toml(extra="conversions = { count = [] }"), "count"),
        (_toml() + _toml().replace("Acme ads", "Other"), "client ids appear more than once"),
    ],
)
def test_a_bad_file_names_the_problem_and_the_file(text: str, message: str) -> None:
    with pytest.raises(ConfigError, match=message) as raised:
        parse_accounts(text, "config/accounts.toml")

    assert str(raised.value).startswith("config/accounts.toml: ")


def test_the_same_account_twice_is_refused_even_when_written_differently() -> None:
    text = _toml(platform="google_ads", account_id="555-123-0001") + dedent(
        """
        [[clients]]
        id = "other"
        name = "Other"

        [[clients.accounts]]
        platform = "google_ads"
        account_id = "5551230001"
        name = "Again"
        currency = "USD"
        timezone = "UTC"
        """
    )

    with pytest.raises(
        ConfigError, match=r"ad accounts appear more than once: \['google_ads:5551230001'\]"
    ):
        parse_accounts(text, "x")


@pytest.mark.parametrize(
    ("platform", "raw", "normalized"),
    [
        (Platform.GOOGLE_ADS, " 555-123-0001 ", "5551230001"),
        (Platform.META, "act_1023456789012341", "1023456789012341"),
        (Platform.META, "1023456789012341", "1023456789012341"),
        (Platform.TIKTOK, "7301234567890123452", "7301234567890123452"),
    ],
)
def test_account_ids_are_normalized_for_the_api(
    platform: Platform, raw: str, normalized: str
) -> None:
    assert normalize_account_id(platform, raw) == normalized
