"""Asking the assistant from the app.

A question is kept first, in one short transaction that also holds the daily limits, so two
people asking at once cannot both take the last question of the day. The model is then called
outside any transaction: Gemini over HTTPS, and the warehouse through its MCP server, with an
identity token for the server's address on Google Cloud. The answer, or why there is none, goes
back on the same row with what it took. The row is closed whatever happens, so an error of the
app's own still shows as an error, and is raised for the log as well.
"""

import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

import anyio
import httpx2
from django.conf import settings
from django.db import connection, transaction
from django.utils import timezone

from adspend import __version__
from adspend.assistant.gemini import Gemini
from adspend.assistant.loop import Answer, Limits, ask
from adspend.assistant.mcp_tools import SOURCE, connect
from adspend.assistant.types import Model, Toolbox, Turn
from adspend.core.errors import ConnectorError
from adspend.web.assistant.models import Conversation, Exchange, ExchangeStatus
from adspend.web.config import AssistantSettings

log = logging.getLogger(__name__)

# The earlier answers of a conversation the model reads with a new question.
HISTORY = 3
# Cloud Run ends a request after 60 seconds, so the answer has to be in well before.
LIMITS = Limits(seconds=40.0)
# A question still waiting after this was lost with its request; the page says so.
LOST_AFTER = timedelta(minutes=2)
# Any constant of this app's own will do: one question is counted against the limits at a time.
_LIMITS_LOCK = 0x41D5_0002
_TIMEOUT_S = 30.0


class LimitReached(Exception):
    """No more questions today, for this person or for everyone; the message says which."""


@dataclass(frozen=True, slots=True)
class Allowance:
    asked: int
    limit: int

    @property
    def left(self) -> int:
        return max(0, self.limit - self.asked)


def assistant_settings() -> AssistantSettings:
    configured: AssistantSettings = settings.ADSPEND_ASSISTANT
    return configured


def allowance(user_id: int, now: datetime) -> Allowance:
    asked = Exchange.objects.filter(conversation__user_id=user_id, asked_at__gte=_day_start(now))
    return Allowance(asked.count(), assistant_settings().daily_questions)


def start(
    user_id: int, conversation: Conversation | None, question: str, now: datetime
) -> Exchange:
    """Keeps the question, in a new conversation when none is given, unless a limit is reached."""
    limits = assistant_settings()
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", [_LIMITS_LOCK])
        today = Exchange.objects.filter(asked_at__gte=_day_start(now))
        mine = today.filter(conversation__user_id=user_id).count()
        if mine >= limits.daily_questions:
            raise LimitReached(
                f"you have asked {mine} questions today, the most a day; "
                "the count starts again at midnight"
            )
        if today.count() >= limits.daily_total:
            raise LimitReached(
                "the assistant has answered as many questions today as it may; "
                "it can answer again after midnight"
            )
        if conversation is None:
            conversation = Conversation.objects.create(
                user_id=user_id, started_at=now, title=_title(question)
            )
        return Exchange.objects.create(conversation=conversation, question=question, asked_at=now)


def answer(exchange: Exchange, today: date, now: Callable[[], datetime]) -> Exchange:
    """Puts the kept question to the model and keeps what comes back."""
    history = _history(exchange)
    try:
        result = anyio.run(_ask, exchange.question, history, today)
    except ConnectorError as e:
        log.warning("assistant: exchange %d failed: %s", exchange.pk, e)
        again = "Try again in a minute." if e.transient else "Asking again will not help today."
        _fail(exchange, f"{e}. {again}", now())
        return exchange
    except Exception:
        _fail(exchange, "An error in the app itself; it is in the app's log.", now())
        raise
    _record(exchange, result, now())
    log.info(
        "assistant: exchange %d %s in %d ms, %d model calls, %d tool calls",
        exchange.pk,
        exchange.status,
        exchange.ms,
        exchange.model_calls,
        len(exchange.tools),
    )
    return exchange


