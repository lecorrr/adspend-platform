from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date

import anyio
import pytest

from adspend.assistant.loop import MAX_REPLY_CHARS, Limits, ask
from adspend.assistant.prompt import PROMPT_VERSION
from adspend.assistant.types import (
    AnswerStatus,
    Json,
    Reply,
    ToolCall,
    ToolResult,
    ToolSpec,
    Turn,
    Usage,
)
from adspend.core.errors import ConfigError
from tests.assistant_fakes import ScriptedModel, answer, call

TODAY = date(2026, 12, 4)
SPEND: Json = {"months": [{"client_id": "kvitka", "month": "2026-11-01", "spend_uah": "530660.29"}]}


@dataclass
class FakeToolbox:
    """Two data tools; a call answers from `results`, or fails for an unknown client."""

    calls: list[ToolCall] = field(default_factory=list)
    specs_listed: int = 0

    async def specs(self) -> tuple[ToolSpec, ...]:
        self.specs_listed += 1
        return (
            ToolSpec("list_clients", "The clients.", {"type": "object", "properties": {}}),
            ToolSpec("monthly_report", "Months.", {"type": "object", "properties": {}}),
        )

    async def call(self, call: ToolCall) -> ToolResult:
        self.calls.append(call)
        if call.arguments.get("client_ids") == ["acme"]:
            return ToolResult(call, ok=False, content="no client has the id 'acme'")
        return ToolResult(call, ok=True, content=SPEND, ms=12)


async def test_the_model_calls_tools_until_it_answers_and_every_turn_is_traced() -> None:
    model = ScriptedModel(
        [
            call("list_clients"),
            call("monthly_report", first_month="2026-11", last_month="2026-11"),
            answer("Kvitka Flowers spent 530,660.29 UAH in November 2026."),
        ]
    )
    toolbox = FakeToolbox()

    result = await ask("How much?", model=model, toolbox=toolbox, today=TODAY)

    assert result.status is AnswerStatus.ANSWERED
    assert result.text == "Kvitka Flowers spent 530,660.29 UAH in November 2026."
    assert result.unsupported == ()
    assert (result.model, result.prompt_version) == ("scripted", PROMPT_VERSION)
    assert [step.calls[0].name for step in result.steps] == [
        "list_clients",
        "monthly_report",
        "answer",
    ]
    assert result.usage == Usage(400, 40, 10)
    assert [r.content for r in result.results] == [SPEND, SPEND]
    chat = model.chats[0]
    # The results of each turn go back to the model on the next one.
    assert [len(received) for received in chat.received] == [0, 1, 1]
    assert [t.name for t in chat.tools] == ["list_clients", "monthly_report", "answer"]
    assert "Today is 2026-12-04, a Friday, in Kyiv." in chat.system


async def test_the_earlier_turns_of_a_conversation_go_to_the_model() -> None:
    model = ScriptedModel([answer("In October, 537,330.99 UAH.")])
    earlier = (Turn("November?", "530,660.29 UAH."),)

    result = await ask(
        "And October?", model=model, toolbox=FakeToolbox(), today=TODAY, history=earlier
    )

    assert model.chats[0].history == earlier
    # The figure is in no tool result: it is flagged, the earlier answer's figure is not.
    assert result.unsupported == ("537,330.99",)


async def test_a_figure_no_tool_returned_is_flagged() -> None:
    model = ScriptedModel(
        [call("monthly_report"), answer("Kvitka spent 530,660.29 UAH, 9.4% of the total.")]
    )

    result = await ask("Share?", model=model, toolbox=FakeToolbox(), today=TODAY)

    assert result.unsupported == ("9.4%",)


async def test_an_answer_given_with_other_calls_is_refused_until_it_comes_alone() -> None:
    both = Reply(
        calls=(
            ToolCall("monthly_report", {}, "a"),
            ToolCall("answer", {"status": "answered", "text": "Guessing."}, "b"),
        )
    )
    model = ScriptedModel([both, answer("530,660.29 UAH.")])
    toolbox = FakeToolbox()

    result = await ask("How much?", model=model, toolbox=toolbox, today=TODAY)

    assert result.text == "530,660.29 UAH."
    refused = model.chats[0].received[1]
    assert [(r.call.name, r.ok) for r in refused] == [("monthly_report", True), ("answer", False)]
    assert "call answer on its own" in str(refused[1].content)


