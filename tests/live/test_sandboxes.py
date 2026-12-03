"""Checks against the real APIs: the sandbox accounts in the accounts file, and the NBU.

Run them with `make live` after filling in .env as docs/setup/accounts.md describes. Sandbox
accounts never deliver ads, so these check access and the shape of every answer, not numbers.
"""

from datetime import UTC, datetime

import httpx
import pytest

from adspend.connectors.http import Http
from adspend.connectors.nbu import NbuRates
from adspend.core.accounts import all_accounts, parse_accounts
from adspend.core.dates import local_today, trailing_window
from adspend.core.landing import check_account, check_rows
from adspend.core.platforms import Platform
from adspend.settings import Settings, load_settings
from adspend.wiring import build_sources

pytestmark = pytest.mark.live


def _live_settings() -> Settings:
    settings = load_settings()
    if settings.mode != "live":
        pytest.skip("set ADSPEND_MODE=live in .env to call the real APIs")
    return settings


@pytest.mark.parametrize("platform", list(Platform))
async def test_each_sandbox_account_answers_in_the_expected_shape(platform: Platform) -> None:
    settings = _live_settings()
    text = settings.accounts_file.read_text(encoding="utf-8")
    accounts = [
        account
        for account in all_accounts(parse_accounts(text, str(settings.accounts_file)))
        if account.platform is platform
    ]
    if not accounts:
        pytest.skip(f"no {platform} account in {settings.accounts_file}")

    async with httpx.AsyncClient(timeout=settings.http_timeout_s) as client:
        source = build_sources(settings, Http(client), {platform})[platform]
        for account in accounts:
            check_account(account, await source.account_info(account))
            window = trailing_window(local_today(datetime.now(tz=UTC), account.timezone), 7)
            fetch = await source.campaign_days(account, window)
            check_rows(account, window, fetch.rows)
            assert fetch.pages, f"{account}: no raw page was kept"


async def test_the_national_bank_publishes_the_reporting_currencies() -> None:
    settings = _live_settings()
    window = trailing_window(local_today(datetime.now(tz=UTC), "Europe/Kyiv"), 3)

    async with httpx.AsyncClient(timeout=settings.http_timeout_s) as client:
        rates, pages = await NbuRates(settings.nbu_config(), Http(client)).rates(
            window, frozenset({"USD", "EUR", "PLN"})
        )

    assert len(rates) == 9
    assert len(pages) == 3
    assert all(rate.uah_per_unit > 1 for rate in rates)
