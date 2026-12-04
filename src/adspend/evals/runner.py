"""Running the eval set: every case, as many trials as asked, each result written as it comes.

A trial is one line of JSON in the results file, so a run that a daily quota stops can go on the
next day where it left off, and the report is built from the file alone. A rate limit is waited
out and the question asked again; a refused key, a bad request or a used-up daily quota stops the
run, since every later question would fail the same way.
"""

import json
import logging
import time
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path

import anyio

from adspend.assistant.loop import Answer
from adspend.assistant.types import Chat, Model, Reply, ToolResult, ToolSpec, Turn
from adspend.core.errors import AdspendError, ConnectorError
from adspend.evals.cases import Case
from adspend.evals.graders import Values, grade

log = logging.getLogger(__name__)

# How often a question is asked again after a rate limit, and the longest wait in between.
RETRIES = 3
MAX_WAIT_S = 120.0
_DEFAULT_WAIT_S = 30.0


class RunStopped(AdspendError):
    """The run cannot go on: the trials so far are kept, and --resume carries on from them."""


@dataclass(frozen=True, slots=True)
class Trial:
    case: str
    trial: int
    status: str
    text: str = ""
    failures: tuple[str, ...] = ()
    unsupported: tuple[str, ...] = ()
    tools: tuple[dict[str, object], ...] = ()
    model_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    thinking_tokens: int = 0
    ms: int = 0
    stopped: str = ""
    error: str = ""
    model: str = ""
    prompt_version: str = ""

    @property
    def passed(self) -> bool:
        return not self.failures and not self.error

    @property
    def key(self) -> tuple[str, int]:
        return self.case, self.trial


type Ask = Callable[[Case], Awaitable[Answer]]


async def run_cases(
    cases: Sequence[Case],
    trials: int,
    ask: Ask,
    values: Values,
    write: Callable[[Trial], None],
    done: Iterable[tuple[str, int]] = (),
    sleep: Callable[[float], Awaitable[None]] = anyio.sleep,
) -> list[Trial]:
    """Asks every case `trials` times, except the trials already done, and grades each answer."""
    finished = set(done)
    results: list[Trial] = []
    for trial in range(1, trials + 1):
        for case in cases:
            if (case.id, trial) in finished:
                continue
            result = await _trial(case, trial, ask, values, sleep)
            write(result)
            results.append(result)
            mark = "pass" if result.passed else "FAIL"
            log.info("%s %s #%d %s", mark, case.id, trial, "; ".join(result.failures))
    return results


async def _trial(
    case: Case,
    trial: int,
    ask: Ask,
    values: Values,
    sleep: Callable[[float], Awaitable[None]],
) -> Trial:
    for attempt in range(RETRIES + 1):
        try:
            answer = await ask(case)
        except ConnectorError as e:
            if not e.transient:
                raise RunStopped(str(e)) from e
            if attempt == RETRIES:
                return Trial(case.id, trial, status="error", error=str(e), failures=(str(e),))
            wait = min(e.retry_after_s or _DEFAULT_WAIT_S, MAX_WAIT_S)
            log.warning("%s: %s; asking again in %.0f s", case.id, e, wait)
            await sleep(wait)
            continue
        return _graded(case, trial, answer, values)
    raise AssertionError("unreachable")  # pragma: no cover


def _graded(case: Case, trial: int, answer: Answer, values: Values) -> Trial:
    failures = grade(case, answer.status.value, answer.text, values).failures
    if answer.stopped:
        failures = (f"no reply: {answer.stopped}", *failures)
    return Trial(
        case=case.id,
        trial=trial,
        status=answer.status.value,
        text=answer.text,
        failures=failures,
        unsupported=answer.unsupported,
        tools=tuple(_tool(result) for result in answer.results),
        model_calls=len(answer.steps),
        input_tokens=answer.usage.input_tokens,
        output_tokens=answer.usage.output_tokens,
        thinking_tokens=answer.usage.thinking_tokens,
        ms=answer.ms,
        stopped=answer.stopped,
        model=answer.model,
        prompt_version=answer.prompt_version,
    )


def _tool(result: ToolResult) -> dict[str, object]:
    return {"name": result.call.name, "arguments": dict(result.call.arguments), "ok": result.ok}


def write_trial(path: Path) -> Callable[[Trial], None]:
    """Appends each trial to the results file at once, so a stopped run loses nothing."""

    def write(trial: Trial) -> None:
        with path.open("a", encoding="utf-8") as results:
            results.write(json.dumps(asdict(trial), ensure_ascii=False) + "\n")

    return write


def read_trials(path: Path) -> list[Trial]:
    if not path.is_file():
        return []
    trials = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            data = json.loads(line)
            data["failures"] = tuple(data.get("failures", ()))
            data["unsupported"] = tuple(data.get("unsupported", ()))
            data["tools"] = tuple(data.get("tools", ()))
            trials.append(Trial(**data))
        except (ValueError, TypeError) as e:
            raise RunStopped(f"{path}, line {number}: not a trial: {e}") from e
    return trials


@dataclass
class PacedModel:
    """Spaces a model's calls out so a run stays under a limit of requests per minute."""

    model: Model
    per_minute: int
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], Awaitable[None]] = anyio.sleep
    _last: float | None = field(default=None, init=False)

    @property
    def name(self) -> str:
        return self.model.name

    def chat(
        self, system: str, tools: Sequence[ToolSpec], history: Sequence[Turn], question: str
    ) -> Chat:
        return _PacedChat(self, self.model.chat(system, tools, history, question))

    async def wait(self) -> None:
        gap = 60.0 / self.per_minute
        if self._last is not None:
            remaining = self._last + gap - self.clock()
            if remaining > 0:
                await self.sleep(remaining)
        self._last = self.clock()


class _PacedChat:
    def __init__(self, paced: PacedModel, chat: Chat) -> None:
        self._paced = paced
        self._chat = chat

    async def step(self, results: Sequence[ToolResult]) -> Reply:
        await self._paced.wait()
        return await self._chat.step(results)
