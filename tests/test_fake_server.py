"""The fake platforms refuse what the real ones refuse, so connector bugs show up locally."""

import json
from collections.abc import AsyncIterator

import httpx
import pytest

from adspend.fakeads import Failures, create_app
from adspend.synthetic import SyntheticAds
from tests.support import AS_OF

TIKTOK_REPORT = {
    "advertiser_id": "7301234567890123453",
    "report_type": "BASIC",
    "data_level": "AUCTION_CAMPAIGN",
    "dimensions": json.dumps(["campaign_id", "stat_time_day"]),
    "metrics": json.dumps(["spend"]),
    "start_date": "2026-11-01",
    "end_date": "2026-11-30",
}


@pytest.fixture
async def fake(ads: SyntheticAds) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(ads, as_of=lambda: AS_OF)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://fake.test"
    ) as client:
        yield client


@pytest.mark.parametrize(
    ("rate", "script", "message"),
    [(1.5, [], "probability"), (0.0, ["ok", "teapot"], "unknown failure kinds")],
)
def test_failures_are_checked_when_configured(rate: float, script: list[str], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        Failures(rate=rate, script=script)


def test_failures_play_the_script_first_then_the_seeded_rate() -> None:
    failures = Failures(rate=0.5, seed=3, script=["throttle", "ok", "server"])
    again = Failures(rate=0.5, seed=3)

    assert [failures.next() for _ in range(3)] == ["throttle", None, "server"]
    assert [failures.next() for _ in range(20)] == [again.next() for _ in range(20)]
    assert {failures.next() for _ in range(50)} == {None, "throttle"}


async def test_health(fake: httpx.AsyncClient) -> None:
    assert (await fake.get("/health")).json() == {"status": "ok"}


async def test_the_token_endpoint_wants_a_refresh_token_grant(fake: httpx.AsyncClient) -> None:
    response = await fake.post("/token", data={"grant_type": "password"})

    assert (response.status_code, response.json()) == (400, {"error": "unsupported_grant_type"})


async def test_google_refuses_a_campaign_query_without_a_date_range(
    fake: httpx.AsyncClient,
) -> None:
    token = (
        await fake.post("/token", data={"grant_type": "refresh_token", "refresh_token": "r"})
    ).json()

    response = await fake.post(
        "/v26/customers/5551230001/googleAds:searchStream",
        json={"query": "SELECT campaign.id FROM campaign"},
        headers={"Authorization": f"Bearer {token['access_token']}"},
    )

    assert response.status_code == 400
    assert response.json()["error"]["status"] == "INVALID_ARGUMENT"


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"end_date": "2026-12-01"}, "cannot exceed 30 days"),
        ({"metrics": json.dumps(["spend", "roas"])}, "Invalid metrics"),
        ({"metrics": json.dumps([{"spend": 1}])}, "Invalid metrics"),
        ({"dimensions": json.dumps(["campaign_id"])}, "campaign_id and stat_time_day"),
        ({"data_level": "AUCTION_AD"}, "AUCTION_CAMPAIGN level only"),
        ({"page_size": "5000"}, "page_size between 1 and 1000"),
        ({"start_date": "yesterday"}, "Invalid parameters"),
    ],
)
async def test_tiktok_refuses_reports_it_would_refuse(
    fake: httpx.AsyncClient, change: dict[str, str], message: str
) -> None:
    response = await fake.get(
        "/open_api/v1.3/report/integrated/get/",
        params={**TIKTOK_REPORT, **change},
        headers={"Access-Token": "token"},
    )

    assert response.json()["code"] == 40002
    assert message in response.json()["message"]


async def test_meta_serves_campaign_insights_by_day_only(fake: httpx.AsyncClient) -> None:
    response = await fake.get(
        "/v26.0/act_1023456789012341/insights",
        params={"level": "ad", "time_increment": "1"},
        headers={"Authorization": "Bearer token"},
    )

    assert response.json()["error"]["code"] == 100


@pytest.mark.parametrize(
    ("params", "status"), [({"date": "20261201"}, 400), ({"date": "2026-12-01", "json": ""}, 400)]
)
async def test_the_bank_answers_json_for_a_valid_date(
    fake: httpx.AsyncClient, params: dict[str, str], status: int
) -> None:
    assert (
        await fake.get("/NBUStatService/v1/statdirectory/exchange", params=params)
    ).status_code == status


async def test_the_bank_publishes_four_currencies(fake: httpx.AsyncClient) -> None:
    response = await fake.get("/NBUStatService/v1/statdirectory/exchange?date=20261201&json")

    assert sorted(item["cc"] for item in response.json()) == ["EUR", "GBP", "PLN", "USD"]
