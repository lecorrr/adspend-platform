"""The Gemini adapter against a fake of its REST API: the requests as sent, and the answers and
failures as Gemini's documentation gives them."""

import httpx2
import pytest

from adspend.assistant.config import GeminiConfig
from adspend.assistant.gemini import Gemini
from adspend.assistant.types import ToolCall, ToolResult, ToolSpec, Turn, Usage
from adspend.core.errors import AuthError, ConnectorError, ResponseShapeError
from tests.assistant_fakes import FakeGemini, function_call, gemini_error, gemini_turn

KEY = "AIza-test-key-not-real"
TOOLS = (
    ToolSpec("list_clients", "The clients.", {"type": "object", "properties": {}}),
    ToolSpec(
        "monthly_report",
        "Each client's months.",
        {
            "type": "object",
            "title": "monthly_reportArguments",
            "properties": {
                "first_month": {"type": "string", "title": "First Month", "pattern": "^x$"},
                "order_by": {"$ref": "#/$defs/Order", "exclusiveMinimum": 0},
            },
            "$defs": {"Order": {"type": "string", "enum": ["spend"], "title": "Order"}},
            "required": ["first_month"],
        },
    ),
)


async def test_the_first_turn_sends_the_prompt_the_tools_and_the_question() -> None:
    fake = FakeGemini([gemini_turn(function_call("monthly_report", {"first_month": "x"}, "c1"))])
    async with fake.client() as http:
        gemini = Gemini(GeminiConfig(api_key=KEY), http)
        chat = gemini.chat("You report.", TOOLS, (Turn("Before?", "Yes."),), "How much?")
        reply = await chat.step(())

    assert reply.calls == (ToolCall("monthly_report", {"first_month": "x"}, "c1"),)
    assert reply.usage == Usage(input_tokens=120, output_tokens=15, thinking_tokens=30)
    (request,) = fake.requests
    assert str(request.url) == (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        "gemini-3.5-flash-lite:generateContent"
    )
    assert request.headers["x-goog-api-key"] == KEY
    assert KEY not in str(request.url)
    body = fake.body(0)
    assert body["systemInstruction"] == {"parts": [{"text": "You report."}]}
    assert body["contents"] == [
        {"role": "user", "parts": [{"text": "Before?"}]},
        {"role": "model", "parts": [{"text": "Yes."}]},
        {"role": "user", "parts": [{"text": "How much?"}]},
    ]
    assert body["toolConfig"] == {"functionCallingConfig": {"mode": "ANY"}}
    assert body["generationConfig"] == {
        "maxOutputTokens": 4096,
        "thinkingConfig": {"thinkingLevel": "LOW"},
    }
    plain, declaration = body["tools"][0]["functionDeclarations"]
    # A tool without arguments goes without a schema.
    assert plain == {"name": "list_clients", "description": "The clients."}
    # Only the keywords Gemini reads, the enum inlined where the argument is.
    assert declaration == {
        "name": "monthly_report",
        "description": "Each client's months.",
        "parametersJsonSchema": {
            "type": "object",
            "properties": {
                "first_month": {"type": "string", "pattern": "^x$"},
                "order_by": {"type": "string", "enum": ["spend"]},
            },
            "required": ["first_month"],
        },
    }


async def test_the_models_turn_goes_back_unchanged_with_the_results_of_its_calls() -> None:
    signed = function_call("monthly_report", {"first_month": "x"}, "c1") | {
        "thoughtSignature": "c2lnbmVk"
    }
    fake = FakeGemini([gemini_turn({"text": "thinking", "thought": True}, signed), gemini_turn()])
    async with fake.client() as http:
        chat = Gemini(GeminiConfig(api_key=KEY), http).chat("S", TOOLS, (), "Q")
        first = await chat.step(())
        call = first.calls[0]
        await chat.step(
            (
                ToolResult(call, ok=True, content={"months": []}),
                ToolResult(ToolCall("list_clients", {}), ok=False, content="no such tool"),
            )
        )

    assert first.text == ""
    contents = fake.body(1)["contents"]
    assert contents[1] == {
        "role": "model",
        "parts": [{"text": "thinking", "thought": True}, signed],
    }
    assert contents[2] == {
        "role": "user",
        "parts": [
            {
                "functionResponse": {
                    "name": "monthly_report",
                    "response": {"result": {"months": []}},
                    "id": "c1",
                }
            },
            {"functionResponse": {"name": "list_clients", "response": {"error": "no such tool"}}},
        ],
    }


async def test_without_a_thinking_level_none_is_sent() -> None:
    fake = FakeGemini([gemini_turn()])
    async with fake.client() as http:
        chat = Gemini(GeminiConfig(api_key=KEY, thinking=""), http).chat("S", TOOLS, (), "Q")
        reply = await chat.step(())

    assert "thinkingConfig" not in fake.body(0)["generationConfig"]
    assert reply.calls == ()
    assert reply.finish == "STOP"


