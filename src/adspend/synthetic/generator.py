"""Synthetic campaigns and their daily results.

Every number is a pure function of the seed, the campaign and the day, so a day reads the same
whichever window asks for it. Two things depend on the as-of date, as on the real platforms: the
as-of day itself is only half over, and conversions keep arriving for days after the click,
which is why each run fetches recent days again.
"""

import math
import random
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_EVEN, Decimal

from adspend.core.dates import DateWindow
from adspend.core.models import AdAccount, Client
from adspend.core.money import MICROS_PER_UNIT
from adspend.core.platforms import Platform

# Rough units per US dollar, used only to scale synthetic budgets into an account's currency.
_PER_USD = {"USD": 1.0, "EUR": 0.92, "UAH": 41.5, "PLN": 3.9, "GBP": 0.79}
# Days for conversions to arrive: the reported share after `age` days is 1 - exp(-(age+1)/tau).
_CONVERSION_LAG_TAU = {Platform.GOOGLE_ADS: 2.0, Platform.META: 1.0, Platform.TIKTOK: 0.7}
# Spend by weekday, Monday first: search dips at the weekend, social peaks.
_WEEKDAY = {
    Platform.GOOGLE_ADS: (1.08, 1.06, 1.05, 1.02, 0.95, 0.88, 0.92),
    Platform.META: (0.96, 0.95, 0.97, 1.0, 1.04, 1.08, 1.06),
    Platform.TIKTOK: (0.92, 0.93, 0.95, 1.0, 1.06, 1.12, 1.1),
}
_SPIKE_CHANCE = 0.015
_FIRST_START = date(2020, 9, 1)


@dataclass(frozen=True, slots=True)
class _Template:
    channel: str
    name: str
    budget_usd: tuple[float, float]
    cpm_usd: tuple[float, float]
    ctr: tuple[float, float]
    cvr: tuple[float, float]
    sells: bool = True


_TEMPLATES = {
    Platform.GOOGLE_ADS: (
        _Template("SEARCH", "Search | Brand", (40, 80), (15, 30), (0.08, 0.15), (0.05, 0.09)),
        _Template("SEARCH", "Search | Generic", (80, 200), (20, 45), (0.03, 0.06), (0.02, 0.04)),
        _Template(
            "PERFORMANCE_MAX",
            "PMax | All products",
            (100, 300),
            (6, 12),
            (0.01, 0.02),
            (0.02, 0.04),
        ),
        _Template("VIDEO", "YouTube | Awareness", (30, 90), (4, 8), (0.003, 0.008), (0.002, 0.006)),
        _Template(
            "DISPLAY",
            "Display | Remarketing",
            (20, 60),
            (2, 5),
            (0.004, 0.01),
            (0.01, 0.03),
        ),
    ),
    Platform.META: (
        _Template(
            "OUTCOME_SALES",
            "Advantage+ | Prospecting",
            (80, 250),
            (6, 12),
            (0.008, 0.015),
            (0.015, 0.03),
        ),
        _Template(
            "OUTCOME_SALES",
            "Retargeting | Catalog",
            (30, 90),
            (8, 15),
            (0.012, 0.02),
            (0.03, 0.06),
        ),
        _Template(
            "OUTCOME_AWARENESS",
            "Awareness | Reels",
            (30, 80),
            (2, 5),
            (0.003, 0.007),
            (0.002, 0.005),
        ),
        _Template(
            "OUTCOME_TRAFFIC",
            "Traffic | Blog",
            (20, 60),
            (3, 6),
            (0.01, 0.02),
            (0.005, 0.01),
        ),
    ),
    Platform.TIKTOK: (
        _Template(
            "PRODUCT_SALES",
            "Shopping | Catalog",
            (60, 180),
            (4, 9),
            (0.008, 0.015),
            (0.01, 0.025),
        ),
        _Template(
            "WEB_CONVERSIONS",
            "Spark Ads | UGC",
            (50, 150),
            (3, 7),
            (0.01, 0.02),
            (0.008, 0.02),
        ),
        _Template(
            "REACH",
            "Reach | TopView",
            (30, 100),
            (1.5, 4),
            (0.002, 0.006),
            (0.0, 0.0),
            sells=False,
        ),
    ),
}


@dataclass(frozen=True, slots=True)
class SyntheticCampaign:
    account: AdAccount
    campaign_id: str
    name: str
    channel: str
    starts: date
    ends: date | None
    daily_budget_micros: int
    cpm_micros: int
    ctr: float
    cvr: float
    order_value_micros: int
    sells: bool


@dataclass(frozen=True, slots=True)
class SyntheticDay:
    campaign: SyntheticCampaign
    day: date
    impressions: int
    clicks: int
    spend_micros: int
    conversions: Decimal
    conversion_value_micros: int


