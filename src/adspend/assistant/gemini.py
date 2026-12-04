"""Gemini over its REST API: one generateContent call per turn of the loop.

Called directly rather than through an SDK, so what goes out is exactly what this module writes:
the system prompt, the conversation, the tools as JSON Schema, and each of the model's own turns
sent back unchanged, thought signatures included, as Gemini 3 requires. Function calling is forced
(mode ANY): every turn is data tools or the answer tool, so the loop always knows where it is.

The key travels in a header, never in a URL, and no message here repeats it.
"""

import logging
import re
from collections.abc import Mapping, Sequence
from typing import Final
from urllib.parse import quote

import httpx2

from adspend.assistant.config import GeminiConfig
from adspend.assistant.types import (
    Json,
    Reply,
    ToolCall,
    ToolResult,
    ToolSpec,
    Turn,
    Usage,
)
from adspend.core.errors import AuthError, ConnectorError, ResponseShapeError

log = logging.getLogger(__name__)

SOURCE: Final = "Gemini"

# The JSON Schema keywords Gemini reads in parametersJsonSchema; the rest are left out.
_SCHEMA_KEYWORDS = frozenset(
    {
        "type",
        "format",
        "description",
        "default",
        "items",
        "minItems",
        "maxItems",
        "enum",
        "properties",
        "required",
        "minProperties",
        "maxProperties",
        "minimum",
        "maximum",
        "minLength",
        "maxLength",
        "pattern",
        "additionalProperties",
        "anyOf",
        "oneOf",
        "uniqueItems",
    }
)
_DELAY = re.compile(r"(\d+(?:\.\d+)?)s")


class Gemini:
    """The model behind the loop. The HTTP client belongs to the caller, with its timeouts."""

    def __init__(self, config: GeminiConfig, http: httpx2.AsyncClient) -> None:
        if not config.api_key:
            raise AuthError(SOURCE, "no API key; create one in Google AI Studio")
        self._config = config
        self._http = http

    @property
    def name(self) -> str:
        return self._config.model

    def chat(
        self, system: str, tools: Sequence[ToolSpec], history: Sequence[Turn], question: str
    ) -> "GeminiChat":
        contents: list[dict[str, Json]] = []
        for turn in history:
            contents.append({"role": "user", "parts": [{"text": turn.question}]})
            contents.append({"role": "model", "parts": [{"text": turn.answer}]})
        contents.append({"role": "user", "parts": [{"text": question}]})
        return GeminiChat(self._config, self._http, system, tools, contents)


class GeminiChat:
    def __init__(
        self,
        config: GeminiConfig,
        http: httpx2.AsyncClient,
        system: str,
        tools: Sequence[ToolSpec],
        contents: list[dict[str, Json]],
    ) -> None:
        self._config = config
        self._http = http
        self._contents = contents
        generation: dict[str, Json] = {"maxOutputTokens": config.max_output_tokens}
        if config.thinking:
            generation["thinkingConfig"] = {"thinkingLevel": config.thinking.upper()}
        self._fixed: dict[str, Json] = {
            "systemInstruction": {"parts": [{"text": system}]},
            "tools": [{"functionDeclarations": [_declaration(tool) for tool in tools]}],
            "toolConfig": {"functionCallingConfig": {"mode": "ANY"}},
            "generationConfig": generation,
        }

    async def step(self, results: Sequence[ToolResult]) -> Reply:
        if results:
            self._contents.append({"role": "user", "parts": [_response(r) for r in results]})
        contents: list[Json] = list(self._contents)
        body: dict[str, Json] = {**self._fixed, "contents": contents}
        answer = await self._post(body)
        reply, content = _reply(answer)
        # Sent back as it came, so the model's thought signatures go with it.
        self._contents.append(content)
        return reply

    async def _post(self, body: dict[str, Json]) -> Mapping[str, object]:
        model = quote(self._config.model, safe="")
        url = f"{self._config.base_url}/v1beta/models/{model}:generateContent"
        try:
            response = await self._http.post(
                url, json=body, headers={"x-goog-api-key": self._config.api_key}
            )
        except httpx2.TimeoutException as e:
            raise ConnectorError(SOURCE, "no answer in time", transient=True) from e
        except httpx2.TransportError as e:
            raise ConnectorError(SOURCE, f"cannot reach the API: {e}", transient=True) from e
        if response.status_code != 200:
            raise _failure(response, self._config.model)
        try:
            answer = response.json()
        except ValueError as e:
            raise ResponseShapeError(SOURCE, "the answer is not JSON") from e
        if not isinstance(answer, dict):
            raise ResponseShapeError(SOURCE, "the answer is not a JSON object")
        return answer


def _declaration(tool: ToolSpec) -> dict[str, Json]:
    parameters = dict(tool.parameters)
    definitions = parameters.pop("$defs", None)
    inlined = _inline(parameters, definitions if isinstance(definitions, dict) else {})
    declaration: dict[str, Json] = {"name": tool.name, "description": tool.description}
    # A tool without arguments goes without a schema, as Gemini's documentation has it.
    if isinstance(inlined, dict) and inlined.get("properties"):
        declaration["parametersJsonSchema"] = _schema(inlined)
    return declaration


