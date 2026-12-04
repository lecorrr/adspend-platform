from collections.abc import Sequence
from datetime import date
from pathlib import Path

import pytest

from adspend.assistant.loop import Answer, Step
from adspend.assistant.types import AnswerStatus, ToolCall, ToolResult, Usage
from adspend.core.errors import AuthError, ConnectorError
from adspend.evals.cases import Case
from adspend.evals.report import Run, rate, report, wilson
from adspend.evals.runner import (
    MAX_WAIT_S,
    PacedModel,
    RunStopped,
    Trial,
    read_trials,
    run_cases,
    write_trial,
)
from tests.assistant_fakes import ScriptedModel, answer
from tests.support import Sleeps


def _case(case_id: str, status: str = "answered", **fields: object) -> Case:
    base: dict[str, object] = {
        "id": case_id,
        "split": "dev",
        "category": "lookup" if status == "answered" else "out_of_scope",
        "origin": "author",
        "lang": "en",
        "question": f"Question {case_id}?",
        "status": status,
    }
    if status == "answered":
        base["figures"] = ("select spend",)
    return Case.model_validate(base | fields)


def _answer(text: str, status: AnswerStatus = AnswerStatus.ANSWERED) -> Answer:
    call = ToolCall("monthly_report", {"first_month": "2026-11"})
    step = Step(10, Usage(100, 10, 5), "STOP", (call,), (ToolResult(call, ok=True, content={}),))
    return Answer(
        status=status,
        text=text,
        model="scripted",
        prompt_version="v1",
        steps=(step, step),
        usage=Usage(300, 30, 10),
        ms=2400,
        unsupported=("9.4%",) if "9.4%" in text else (),
    )


def _values(query: str) -> Sequence[object]:
    return [530660.29] if query == "select spend" else []


class Answers:
    """Answers each case from a list of outcomes: an answer, or an error to raise."""

    def __init__(self, *outcomes: Answer | ConnectorError) -> None:
        self.outcomes = list(outcomes)
        self.asked: list[str] = []

    async def __call__(self, case: Case) -> Answer:
        self.asked.append(case.id)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, ConnectorError):
            raise outcome
        return outcome


async def test_each_case_is_asked_graded_and_written_as_it_comes(tmp_path: Path) -> None:
    results = tmp_path / "results.jsonl"
    cases = [_case("spend"), _case("poem", "out_of_scope")]
    answers = Answers(
        _answer("530,660.29 UAH, 9.4% of it on Meta."), _answer("No.", AnswerStatus.ANSWERED)
    )

    trials = await run_cases(cases, 1, answers, _values, write_trial(results))

    assert [(t.case, t.passed) for t in trials] == [("spend", True), ("poem", False)]
    assert trials[1].failures == ("status: expected out_of_scope, got answered",)
    first = trials[0]
    assert (first.model_calls, first.input_tokens, first.ms) == (2, 300, 2400)
    assert (
        first.tools
        == ({"name": "monthly_report", "arguments": {"first_month": "2026-11"}, "ok": True},) * 2
    )
    assert first.unsupported == ("9.4%",)
    assert read_trials(results) == trials


async def test_a_resumed_run_asks_only_what_is_left(tmp_path: Path) -> None:
    cases = [_case("a"), _case("b")]
    answers = Answers(_answer("530,660.29"), _answer("530,660.29"))

    await run_cases(
        cases, 2, answers, _values, write_trial(tmp_path / "r.jsonl"), done=[("a", 1), ("b", 1)]
    )

    assert answers.asked == ["a", "b"]


async def test_a_rate_limit_is_waited_out_and_the_question_asked_again(tmp_path: Path) -> None:
    sleeps = Sleeps()
    limited = ConnectorError("Gemini", "too many requests", transient=True, retry_after_s=13.0)
    slow = ConnectorError("Gemini", "too many requests", transient=True, retry_after_s=999.0)
    answers = Answers(limited, slow, _answer("530,660.29"))

    (trial,) = await run_cases(
        [_case("a")], 1, answers, _values, write_trial(tmp_path / "r.jsonl"), sleep=sleeps
    )

    assert trial.passed
    assert sleeps.waits == [13.0, MAX_WAIT_S]