class SyntheticAds:
    def __init__(self, clients: Sequence[Client], seed: int = 42) -> None:
        self._seed = seed
        self._accounts = {
            (account.platform, account.account_id): account
            for client in clients
            for account in client.accounts
        }
        self._campaigns = {
            key: _campaigns(seed, account) for key, account in self._accounts.items()
        }

    @property
    def accounts(self) -> tuple[AdAccount, ...]:
        return tuple(self._accounts.values())

    def account(self, platform: Platform, account_id: str) -> AdAccount | None:
        return self._accounts.get((platform, account_id))

    def campaigns(self, account: AdAccount) -> tuple[SyntheticCampaign, ...]:
        return self._campaigns[(account.platform, account.account_id)]

    def results(self, account: AdAccount, window: DateWindow, as_of: date) -> list[SyntheticDay]:
        """Rows the platform would report for the window, as seen on the as-of date."""
        days = []
        for day in window.each_day():
            for campaign in self.campaigns(account):
                result = self._day(campaign, day, as_of)
                if result is not None:
                    days.append(result)
        return days

    def uah_per_unit(self, currency: str, day: date) -> Decimal:
        """A plausible official rate that drifts smoothly through the year."""
        rng = random.Random(f"{self._seed}:fx:{currency}:{day.isoformat()}")
        usd = 41.2 * (1 + 0.03 * math.sin(2 * math.pi * day.toordinal() / 365)) + rng.gauss(0, 0.05)
        per_usd = {"USD": 1.0, "EUR": 1 / 0.92, "PLN": 1 / 3.9, "GBP": 1 / 0.79}
        rate = usd * per_usd.get(currency, 1.0)
        return Decimal(str(round(rate, 4)))

    def _day(self, campaign: SyntheticCampaign, day: date, as_of: date) -> SyntheticDay | None:
        age = (as_of - day).days
        if age < 0 or day < campaign.starts or (campaign.ends and day > campaign.ends):
            return None
        platform = campaign.account.platform
        rng = random.Random(f"{self._seed}:{campaign.campaign_id}:{day.isoformat()}")
        load = _WEEKDAY[platform][day.weekday()] * _season(day) * math.exp(rng.gauss(0, 0.18))
        spike = rng.uniform(2.5, 4.0) if rng.random() < _SPIKE_CHANCE else 1.0
        spend = campaign.daily_budget_micros * min(max(0.62 * load, 0.05), 1.3) * spike
        if age == 0:
            # The day is not over yet on the as-of date.
            spend *= 0.5
        impressions = int(spend / campaign.cpm_micros * 1000 * math.exp(rng.gauss(0, 0.1)))
        clicks = min(impressions, round(impressions * campaign.ctr * math.exp(rng.gauss(0, 0.15))))
        final = clicks * campaign.cvr * math.exp(rng.gauss(0, 0.25)) if campaign.sells else 0.0
        arrived = 1 - math.exp(-(age + 1) / _CONVERSION_LAG_TAU[platform])
        conversions = _round_conversions(platform, final * arrived)
        value = float(conversions) * campaign.order_value_micros * math.exp(rng.gauss(0, 0.2))
        spend_micros = int(spend)
        if spend_micros < MICROS_PER_UNIT // 100:
            return None
        return SyntheticDay(
            campaign=campaign,
            day=day,
            impressions=impressions,
            clicks=clicks,
            spend_micros=spend_micros,
            conversions=conversions,
            conversion_value_micros=int(value),
        )


def _campaigns(seed: int, account: AdAccount) -> tuple[SyntheticCampaign, ...]:
    rng = random.Random(f"{seed}:{account}")
    templates = _TEMPLATES[account.platform]
    chosen = rng.sample(templates, k=min(len(templates), rng.randint(3, 4)))
    scale = _PER_USD.get(account.currency, 1.0) * MICROS_PER_UNIT
    campaigns = []
    for index, template in enumerate(chosen):
        starts = _FIRST_START + timedelta(days=rng.randint(0, 120))
        # One campaign in five was paused at some point; its rows stop then.
        ends = starts + timedelta(days=rng.randint(200, 1500)) if rng.random() < 0.2 else None
        campaigns.append(
            SyntheticCampaign(
                account=account,
                campaign_id=_campaign_id(account.platform, rng),
                name=f"{template.name} #{index + 1}",
                channel=template.channel,
                starts=starts,
                ends=ends,
                daily_budget_micros=int(rng.uniform(*template.budget_usd) * scale),
                cpm_micros=int(rng.uniform(*template.cpm_usd) * scale),
                ctr=rng.uniform(*template.ctr),
                cvr=rng.uniform(*template.cvr),
                order_value_micros=int(rng.uniform(40, 140) * scale),
                sells=template.sells,
            )
        )
    return tuple(campaigns)


def _campaign_id(platform: Platform, rng: random.Random) -> str:
    """Ids in each platform's own format: 11, 18 and 19 digits."""
    if platform is Platform.GOOGLE_ADS:
        return "2" + "".join(rng.choices("0123456789", k=10))
    if platform is Platform.META:
        return "1202" + "".join(rng.choices("0123456789", k=14))
    return "17" + "".join(rng.choices("0123456789", k=17))


def _season(day: date) -> float:
    """Black Friday to Christmas lifts spend; January is quiet."""
    if (day.month == 11 and day.day >= 20) or (day.month == 12 and day.day <= 24):
        return 1.3
    if day.month == 1:
        return 0.85
    return 1.0


def _round_conversions(platform: Platform, value: float) -> Decimal:
    # Google Ads attributes fractions of a conversion; Meta and TikTok count whole events.
    places = Decimal("0.01") if platform is Platform.GOOGLE_ADS else Decimal(1)
    return Decimal(str(value)).quantize(places, rounding=ROUND_HALF_EVEN)