async def test_text_beside_the_calls_is_kept_and_an_odd_turn_has_no_calls() -> None:
    fake = FakeGemini(
        [
            gemini_turn({"text": "Let me check. "}, function_call("list_clients", {})),
            {"candidates": [{"finishReason": "MALFORMED_FUNCTION_CALL"}]},
        ]
    )
    async with fake.client() as http:
        chat = Gemini(GeminiConfig(api_key=KEY), http).chat("S", TOOLS, (), "Q")
        talking = await chat.step(())
        broken = await chat.step(())

    assert talking.text == "Let me check. "
    assert talking.calls == (ToolCall("list_clients", {}, None),)
    assert (broken.calls, broken.finish, broken.usage) == ((), "MALFORMED_FUNCTION_CALL", Usage())


@pytest.mark.parametrize(
    ("response", "error", "message", "transient", "wait"),
    [
        (
            gemini_error(
                400,
                "API key not valid. Please pass a valid API key.",
                {"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": "API_KEY_INVALID"},
            ),
            AuthError,
            "the API key was refused: API key not valid",
            False,
            None,
        ),
        (
            gemini_error(403, "Permission denied"),
            AuthError,
            "the API key was refused",
            False,
            None,
        ),
        (
            gemini_error(404, "models/gemini-9 is not found"),
            ConnectorError,
            "no model 'gemini-3.5-flash-lite': models/gemini-9 is not found",
            False,
            None,
        ),
        (
            gemini_error(
                429,
                "Quota exceeded for metric generate_content_free_tier_requests",
                {
                    "@type": "type.googleapis.com/google.rpc.QuotaFailure",
                    "violations": [{"quotaId": "GenerateRequestsPerMinutePerProjectPerModel"}],
                },
                {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "13s"},
            ),
            ConnectorError,
            "too many requests: Quota exceeded",
            True,
            13.0,
        ),
        (
            gemini_error(
                429,
                "Quota exceeded",
                {
                    "@type": "type.googleapis.com/google.rpc.QuotaFailure",
                    "violations": [
                        {"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}
                    ],
                },
            ),
            ConnectorError,
            "the daily quota is used up: Quota exceeded",
            False,
            None,
        ),
        (gemini_error(503, "The model is overloaded."), ConnectorError, "HTTP 503", True, None),
        (gemini_error(400, "Invalid JSON payload"), ConnectorError, "HTTP 400", False, None),
        (
            httpx2.Response(502, text="<html>bad gateway</html>"),
            ConnectorError,
            "HTTP 502: Bad Gateway",
            True,
            None,
        ),
    ],
)
async def test_failures_say_what_happened_and_whether_waiting_helps(
    response: httpx2.Response,
    error: type[ConnectorError],
    message: str,
    transient: bool,
    wait: float | None,
) -> None:
    fake = FakeGemini([response])
    async with fake.client() as http:
        chat = Gemini(GeminiConfig(api_key=KEY), http).chat("S", TOOLS, (), "Q")
        with pytest.raises(error, match=message) as raised:
            await chat.step(())

    assert (raised.value.transient, raised.value.retry_after_s) == (transient, wait)
    assert KEY not in str(raised.value)


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        ({"promptFeedback": {"blockReason": "SAFETY"}}, "the question was blocked \\(SAFETY\\)"),
        ({"candidates": []}, "no candidate came back"),
    ],
)
async def test_an_answer_without_a_candidate_is_an_error(
    answer: dict[str, object], message: str
) -> None:
    fake = FakeGemini([answer])
    async with fake.client() as http:
        chat = Gemini(GeminiConfig(api_key=KEY), http).chat("S", TOOLS, (), "Q")
        with pytest.raises(ConnectorError, match=message):
            await chat.step(())


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (httpx2.Response(200, text="not json"), "the answer is not JSON"),
        (httpx2.Response(200, json=[1]), "not a JSON object"),
        (httpx2.Response(200, json={"candidates": ["x"]}), "a candidate is not a JSON object"),
        (
            httpx2.Response(200, json=gemini_turn({"functionCall": {"args": {}}})),
            "a function call has no name",
        ),
        (
            httpx2.Response(200, json=gemini_turn({"functionCall": {"name": "f", "args": [1]}})),
            "the arguments of f are not an object",
        ),
    ],
)
async def test_an_answer_of_another_shape_is_a_shape_error(
    response: httpx2.Response, message: str
) -> None:
    fake = FakeGemini([response])
    async with fake.client() as http:
        chat = Gemini(GeminiConfig(api_key=KEY), http).chat("S", TOOLS, (), "Q")
        with pytest.raises(ResponseShapeError, match=message):
            await chat.step(())


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        (httpx2.ReadTimeout("slow"), "no answer in time"),
        (httpx2.ConnectError("refused"), "cannot reach the API: refused"),
    ],
)
async def test_a_network_failure_is_worth_another_try(
    failure: httpx2.HTTPError, message: str
) -> None:
    def fail(request: httpx2.Request) -> httpx2.Response:
        raise failure

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(fail)) as http:
        chat = Gemini(GeminiConfig(api_key=KEY), http).chat("S", TOOLS, (), "Q")
        with pytest.raises(ConnectorError, match=message) as raised:
            await chat.step(())

    assert raised.value.transient


def test_without_a_key_there_is_no_model() -> None:
    with pytest.raises(AuthError, match="no API key; create one in Google AI Studio"):
        Gemini(GeminiConfig(api_key=""), httpx2.AsyncClient())


def test_the_key_stays_out_of_the_configs_repr() -> None:
    assert KEY not in repr(GeminiConfig(api_key=KEY))