async def test_an_unknown_tool_and_a_failing_call_reach_the_model_as_errors() -> None:
    model = ScriptedModel(
        [
            Reply(
                calls=(
                    ToolCall("delete_client", {}),
                    ToolCall("monthly_report", {"client_ids": ["acme"]}),
                )
            ),
            answer("No such client.", "not_in_data"),
        ]
    )
    toolbox = FakeToolbox()

    result = await ask("Acme?", model=model, toolbox=toolbox, today=TODAY)

    assert result.status is AnswerStatus.NOT_IN_DATA
    errors = model.chats[0].received[1]
    assert [r.ok for r in errors] == [False, False]
    assert errors[0].content == "there is no tool 'delete_client'"
    # Only the known tool reached the toolbox.
    assert [c.name for c in toolbox.calls] == ["monthly_report"]


async def test_tool_calls_stop_at_the_limit_and_the_model_hears_why() -> None:
    three = Reply(calls=tuple(ToolCall("list_clients", {}) for _ in range(3)))
    model = ScriptedModel([three, answer("Done.")])
    toolbox = FakeToolbox()

    await ask("?", model=model, toolbox=toolbox, today=TODAY, limits=Limits(tool_calls=2))

    assert len(toolbox.calls) == 2
    assert "a question may call tools 2 times" in str(model.chats[0].received[1][2].content)


async def test_a_model_that_never_answers_stops_at_the_turn_limit() -> None:
    model = ScriptedModel([call("list_clients")])

    result = await ask("?", model=model, toolbox=FakeToolbox(), today=TODAY, limits=Limits(steps=3))

    assert result.status is AnswerStatus.INCOMPLETE
    assert result.stopped == "no reply after 3 turns of the model"
    assert len(result.steps) == 3
    assert result.text == ""


async def test_a_question_stops_when_its_input_tokens_run_out() -> None:
    heavy = Reply(calls=(ToolCall("list_clients", {}),), usage=Usage(input_tokens=600))
    model = ScriptedModel([heavy])

    result = await ask(
        "?", model=model, toolbox=FakeToolbox(), today=TODAY, limits=Limits(input_tokens=1000)
    )

    assert result.stopped == "the question used more than 1000 input tokens"
    assert len(result.steps) == 2


async def test_a_question_stops_at_its_time_limit() -> None:
    class Slow:
        name = "slow"

        def chat(self, *_: object) -> "Slow":
            return self

        async def step(self, results: Sequence[ToolResult]) -> Reply:
            await anyio.sleep(5)
            raise AssertionError("the time limit should have stopped this")

    result = await ask(
        "?", model=Slow(), toolbox=FakeToolbox(), today=TODAY, limits=Limits(seconds=0.05)
    )

    assert result.stopped == "no reply within 0.05 seconds"


async def test_a_reply_without_any_call_stops_with_the_models_reason() -> None:
    model = ScriptedModel([Reply(calls=(), text="Hmm.", finish="MALFORMED_FUNCTION_CALL")])

    result = await ask("?", model=model, toolbox=FakeToolbox(), today=TODAY)

    assert result.stopped == (
        "the model replied without calling answer (it stopped with MALFORMED_FUNCTION_CALL)"
    )


@pytest.mark.parametrize(
    ("arguments", "problem"),
    [
        ({"status": "sure", "text": "Yes."}, "status must be one of answered, not_in_data"),
        ({"status": "answered", "text": "  "}, "text must be the reply, and not empty"),
        ({"status": "incomplete", "text": "Hm."}, "not 'incomplete'"),
    ],
)
async def test_a_malformed_answer_goes_back_to_the_model(
    arguments: dict[str, str], problem: str
) -> None:
    bad = Reply(calls=(ToolCall("answer", arguments),))
    model = ScriptedModel([bad, answer("Fixed.")])

    result = await ask("?", model=model, toolbox=FakeToolbox(), today=TODAY)

    assert result.text == "Fixed."
    (refused,) = model.chats[0].received[1]
    assert problem in str(refused.content)


async def test_an_overlong_reply_is_cut() -> None:
    model = ScriptedModel([answer("word " * MAX_REPLY_CHARS)])

    result = await ask("?", model=model, toolbox=FakeToolbox(), today=TODAY)

    assert len(result.text) == MAX_REPLY_CHARS
    assert result.text.endswith("…")


async def test_a_data_tool_may_not_take_the_name_that_ends_a_turn() -> None:
    class Clashing(FakeToolbox):
        async def specs(self) -> tuple[ToolSpec, ...]:
            return (ToolSpec("answer", "Mine.", {"type": "object"}),)

    with pytest.raises(ConfigError, match="a data tool may not be called 'answer'"):
        await ask("?", model=ScriptedModel([]), toolbox=Clashing(), today=TODAY)
