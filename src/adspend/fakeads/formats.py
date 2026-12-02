"""Synthetic results in each platform's own JSON."""

from collections.abc import Sequence
from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal

from adspend.core.models import AdAccount, ConversionSpec
from adspend.core.money import from_micros
from adspend.synthetic import SyntheticAds, SyntheticDay

type Json = dict[str, object]

GOOGLE_BATCH_SIZE = 10_000
TIKTOK_METRICS = frozenset(
    {
        "campaign_name",
        "spend",
        "impressions",
        "clicks",
        "reach",
        "conversion",
        "complete_payment",
        "total_complete_payment_rate",
        "value_per_complete_payment",
    }
)
_NBU = (
    ("USD", 840, "Долар США"),
    ("EUR", 978, "Євро"),
    ("PLN", 985, "Злотий"),
    ("GBP", 826, "Фунт стерлінгів"),
)
_CENT = Decimal("0.01")


def ordered(days: Sequence[SyntheticDay]) -> list[SyntheticDay]:
    return sorted(days, key=lambda d: (d.day, d.campaign.campaign_id))


def google_batches(account: AdAccount, days: Sequence[SyntheticDay]) -> list[Json]:
    rows = [_google_row(account, d) for d in ordered(days)]
    chunks = [rows[i : i + GOOGLE_BATCH_SIZE] for i in range(0, len(rows), GOOGLE_BATCH_SIZE)]
    # An empty result is still one batch, without `results`.
    return [{"results": chunk, "requestId": "fake"} for chunk in chunks] or [{"requestId": "fake"}]


def google_customer(account: AdAccount) -> list[Json]:
    customer = {
        "resourceName": f"customers/{account.account_id}",
        "currencyCode": account.currency,
        "timeZone": account.timezone,
        "descriptiveName": account.name,
    }
    return [{"results": [{"customer": customer}], "requestId": "fake"}]


def _google_row(account: AdAccount, d: SyntheticDay) -> Json:
    campaign = d.campaign
    metrics = {
        "impressions": str(d.impressions),
        "clicks": str(d.clicks),
        "costMicros": str(d.spend_micros),
        "conversions": float(d.conversions),
        "conversionsValue": float(from_micros(d.conversion_value_micros)),
    }
    return {
        "customer": {
            "resourceName": f"customers/{account.account_id}",
            "currencyCode": account.currency,
        },
        "campaign": {
            "resourceName": f"customers/{account.account_id}/campaigns/{campaign.campaign_id}",
            "id": campaign.campaign_id,
            "name": campaign.name,
            "advertisingChannelType": campaign.channel,
        },
        "segments": {"date": d.day.isoformat()},
        # Like the real API, fields that are zero are left out.
        "metrics": {key: value for key, value in metrics.items() if value not in ("0", 0.0)},
    }


def meta_insight(account: AdAccount, d: SyntheticDay) -> Json:
    spec = account.conversions
    conversions = str(d.conversions)
    actions = [
        {"action_type": "link_click", "value": str(d.clicks)},
        {"action_type": "landing_page_view", "value": str(int(d.clicks * 0.82))},
    ]
    action_values: list[dict[str, str]] = []
    if d.conversions > 0:
        actions.append({"action_type": "add_to_cart", "value": str(int(d.conversions * 3))})
        actions.extend({"action_type": name, "value": conversions} for name in spec.count)
        value = str(_money(d.conversion_value_micros))
        action_values.extend({"action_type": name, "value": value} for name in spec.value)
    insight: Json = {
        "campaign_id": d.campaign.campaign_id,
        "campaign_name": d.campaign.name,
        "account_currency": account.currency,
        "date_start": d.day.isoformat(),
        "date_stop": d.day.isoformat(),
        "impressions": str(d.impressions),
        "clicks": str(int(d.clicks * 1.35)),
        "inline_link_clicks": str(d.clicks),
        "spend": str(_money(d.spend_micros)),
        "actions": actions,
    }
    if action_values:
        insight["action_values"] = action_values
    return insight


def meta_account(account: AdAccount) -> Json:
    return {
        "id": f"act_{account.account_id}",
        "currency": account.currency,
        "timezone_name": account.timezone,
        "name": account.name,
    }


def tiktok_item(d: SyntheticDay, metrics: Sequence[str], spec: ConversionSpec) -> Json:
    sells = d.campaign.sells
    known = {
        "campaign_name": d.campaign.name,
        "spend": str(_money(d.spend_micros)),
        "impressions": str(d.impressions),
        "clicks": str(d.clicks),
        "reach": str(int(d.impressions * 0.7)),
        "conversion": str(d.conversions),
    }
    values: dict[str, str] = {}
    for name in metrics:
        if name in known:
            values[name] = known[name]
        elif name in spec.count:
            values[name] = str(d.conversions) if sells else "-"
        elif name in spec.value:
            values[name] = str(_money(d.conversion_value_micros)) if sells else "-"
        else:
            values[name] = "0"
    return {
        "dimensions": {"campaign_id": d.campaign.campaign_id, "stat_time_day": f"{d.day} 00:00:00"},
        "metrics": values,
    }


def tiktok_advertiser(account: AdAccount) -> Json:
    return {
        "advertiser_id": account.account_id,
        "name": account.name,
        "currency": account.currency,
        "timezone": account.timezone,
    }


def nbu_rates(ads: SyntheticAds, day: date) -> list[Json]:
    return [
        {
            "r030": numeric,
            "txt": name,
            "rate": float(ads.uah_per_unit(code, day)),
            "cc": code,
            "exchangedate": f"{day:%d.%m.%Y}",
        }
        for code, numeric, name in _NBU
    ]


def _money(micros: int) -> Decimal:
    return from_micros(micros).quantize(_CENT, rounding=ROUND_HALF_EVEN)