def _inline(schema: Json, definitions: dict[str, Json]) -> Json:
    """The schema with each local $ref replaced by what it refers to, as pydantic writes an
    enum: the model reads the choices where the argument is, not at the end."""
    if isinstance(schema, list):
        return [_inline(item, definitions) for item in schema]
    if not isinstance(schema, dict):
        return schema
    reference = schema.get("$ref")
    if isinstance(reference, str) and reference.startswith("#/$defs/"):
        target = definitions.get(reference.removeprefix("#/$defs/"))
        if isinstance(target, dict):
            rest = {key: value for key, value in schema.items() if key != "$ref"}
            return _inline({**target, **rest}, definitions)
    return {key: _inline(value, definitions) for key, value in schema.items()}


def _schema(schema: Json) -> Json:
    """The schema with only the keywords Gemini reads, at every depth."""
    if isinstance(schema, list):
        return [_schema(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    kept: dict[str, Json] = {}
    for key, value in schema.items():
        if key not in _SCHEMA_KEYWORDS:
            continue
        if key == "properties" and isinstance(value, dict):
            kept[key] = {name: _schema(item) for name, item in value.items()}
        elif key in ("enum", "required", "default"):
            kept[key] = value
        else:
            kept[key] = _schema(value)
    return kept


def _response(result: ToolResult) -> dict[str, Json]:
    answer: dict[str, Json] = {"result": result.content} if result.ok else {"error": result.content}
    response: dict[str, Json] = {"name": result.call.name, "response": answer}
    if result.call.id:
        response["id"] = result.call.id
    return {"functionResponse": response}


def _reply(answer: Mapping[str, object]) -> tuple[Reply, dict[str, Json]]:
    candidates = answer.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        feedback = answer.get("promptFeedback")
        reason = feedback.get("blockReason") if isinstance(feedback, dict) else None
        detail = f"the question was blocked ({reason})" if reason else "no candidate came back"
        raise ConnectorError(SOURCE, detail, transient=False)
    candidate = candidates[0]
    if not isinstance(candidate, dict):
        raise ResponseShapeError(SOURCE, "a candidate is not a JSON object")
    content = candidate.get("content")
    if not isinstance(content, dict):
        content = {"role": "model", "parts": []}
    found = content.get("parts")
    parts: list[Json] = found if isinstance(found, list) else []
    calls = tuple(_call(call) for call in map(_function_call, parts) if call is not None)
    # A thought is the model's own reasoning, not text meant for anyone.
    said = [part for part in parts if isinstance(part, dict) and not part.get("thought")]
    text = "".join(str(part.get("text", "")) for part in said)
    finish = str(candidate.get("finishReason", ""))
    reply = Reply(calls=calls, text=text, usage=_usage(answer.get("usageMetadata")), finish=finish)
    return reply, content


def _function_call(part: Json) -> dict[str, Json] | None:
    call = part.get("functionCall") if isinstance(part, dict) else None
    return call if isinstance(call, dict) else None


def _call(call: dict[str, Json]) -> ToolCall:
    name = call.get("name")
    if not isinstance(name, str) or not name:
        raise ResponseShapeError(SOURCE, "a function call has no name")
    arguments = call.get("args")
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        raise ResponseShapeError(SOURCE, f"the arguments of {name} are not an object")
    call_id = call.get("id")
    return ToolCall(name, arguments, call_id if isinstance(call_id, str) else None)


def _usage(metadata: object) -> Usage:
    if not isinstance(metadata, dict):
        return Usage()

    def count(key: str) -> int:
        value = metadata.get(key)
        return value if isinstance(value, int) else 0

    return Usage(
        input_tokens=count("promptTokenCount"),
        output_tokens=count("candidatesTokenCount"),
        thinking_tokens=count("thoughtsTokenCount"),
    )


def _failure(response: httpx2.Response, model: str) -> ConnectorError:
    status = response.status_code
    error = _error(response)
    message = str(error.get("message", "")) or response.reason_phrase
    found = error.get("details")
    details: list[object] = found if isinstance(found, list) else []
    reasons = {str(d.get("reason", "")) for d in details if isinstance(d, dict)}
    if status in (401, 403) or "API_KEY_INVALID" in reasons:
        return AuthError(SOURCE, f"the API key was refused: {message}")
    if status == 404:
        return ConnectorError(SOURCE, f"no model {model!r}: {message}", transient=False)
    if status == 429:
        return _quota(message, details)
    transient = status >= 500
    return ConnectorError(SOURCE, f"HTTP {status}: {message}", transient=transient)


def _quota(message: str, details: list[object]) -> ConnectorError:
    """A rate or quota limit, with the wait Gemini asks for. A daily quota resets at midnight
    Pacific time, so a wait of hours is no use to a person asking now."""
    delay: float | None = None
    daily = False
    for detail in details:
        if not isinstance(detail, dict):
            continue
        found = _DELAY.fullmatch(str(detail.get("retryDelay", "")))
        if found:
            delay = float(found.group(1))
        for violation in detail.get("violations") or ():
            if isinstance(violation, dict) and "PerDay" in str(violation.get("quotaId", "")):
                daily = True
    what = "the daily quota is used up" if daily else "too many requests"
    return ConnectorError(SOURCE, f"{what}: {message}", transient=not daily, retry_after_s=delay)


def _error(response: httpx2.Response) -> dict[str, object]:
    try:
        answer = response.json()
    except ValueError:
        return {}
    error = answer.get("error") if isinstance(answer, dict) else None
    return error if isinstance(error, dict) else {}
