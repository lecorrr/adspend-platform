"""Stand-ins for the assistant's model: a scripted one behind the port, and a fake Gemini API that
answers the REST calls the real adapter makes, so the adapter's requests are checked as sent."""

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

import httpx2

from adspend.assistant.types import Json, Reply, ToolCall, ToolResult, ToolSpec, Turn, Usage

SPEND: Json = {"months": [{"client_id": "kvitka", "month": "2026-11-01", "spend_uah": "530660.29"}]}

# One turn of a script: given the question and the results of the last turn, the next reply.
type Script = Callable[[str, Sequence[ToolResult]], Reply]


def call(name: str, **arguments: Json) -> Reply:
    return Reply(calls=(ToolCall(name, arguments, f"id-{name}"),), usage=Usage(100, 10, 5))


def answer(text: str, status: str = "answered") -> Reply:
    return Reply(
        calls=(ToolCall("answer", {"status": status, "text": text}),), usage=Usage(200, 20)
    )


@dataclass
class ScriptedModel:
    """Plays a fixed list of turns for every question, or a function of what came back."""

    turns: Sequence[Reply | Script]
    name: str = "scripted"
    chats: list["ScriptedChat"] = field(default_factory=list)

    def chat(
        self, system: str, tools: Sequence[ToolSpec], history: Sequence[Turn], question: str
    ) -> "ScriptedChat":
        chat = ScriptedChat(self.turns, system, tuple(tools), tuple(history), question)
        self.chats.append(chat)
        return chat


@dataclass
class ScriptedChat:
    turns: Sequence[Reply | Script]
    system: str
    tools: tuple[ToolSpec, ...]
    history: tuple[Turn, ...]
    question: str
    received: list[tuple[ToolResult, ...]] = field(default_factory=list)

    async def step(self, results: Sequence[ToolResult]) -> Reply:
        self.received.append(tuple(results))
        turn = self.turns[min(len(self.received), len(self.turns)) - 1]
        return turn if isinstance(turn, Reply) else turn(self.question, results)


@dataclass
class FakeGemini:
    """Gemini's generateContent endpoint: records each request and answers from a list."""

    answers: list[httpx2.Response | dict[str, Any]]
    requests: list[httpx2.Request] = field(default_factory=list)

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        reply = self.answers.pop(0)
        return reply if isinstance(reply, httpx2.Response) else httpx2.Response(200, json=reply)

    def client(self) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=httpx2.MockTransport(self.handle))

    def body(self, index: int) -> dict[str, Any]:
        loaded: dict[str, Any] = json.loads(self.requests[index].content)
        return loaded


def gemini_turn(
    *parts: dict[str, Any], finish: str = "STOP", usage: dict[str, int] | None = None
) -> dict[str, Any]:
    """A generateContent answer as the REST API sends it."""
    return {
        "candidates": [
            {"content": {"role": "model", "parts": list(parts)}, "finishReason": finish}
        ],
        "usageMetadata": usage
        or {"promptTokenCount": 120, "candidatesTokenCount": 15, "thoughtsTokenCount": 30},
        "modelVersion": "gemini-3.5-flash-lite",
    }


def function_call(name: str, args: dict[str, Any], call_id: str | None = None) -> dict[str, Any]:
    part: dict[str, Any] = {"functionCall": {"name": name, "args": args}}
    if call_id:
        part["functionCall"]["id"] = call_id
    return part


def gemini_error(status: int, message: str, *details: dict[str, Any]) -> httpx2.Response:
    return httpx2.Response(
        status,
        json={"error": {"code": status, "message": message, "details": list(details)}},
    )


@dataclass
class FakeToolbox:
    """Two data tools: a call answers with SPEND, or fails for the client acme."""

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
