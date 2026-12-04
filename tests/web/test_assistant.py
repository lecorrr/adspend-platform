"""The assistant's page: who may ask, the daily limits, what is kept of each question and how it
shows. Most tests put a scripted model and a fake toolbox behind the page; the last ones run
the real Gemini adapter, against a fake Gemini API, and the warehouse's real MCP server over
HTTP, the way the app works on Cloud Run."""

import threading
from collections.abc import AsyncIterator, Iterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.db import connection
from django.test import Client as Browser
from django.test import override_settings

from adspend.assistant.config import GeminiConfig
from adspend.assistant.prompt import PROMPT_VERSION
from adspend.assistant.types import Json, Model, Reply, Toolbox, ToolResult, Turn
from adspend.core.errors import ConnectorError
from adspend.web.assistant import service
from adspend.web.assistant.models import Conversation, Exchange, ExchangeStatus
from adspend.web.config import AssistantSettings
from adspend.web.pages import common
from tests.assistant_fakes import (
    FakeGemini,
    FakeToolbox,
    ScriptedModel,
    answer,
    call,
    function_call,
    gemini_turn,
)
from tests.conftest import McpServer

# 11:00 in Kyiv; the day there began at 22:00 UTC on 3 December.
NOW = datetime(2026, 12, 4, 9, 0, tzinfo=UTC)
MIDNIGHT_IN_KYIV = datetime(2026, 12, 3, 22, 0, tzinfo=UTC)
READY = AssistantSettings(
    mcp_url="http://adspend-mcp:8090/mcp",
    mcp_audience="",
    gemini=GeminiConfig("test-key"),
    daily_questions=3,
    daily_total=5,
)
REPLY = "Kvitka spent 530 660.29 UAH in November."

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _december(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(common, "today", lambda: date(2026, 12, 4))
    monkeypatch.setattr(common, "now", lambda: NOW)


@dataclass
class Fakes:
    model: ScriptedModel
    toolbox: FakeToolbox


@pytest.fixture
def assistant(monkeypatch: pytest.MonkeyPatch) -> Iterator[Fakes]:
    """The assistant set up, with a scripted model and the fake toolbox in place of Gemini and
    the MCP server: one tool call, then the reply."""
    fakes = Fakes(
        ScriptedModel([call("monthly_report", client_ids=["kvitka"]), answer(REPLY)]),
        FakeToolbox(),
    )

    @asynccontextmanager
    async def opened(configured: AssistantSettings) -> AsyncIterator[tuple[Model, Toolbox]]:
        assert configured.ready
        yield fakes.model, fakes.toolbox

    monkeypatch.setattr(service, "open_assistant", opened)
    with override_settings(ADSPEND_ASSISTANT=READY):
        yield fakes


def _signed_in(user: User) -> Browser:
    browser = Browser()
    browser.force_login(user)
    return browser


def _ask(user: User, question: str = "How much did Kvitka spend in November?", **form: Any) -> Any:
    return _signed_in(user).post("/assistant/ask", {"question": question, **form})


def _asked(user: User, at: datetime, count: int = 1, **fields: Any) -> list[Exchange]:
    """Earlier questions of `user`, answered unless `fields` say otherwise, each in a
    conversation of its own."""
    asked = []
    for number in range(count):
        conversation = Conversation.objects.create(user=user, started_at=at, title=f"Q{number}")
        answered = {
            "question": f"Q{number}",
            "status": ExchangeStatus.ANSWERED,
            "answer": "A.",
            "answered_at": at,
        }
        asked.append(
            Exchange.objects.create(conversation=conversation, asked_at=at, **(answered | fields))
        )
    return asked


# Who may ask


def test_the_page_and_the_question_ask_to_sign_in_first() -> None:
    page = Browser().get("/assistant/")
    asked = Browser().post("/assistant/ask", {"question": "Hi"})

    assert page.status_code == asked.status_code == 302
    assert page["Location"].startswith("/accounts/login/?next=")
    assert not Exchange.objects.exists()


@pytest.mark.usefixtures("assistant")
def test_an_account_without_a_role_may_not_ask() -> None:
    nobody = User.objects.create_user("nobody")

    assert _signed_in(nobody).get("/assistant/").status_code == 403
    assert _ask(nobody).status_code == 403
    assert not Exchange.objects.exists()


@pytest.mark.usefixtures("assistant")
@pytest.mark.parametrize("role", ["viewer", "manager", "lead"])
def test_every_role_may_ask(request: pytest.FixtureRequest, role: str) -> None:
    user = request.getfixturevalue(role)

    page = _signed_in(user).get("/assistant/").content.decode()
    asked = _ask(user)

    assert 'href="/assistant/"' in page
    assert "An AI model, Gemini, answers" in page
    assert asked.status_code == 302
    assert Exchange.objects.get().status == ExchangeStatus.ANSWERED


def test_without_gemini_or_the_mcp_server_the_page_says_it_is_not_set_up(viewer: User) -> None:
    page = _signed_in(viewer).get("/assistant/").content.decode()
    asked = _signed_in(viewer).post("/assistant/ask", {"question": "Hi"}, follow=True)

    assert "The assistant is not set up here" in page
    assert '<button type="submit" disabled>Ask</button>' in page
    assert "The assistant is not set up here." in asked.content.decode()
    assert not Conversation.objects.exists()


# A question and what is kept of it


def test_a_question_is_answered_and_kept_with_what_it_took(assistant: Fakes, viewer: User) -> None:
    asked = _ask(viewer, "  How much did Kvitka spend in November?  ")

    exchange = Exchange.objects.get()
    assert asked["Location"] == f"/assistant/{exchange.conversation_id}/#q{exchange.pk}"
    assert exchange.conversation.user == viewer
    assert exchange.conversation.title == exchange.question
    assert exchange.question == "How much did Kvitka spend in November?"
    assert (exchange.status, exchange.answer, exchange.error) == (
        ExchangeStatus.ANSWERED,
        REPLY,
        "",
    )
    assert (exchange.asked_at, exchange.answered_at) == (NOW, NOW)
    assert exchange.tools == [
        {"name": "monthly_report", "arguments": [["client_ids", ["kvitka"]]], "ok": True, "ms": 12}
    ]
    assert exchange.unsupported == []
    assert (exchange.model, exchange.prompt_version, exchange.model_calls) == (
        "scripted",
        PROMPT_VERSION,
        2,
    )
    assert (exchange.input_tokens, exchange.output_tokens, exchange.thinking_tokens) == (
        300,
        30,
        5,
    )
    assert assistant.model.chats[0].question == exchange.question
    assert assistant.model.chats[0].history == ()


def test_the_conversation_shows_each_answer_with_how_it_was_answered(
    assistant: Fakes, viewer: User
) -> None:
    # Postgres would put these keys in another order, by their length.
    months: dict[str, Json] = {
        "first_month": "2026-11",
        "last_month": "2026-11",
        "by_platform": True,
    }
    assistant.model.turns = [call("monthly_report", client_ids=["kvitka"], **months), answer(REPLY)]
    _ask(viewer)
    conversation = Conversation.objects.get()

    page = _signed_in(viewer).get(f"/assistant/{conversation.pk}/").content.decode()

    assert REPLY in page
    assert (
        "monthly_report(client_ids=[&quot;kvitka&quot;], first_month=&quot;2026-11&quot;, "
        "last_month=&quot;2026-11&quot;, by_platform=true)" in page
    )
    assert f"Prompt {PROMPT_VERSION}; 2" in page
    assert f'<input type="hidden" name="conversation" value="{conversation.pk}"' in page
    assert "2 of 3 questions left today" in page


def test_a_follow_up_reads_the_last_three_answers_of_its_conversation(
    assistant: Fakes, viewer: User
) -> None:
    # Begun yesterday, so the daily limit leaves room for one more today.
    conversation = Conversation.objects.create(user=viewer, started_at=NOW, title="Spend")
    for number, status in enumerate(["answered"] * 3 + ["failed", "answered"]):
        Exchange.objects.create(
            conversation=conversation,
            question=f"Q{number}",
            asked_at=MIDNIGHT_IN_KYIV - timedelta(hours=5 - number),
            status=status,
            answer=f"A{number}" if status == "answered" else "",
            answered_at=MIDNIGHT_IN_KYIV,
        )
    _asked(viewer, NOW)  # another conversation's answers stay out of this one

    asked = _ask(viewer, "And in October?", conversation=conversation.pk)

    assert asked.status_code == 302
    assert assistant.model.chats[0].history == (
        Turn("Q1", "A1"),
        Turn("Q2", "A2"),
        Turn("Q4", "A4"),
    )
    assert conversation.exchanges.count() == 6


def test_another_persons_conversation_is_as_good_as_missing(
    assistant: Fakes, viewer: User, manager: User
) -> None:
    (theirs,) = _asked(manager, NOW)

    assert _signed_in(viewer).get(f"/assistant/{theirs.conversation_id}/").status_code == 404
    assert _ask(viewer, "And theirs?", conversation=theirs.conversation_id).status_code == 404
    assert Exchange.objects.count() == 1
    assert assistant.model.chats == []


@pytest.mark.usefixtures("assistant")
@pytest.mark.parametrize("question", ["", "   ", "x" * 1001])
def test_an_empty_or_long_question_is_not_asked(viewer: User, question: str) -> None:
    asked = _signed_in(viewer).post("/assistant/ask", {"question": question}, follow=True)

    assert "Write a question of up to 1000 characters." in asked.content.decode()
    assert not Exchange.objects.exists()


# The daily limits


@pytest.mark.usefixtures("assistant")
def test_each_person_may_ask_so_many_questions_a_day_from_midnight_in_kyiv(
    viewer: User, manager: User
) -> None:
    _asked(viewer, MIDNIGHT_IN_KYIV - timedelta(seconds=1))  # the day before, in Kyiv
    _asked(viewer, MIDNIGHT_IN_KYIV, count=2)

    third = _ask(viewer)
    fourth = _signed_in(viewer).post("/assistant/ask", {"question": "One more?"}, follow=True)
    page = _signed_in(viewer).get("/assistant/").content.decode()

    assert third.status_code == 302
    assert (
        "Not asked: you have asked 3 questions today, the most a day; the count starts again at "
        "midnight." in fourth.content.decode()
    )
    assert "0 of 3 questions left today" in page
    assert '<button type="submit" disabled>Ask</button>' in page
    assert Exchange.objects.filter(conversation__user=viewer).count() == 4
    assert _ask(manager).status_code == 302  # the others' count is their own


@pytest.mark.usefixtures("assistant")
def test_everyones_questions_together_have_a_daily_limit(
    viewer: User, manager: User, lead: User
) -> None:
    _asked(manager, MIDNIGHT_IN_KYIV, count=3)
    _asked(lead, NOW, count=2)

    refused = _signed_in(viewer).post("/assistant/ask", {"question": "Hi"}, follow=True)

    assert (
        "Not asked: the assistant has answered as many questions today as it may; it can answer "
        "again after midnight." in refused.content.decode()
    )
    assert not Exchange.objects.filter(conversation__user=viewer).exists()


@pytest.mark.django_db(transaction=True)
@override_settings(ADSPEND_ASSISTANT=READY)
def test_people_asking_at_the_same_moment_cannot_all_take_the_last_question() -> None:
    _asked(User.objects.create_user("early"), NOW, count=READY.daily_total - 1)
    users = [User.objects.create_user(f"user{n}").pk for n in range(10)]
    start = threading.Barrier(len(users))
    outcomes: list[str] = []

    def ask(user_id: int) -> None:
        try:
            start.wait()
            service.start(user_id, None, "The last one?", NOW)
            outcomes.append("asked")
        except service.LimitReached:
            outcomes.append("refused")
        finally:
            connection.close()

    threads = [threading.Thread(target=ask, args=(user_id,)) for user_id in users]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert sorted(outcomes) == ["asked"] + ["refused"] * (len(users) - 1)
    assert Exchange.objects.count() == READY.daily_total


# When there is no answer


def _raising(error: Exception) -> Any:
    def turn(question: str, results: Sequence[ToolResult]) -> Reply:
        raise error

    return turn


@pytest.mark.parametrize(
    ("error", "shown"),
    [
        (
            ConnectorError("Gemini", "the daily quota is used up: Quota exceeded", transient=False),
            "Gemini: the daily quota is used up: Quota exceeded. Asking again will not help today.",
        ),
        (
            ConnectorError(
                "the warehouse's MCP server", "calling pacing: timed out", transient=True
            ),
            "the warehouse&#x27;s MCP server: calling pacing: timed out. Try again in a minute.",
        ),
    ],
)
def test_a_service_that_fails_is_named_and_the_question_closed(
    assistant: Fakes, viewer: User, error: ConnectorError, shown: str
) -> None:
    assistant.model.turns = [_raising(error)]

    page = _signed_in(viewer).post("/assistant/ask", {"question": "Hi"}, follow=True)

    exchange = Exchange.objects.get()
    assert (exchange.status, exchange.answered_at) == (ExchangeStatus.FAILED, NOW)
    assert shown in page.content.decode()
    assert exchange.get_status_display() in page.content.decode()


def test_an_error_of_the_app_itself_closes_the_question_and_is_raised(
    assistant: Fakes, viewer: User
) -> None:
    assistant.model.turns = [_raising(RuntimeError("a bug"))]

    with pytest.raises(RuntimeError, match="a bug"):
        _ask(viewer)

    exchange = Exchange.objects.get()
    assert exchange.status == ExchangeStatus.FAILED
    assert exchange.error == "An error in the app itself; it is in the app's log."


def test_a_model_that_never_replies_is_stopped_and_says_why(assistant: Fakes, viewer: User) -> None:
    assistant.model.turns = [call("monthly_report", client_ids=["kvitka"])]

    page = _signed_in(viewer).post("/assistant/ask", {"question": "Hi"}, follow=True)

    exchange = Exchange.objects.get()
    assert exchange.status == ExchangeStatus.INCOMPLETE
    assert exchange.error == f"No answer: no reply after {service.LIMITS.steps} turns of the model."
    assert exchange.model_calls == service.LIMITS.steps
    assert "no answer in time" in page.content.decode()


def test_a_figure_the_tools_did_not_give_is_flagged_on_the_page(
    assistant: Fakes, viewer: User
) -> None:
    assistant.model.turns = [
        call("monthly_report", client_ids=["kvitka"]),
        answer("Kvitka spent 530 660.29 UAH, about 999 UAH a day."),
    ]

    page = _signed_in(viewer).post("/assistant/ask", {"question": "Hi"}, follow=True)

    assert Exchange.objects.get().unsupported == ["999"]
    assert "Not found in what the tools returned: 999." in page.content.decode()


def test_the_question_and_the_answer_are_shown_as_text(assistant: Fakes, viewer: User) -> None:
    assistant.model.turns = [answer("<script>alert('a')</script>", status="out_of_scope")]

    page = _signed_in(viewer).post(
        "/assistant/ask", {"question": "<img src=x onerror=alert(1)>"}, follow=True
    )

    text = page.content.decode()
    assert "<script>alert" not in text
    assert "&lt;script&gt;alert(&#x27;a&#x27;)&lt;/script&gt;" in text
    assert "&lt;img src=x onerror=alert(1)&gt;" in text
    assert "not about ad spend" in text


def test_a_question_left_waiting_too_long_says_its_answer_was_lost(viewer: User) -> None:
    (lost,) = _asked(
        viewer,
        NOW - service.LOST_AFTER - timedelta(seconds=1),
        status=ExchangeStatus.PENDING,
        answer="",
        answered_at=None,
    )
    (waiting,) = _asked(
        viewer,
        NOW - timedelta(seconds=30),
        status=ExchangeStatus.PENDING,
        answer="",
        answered_at=None,
    )
    browser = _signed_in(viewer)

    assert (
        "No answer came back" in browser.get(f"/assistant/{lost.conversation_id}/").content.decode()
    )
    assert (
        "No answer came back"
        not in browser.get(f"/assistant/{waiting.conversation_id}/").content.decode()
    )


# The leads read every question in the admin


def test_a_lead_reads_the_questions_in_the_admin_and_cannot_change_them(lead: User) -> None:
    (exchange,) = _asked(User.objects.create_user("someone"), NOW, question="Kvitka's spend?")
    lead.is_staff = True
    lead.save()
    browser = _signed_in(lead)

    listed = browser.get("/admin/assistant/exchange/")

    assert listed.status_code == 200
    assert "Kvitka&#x27;s spend?" in listed.content.decode()
    assert browser.get(f"/admin/assistant/exchange/{exchange.pk}/change/").status_code == 200
    assert browser.post(f"/admin/assistant/exchange/{exchange.pk}/change/", {}).status_code == 403
    assert browser.get("/admin/assistant/exchange/add/").status_code == 403
    assert browser.post(f"/admin/assistant/exchange/{exchange.pk}/delete/").status_code == 403


def test_an_account_manager_does_not_read_the_others_questions(manager: User) -> None:
    manager.is_staff = True
    manager.save()

    assert _signed_in(manager).get("/admin/assistant/exchange/").status_code == 403


# The real adapter and the real MCP server


def test_the_whole_path_from_the_page_to_gemini_and_the_warehouse(
    monkeypatch: pytest.MonkeyPatch, warehouse_mcp: McpServer, viewer: User
) -> None:
    audience = "https://adspend-mcp-123456789.europe-west1.run.app"
    configured = replace(READY, mcp_url=warehouse_mcp.url, mcp_audience=audience)
    gemini = FakeGemini(
        [
            gemini_turn(function_call("pacing", {"client_ids": ["kvitka"]}, "c1")),
            gemini_turn(
                function_call(
                    "answer",
                    {"status": "answered", "text": "Kvitka has spent 67 735.03 UAH so far."},
                    "c2",
                )
            ),
        ]
    )
    monkeypatch.setattr(service, "gemini_http", gemini.client)
    monkeypatch.setattr(
        "google.oauth2.id_token.fetch_id_token",
        lambda request, wanted: f"token-for-{wanted}",
    )

    with override_settings(ADSPEND_ASSISTANT=configured):
        asked = _ask(viewer, "How is Kvitka pacing?")

    exchange = Exchange.objects.get()
    assert asked.status_code == 302
    assert (exchange.status, exchange.answer, exchange.unsupported) == (
        ExchangeStatus.ANSWERED,
        "Kvitka has spent 67 735.03 UAH so far.",
        [],
    )
    assert [tool["name"] for tool in exchange.tools] == ["pacing"]
    assert exchange.tools[0]["ok"] is True
    assert (exchange.model, exchange.input_tokens, exchange.thinking_tokens) == (
        "gemini-3.5-flash-lite",
        240,
        60,
    )
    assert warehouse_mcp.authorizations[-1] == f"Bearer token-for-{audience}"
    assert gemini.requests[0].headers["x-goog-api-key"] == "test-key"
    declared = [tool["name"] for tool in gemini.body(0)["tools"][0]["functionDeclarations"]]
    assert {"list_clients", "pacing", "answer"} <= set(declared)
    returned = gemini.body(1)["contents"][-1]["parts"][0]["functionResponse"]
    assert returned["name"] == "pacing"
    assert "67735.03" in str(returned["response"])


def test_no_identity_token_is_a_failure_to_try_again(monkeypatch: pytest.MonkeyPatch) -> None:
    from google.auth import exceptions as google_errors

    def refuse(request: object, audience: str) -> str:
        raise google_errors.DefaultCredentialsError("no credentials here")

    monkeypatch.setattr("google.oauth2.id_token.fetch_id_token", refuse)

    with pytest.raises(
        ConnectorError, match="no identity token for https://mcp: no credentials"
    ) as raised:
        service.identity_headers("https://mcp")

    assert raised.value.transient
    assert service.identity_headers("") == {}


async def test_an_assistant_that_is_not_set_up_is_not_opened() -> None:
    with pytest.raises(ConnectorError, match="the assistant: it is not set up here"):
        async with service.open_assistant(replace(READY, gemini=None)):
            pass


async def test_gemini_is_called_with_the_apps_name_and_a_timeout() -> None:
    async with service.gemini_http() as http:
        assert http.headers["User-Agent"].startswith("adspend-web/")
        assert http.timeout.read == 30.0