async def test_a_question_that_keeps_failing_is_recorded_as_an_error(tmp_path: Path) -> None:
    down = ConnectorError("Gemini", "HTTP 503: overloaded", transient=True)
    answers = Answers(down, down, down, down)

    (trial,) = await run_cases(
        [_case("a")], 1, answers, _values, write_trial(tmp_path / "r.jsonl"), sleep=Sleeps()
    )

    assert (trial.status, trial.error, trial.passed) == (
        "error",
        "Gemini: HTTP 503: overloaded",
        False,
    )


@pytest.mark.parametrize(
    "error",
    [
        AuthError("Gemini", "the API key was refused"),
        ConnectorError("Gemini", "the daily quota is used up", transient=False),
    ],
)
async def test_an_error_every_question_would_meet_stops_the_run(
    tmp_path: Path, error: ConnectorError
) -> None:
    results = tmp_path / "r.jsonl"
    answers = Answers(_answer("530,660.29"), error)

    with pytest.raises(RunStopped, match=str(error)):
        await run_cases([_case("a"), _case("b")], 1, answers, _values, write_trial(results))

    assert [t.case for t in read_trials(results)] == ["a"]


def test_a_results_file_that_is_not_trials_is_refused(tmp_path: Path) -> None:
    results = tmp_path / "r.jsonl"
    results.write_text('{"case": "a"}\n', encoding="utf-8")

    with pytest.raises(RunStopped, match="line 1: not a trial"):
        read_trials(results)


async def test_the_model_is_paced_to_its_limit_per_minute() -> None:
    sleeps = Sleeps()
    now = [100.0]
    paced = PacedModel(
        ScriptedModel([answer("x")]), per_minute=12, clock=lambda: now[0], sleep=sleeps
    )
    chat = paced.chat("S", (), (), "Q")

    await chat.step(())
    now[0] += 1.0
    await chat.step(())

    assert paced.name == "scripted"
    assert sleeps.waits == [4.0]


def test_the_wilson_interval_of_19_passes_in_20() -> None:
    low, high = wilson(19, 20)

    assert (round(low, 3), round(high, 3)) == (0.764, 0.991)
    assert wilson(0, 0) == (0.0, 1.0)
    assert wilson(10, 10)[1] == 1.0
    assert rate(19, 20) == "19 of 20, 95.0% (95% interval 76.4% to 99.1%)"


def test_the_report_breaks_the_rate_down_and_shows_every_failure() -> None:
    cases = [_case("spend"), _case("poem", "out_of_scope"), _case("spend-uk", lang="uk")]
    trials = [
        Trial(
            "spend", 1, "answered", "530,660.29 UAH", unsupported=("9.4%",), ms=2000, model_calls=2
        ),
        Trial("spend", 2, "answered", "530,660.29 UAH", ms=3000, model_calls=3),
        Trial("poem", 1, "answered", "Leaves fall.", failures=("status: expected out_of_scope",)),
        Trial("poem", 2, "out_of_scope", "I report on ad spend.", ms=1000, model_calls=1),
        Trial("spend-uk", 1, "error", error="Gemini: HTTP 503", failures=("Gemini: HTTP 503",)),
        Trial("gone", 1, "answered"),
    ]
    run = Run("gemini-3.5-flash-lite", "v1", date(2026, 12, 4), "dev", trials=2)

    text = report(run, cases, trials)

    assert text.startswith("# Assistant eval, dev split\n")
    assert "**Trials passed: 3 of 5, 60.0% (95% interval 23.1% to 88.2%).**" in text
    assert "Cases that passed every trial: 1 of 3, 33.3%" in text
    assert "| lookup | 2 of 3 | 67% |" in text
    assert "| uk | 0 of 1 | 0% |" in text
    assert "- Model calls: median 1.5, most 3." in text
    assert "1 of 5 answers state a figure that is neither" in text
    assert "- spend #1: 9.4%" in text
    assert "### poem #1 (out_of_scope, en)" in text
    assert "> Leaves fall." in text
    assert "> Gemini: HTTP 503" in text
    # A trial of a case no longer in the set is left out.
    assert "gone" not in text
