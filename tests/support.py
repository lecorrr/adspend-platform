"""Helpers shared by the tests: fixed time, recorded sleeps, accounts and canned HTTP answers."""

import importlib.util
import json
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx

from adspend.connectors.http import Http, RetryPolicy
from adspend.core.accounts import parse_accounts
from adspend.core.models import (
    DEFAULT_CONVERSIONS,
    DEFAULT_LOOKBACK_DAYS,
    AdAccount,
    CampaignDay,
    Client,
)
from adspend.core.money import from_micros, to_micros
from adspend.core.platforms import Platform

ROOT = Path(__file__).resolve().parents[1]
SYNTHETIC_ACCOUNTS = ROOT / "config" / "accounts.synthetic.toml"
SYNTHETIC_BUDGETS = ROOT / "config" / "budgets.synthetic.csv"
EVAL_ACCOUNTS = ROOT / "evals" / "accounts.toml"
EVAL_CASES = ROOT / "evals" / "cases.toml"
EVAL_AS_OF = date(2026, 12, 4)
NOW = datetime(2026, 12, 2, 9, 30, tzinfo=UTC)
AS_OF = date(2026, 12, 2)
FAKE_URL = "http://fake.test"
BILLING_USER = "adspend-billing@example.com"


class Sleeps:
    """Records the waits instead of waiting."""

    def __init__(self) -> None:
        self.waits: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.waits.append(seconds)


class Clock:
    def __init__(self, now: datetime = NOW) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta: float) -> None:
        self.now += timedelta(**delta)


def load_script(name: str) -> ModuleType:
    """One of the scripts in scripts/, which are files rather than a package, as a module."""
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    if spec is None or spec.loader is None:
        raise ImportError(f"no script scripts/{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_clients(path: Path = SYNTHETIC_ACCOUNTS) -> tuple[Client, ...]:
    return parse_accounts(path.read_text(encoding="utf-8"), source=str(path))


def find_account(clients: tuple[Client, ...], client_id: str, platform: Platform) -> AdAccount:
    for client in clients:
        for account in client.accounts:
            if client.id == client_id and account.platform is platform:
                return account
    raise LookupError(f"no {platform} account for {client_id}")


def make_account(platform: Platform = Platform.META, **overrides: Any) -> AdAccount:
    account = AdAccount(
        client_id="acme",
        platform=platform,
        account_id="1234567890",
        name="Acme",
        currency="USD",
        timezone="UTC",
        conversions=DEFAULT_CONVERSIONS[platform],
        lookback_days=DEFAULT_LOOKBACK_DAYS[platform],
    )
    return replace(account, **overrides)


def make_day(account: AdAccount, **overrides: Any) -> CampaignDay:
    row = CampaignDay(
        platform=account.platform,
        account_id=account.account_id,
        campaign_id="111",
        campaign_name="Campaign",
        day=AS_OF,
        currency=account.currency,
        impressions=1000,
        clicks=20,
        spend_micros=12_340_000,
        conversions=2.0,
        conversion_value_micros=99_000_000,
    )
    return replace(row, **overrides)


def to_cents(micros: int) -> int:
    """Micros as a platform that reports money in cents would deliver them."""
    cents = from_micros(micros).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
    return to_micros(cents)


def json_response(
    status: int, body: object, headers: Mapping[str, str] | None = None
) -> httpx.Response:
    return httpx.Response(status, content=json.dumps(body).encode(), headers=headers)


@asynccontextmanager
async def mock_http(
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    sleeps: Sleeps | None = None,
    clock: Clock | None = None,
    attempts: int = 3,
) -> AsyncIterator[Http]:
    """An Http whose every request is answered by `handler`."""
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        yield Http(
            client,
            retry=RetryPolicy(attempts=attempts),
            sleep=sleeps or Sleeps(),
            jitter=lambda: 1.0,
            now=clock or Clock(),
        )


class FakeApp:
    """The app's API with canned answers per path, the last one repeated; it records what it was
    sent. Any other path is a 404, as the app answers it."""

    def __init__(self, answers: dict[str, list[httpx.Response]]) -> None:
        self.answers = answers
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        queue = self.answers.get(request.url.path)
        if not queue:
            return json_response(404, {"error": "not found"})
        return queue.pop(0) if len(queue) > 1 else queue[0]
