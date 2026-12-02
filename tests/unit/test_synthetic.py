import re
from datetime import date, timedelta

import pytest

from adspend.core.accounts import all_accounts
from adspend.core.dates import DateWindow, trailing_window
from adspend.core.models import Client
from adspend.core.platforms import Platform
from adspend.synthetic import SyntheticAds, SyntheticDay
from tests.support import AS_OF, find_account

WINDOW = trailing_window(AS_OF, 60)


def _key(day: SyntheticDay) -> tuple[str, date]:
    return day.campaign.campaign_id, day.day


def test_the_same_seed_gives_the_same_numbers(clients: tuple[Client, ...]) -> None:
    account = find_account(clients, "kvitka", Platform.GOOGLE_ADS)

    first = SyntheticAds(clients, seed=7).results(account, WINDOW, AS_OF)
    again = SyntheticAds(clients, seed=7).results(account, WINDOW, AS_OF)
    other = SyntheticAds(clients, seed=8).results(account, WINDOW, AS_OF)

    assert first == again
    assert [d.spend_micros for d in first] != [d.spend_micros for d in other]


def test_a_day_reads_the_same_whichever_window_asks_for_it(
    ads: SyntheticAds, clients: tuple[Client, ...]
) -> None:
    account = find_account(clients, "nordic-gear", Platform.META)
    day = AS_OF - timedelta(days=10)

    in_window = [d for d in ads.results(account, WINDOW, AS_OF) if d.day == day]
    alone = ads.results(account, DateWindow(day, day), AS_OF)

    assert in_window == alone
    assert alone


def test_conversions_keep_arriving_while_spend_stays(
    ads: SyntheticAds, clients: tuple[Client, ...]
) -> None:
    account = find_account(clients, "kvitka", Platform.GOOGLE_ADS)
    window = trailing_window(AS_OF - timedelta(days=1), 14)

    early = {_key(d): d for d in ads.results(account, window, AS_OF)}
    later = {_key(d): d for d in ads.results(account, window, AS_OF + timedelta(days=10))}

    assert early.keys() == later.keys()
    assert all(early[k].spend_micros == later[k].spend_micros for k in early)
    assert all(early[k].conversions <= later[k].conversions for k in early)
    assert sum(d.conversions for d in early.values()) < sum(d.conversions for d in later.values())


def test_nothing_is_reported_after_the_as_of_day_and_that_day_is_half_over(
    ads: SyntheticAds, clients: tuple[Client, ...]
) -> None:
    account = find_account(clients, "demo-store", Platform.TIKTOK)
    window = DateWindow(AS_OF - timedelta(days=1), AS_OF + timedelta(days=3))

    today = {_key(d): d for d in ads.results(account, window, AS_OF) if d.day == AS_OF}
    tomorrow = {_key(d): d for d in ads.results(account, window, AS_OF + timedelta(days=1))}

    assert max(d.day for d in ads.results(account, window, AS_OF)) == AS_OF
    for key, partial in today.items():
        assert abs(2 * partial.spend_micros - tomorrow[key].spend_micros) <= 2


@pytest.mark.parametrize(
    ("platform", "pattern"),
    [
        (Platform.GOOGLE_ADS, r"2\d{10}"),
        (Platform.META, r"1202\d{14}"),
        (Platform.TIKTOK, r"17\d{17}"),
    ],
)
def test_campaign_ids_look_like_the_platforms_own(
    ads: SyntheticAds, clients: tuple[Client, ...], platform: Platform, pattern: str
) -> None:
    for account in all_accounts(clients):
        if account.platform is platform:
            assert all(re.fullmatch(pattern, c.campaign_id) for c in ads.campaigns(account))


def test_results_are_plausible(ads: SyntheticAds, clients: tuple[Client, ...]) -> None:
    for account in all_accounts(clients):
        for d in ads.results(account, WINDOW, AS_OF):
            assert 0 <= d.clicks <= d.impressions
            assert d.spend_micros > 0
            assert d.conversions >= 0
            assert d.campaign.sells or (d.conversions == 0 and d.conversion_value_micros == 0)
            if account.platform is not Platform.GOOGLE_ADS:
                assert d.conversions == d.conversions.to_integral_value()


def test_exchange_rates_are_positive_and_stay_near_the_real_ones(ads: SyntheticAds) -> None:
    rates = [ads.uah_per_unit("USD", day) for day in trailing_window(AS_OF, 365).each_day()]

    assert all(38 < rate < 45 for rate in rates)
    assert ads.uah_per_unit("EUR", AS_OF) > ads.uah_per_unit("USD", AS_OF)