async def _ask(question: str, history: tuple[Turn, ...], today: date) -> Answer:
    async with open_assistant(assistant_settings()) as (model, toolbox):
        return await ask(
            question, model=model, toolbox=toolbox, today=today, history=history, limits=LIMITS
        )


@asynccontextmanager
async def open_assistant(configured: AssistantSettings) -> AsyncIterator[tuple[Model, Toolbox]]:
    """Gemini and the warehouse's tools, for one question."""
    if configured.gemini is None or not configured.mcp_url:
        raise ConnectorError("the assistant", "it is not set up here", transient=False)
    headers = await anyio.to_thread.run_sync(identity_headers, configured.mcp_audience)
    async with (
        gemini_http() as http,
        connect(configured.mcp_url, headers=headers, timeout_s=_TIMEOUT_S) as toolbox,
    ):
        yield Gemini(configured.gemini, http), toolbox


def gemini_http() -> httpx2.AsyncClient:
    """The HTTP client Gemini is called with; the tests put a fake Gemini behind it."""
    return httpx2.AsyncClient(
        timeout=httpx2.Timeout(_TIMEOUT_S), headers={"User-Agent": f"adspend-web/{__version__}"}
    )


def identity_headers(audience: str) -> dict[str, str]:
    """The identity token Cloud Run asks of a caller of a private service; none locally."""
    if not audience:
        return {}
    from google.auth import exceptions as google_errors
    from google.auth.transport import requests as google_requests
    from google.oauth2 import id_token

    try:
        token = id_token.fetch_id_token(google_requests.Request(), audience)
    except google_errors.GoogleAuthError as e:
        raise ConnectorError(
            SOURCE, f"no identity token for {audience}: {e}", transient=True
        ) from e
    return {"Authorization": f"Bearer {token}"}


def _history(exchange: Exchange) -> tuple[Turn, ...]:
    earlier = (
        Exchange.objects.filter(
            conversation_id=exchange.conversation_id,
            asked_at__lte=exchange.asked_at,
            status=ExchangeStatus.ANSWERED,
        )
        .exclude(pk=exchange.pk)
        .order_by("-asked_at", "-pk")[:HISTORY]
    )
    return tuple(Turn(e.question, e.answer) for e in reversed(earlier))


def _fail(exchange: Exchange, error: str, now: datetime) -> None:
    exchange.status = ExchangeStatus.FAILED
    exchange.error = error
    exchange.answered_at = now
    exchange.save(update_fields=["status", "error", "answered_at"])


def _record(exchange: Exchange, result: Answer, now: datetime) -> None:
    exchange.status = ExchangeStatus(result.status.value)
    exchange.answer = result.text
    exchange.error = f"No answer: {result.stopped}." if result.stopped else ""
    exchange.unsupported = list(result.unsupported)
    exchange.tools = [
        {
            "name": r.call.name,
            # Pairs, in the model's order: Postgres keeps no order of a JSON object's keys.
            "arguments": [[name, value] for name, value in r.call.arguments.items()],
            "ok": r.ok,
            "ms": r.ms,
            **({} if r.ok else {"error": str(r.content)[:500]}),
        }
        for r in result.results
    ]
    exchange.model = result.model
    exchange.prompt_version = result.prompt_version
    exchange.model_calls = len(result.steps)
    exchange.input_tokens = result.usage.input_tokens
    exchange.output_tokens = result.usage.output_tokens
    exchange.thinking_tokens = result.usage.thinking_tokens
    exchange.ms = result.ms
    exchange.answered_at = now
    exchange.save()


def _day_start(now: datetime) -> datetime:
    """Midnight in the agency's time zone, where the daily counts start."""
    return timezone.make_aware(datetime.combine(timezone.localdate(now), time.min))


def _title(question: str) -> str:
    title = " ".join(question.split())
    return title if len(title) <= 120 else title[:119].rstrip() + "…"
