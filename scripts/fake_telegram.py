"""A stand-in for Telegram's Bot API, for the alerts' end-to-end check: n8n posts the app's alert
notices here instead of to a real chat, and the check reads back what arrived.

It answers sendMessage as Telegram does, refusing what Telegram refuses that matters here: a
token that is not a bot token, a message without a chat or text, and HTML that Telegram would
not parse. GET /messages lists what it took, oldest first. Standard library only, so it runs in
a plain Python image:

    python scripts/fake_telegram.py [--host 127.0.0.1] [--port 8081]
"""

import argparse
import json
import re
import signal
import sys
import threading
import time
from html.parser import HTMLParser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qsl

_SEND = re.compile(r"/bot(?P<token>\d+:[A-Za-z0-9_-]+)/sendMessage")
# The tags Telegram's HTML style knows; anything else is an error there.
_TAGS = frozenset(
    {"b", "strong", "i", "em", "u", "ins", "s", "strike", "del", "a", "code", "pre"}
    | {"span", "tg-spoiler", "tg-emoji", "blockquote"}
)


class HtmlProblem(Exception):
    pass


class _TelegramHtml(HTMLParser):
    """Telegram's rules for parse_mode HTML, the part a message can break: known tags only,
    closed in order, and every <, > and & that is not markup written as an entity."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.open: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag not in _TAGS:
            raise HtmlProblem(f'unsupported start tag "{tag}"')
        self.open.append(tag)

    def handle_endtag(self, tag: str) -> None:
        if not self.open or self.open.pop() != tag:
            raise HtmlProblem(f'unexpected end tag "{tag}"')

    def handle_data(self, data: str) -> None:
        if "<" in data or ">" in data:
            raise HtmlProblem("a < or > that is not part of a tag")

    def handle_entityref(self, name: str) -> None:
        if name not in {"lt", "gt", "amp", "quot"}:
            raise HtmlProblem(f"unsupported entity &{name};")


def check_html(text: str) -> None:
    """Raises HtmlProblem where Telegram would answer "can't parse entities"."""
    if re.search(r"&(?![A-Za-z]+;|#\d+;|#x[0-9a-fA-F]+;)", text):
        raise HtmlProblem("an & that is not an entity")
    parser = _TelegramHtml()
    parser.feed(text)
    parser.close()
    if parser.open:
        raise HtmlProblem(f'unclosed tag "{parser.open[-1]}"')


class Messages:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._taken: list[dict[str, Any]] = []

    def take(self, token: str, fields: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            message = {
                "message_id": len(self._taken) + 1,
                "date": int(time.time()),
                "chat": {"id": fields["chat_id"]},
                "text": fields["text"],
            }
            self._taken.append({"token": token, **fields, "message_id": message["message_id"]})
        return message

    def all(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._taken)


def send_message(messages: Messages, token: str, fields: dict[str, Any]) -> tuple[int, object]:
    """Telegram's answer to sendMessage: the message taken, or why not."""
    problem = _problem(fields)
    if problem:
        return _refusal(HTTPStatus.BAD_REQUEST, problem)
    return HTTPStatus.OK, {"ok": True, "result": messages.take(token, fields)}


def _problem(fields: dict[str, Any]) -> str:
    if not fields.get("chat_id"):
        return "Bad Request: chat not found"
    if not str(fields.get("text", "")).strip():
        return "Bad Request: message text is empty"
    if fields.get("parse_mode") == "HTML":
        try:
            check_html(str(fields["text"]))
        except HtmlProblem as e:
            return f"Bad Request: can't parse entities: {e}"
    return ""


def _refusal(status: HTTPStatus, description: str) -> tuple[int, object]:
    return status, {"ok": False, "error_code": status.value, "description": description}


class _Handler(BaseHTTPRequestHandler):
    messages: Messages

    def do_GET(self) -> None:
        if self.path == "/messages":
            self._answer(HTTPStatus.OK, self.messages.all())
        else:
            self._answer(*_refusal(HTTPStatus.NOT_FOUND, "Not Found"))

    def do_POST(self) -> None:
        found = _SEND.fullmatch(self.path)
        if not found:
            self._answer(*_refusal(HTTPStatus.NOT_FOUND, "Not Found"))
            return
        try:
            fields = self._fields()
        except ValueError as e:
            self._answer(*_refusal(HTTPStatus.BAD_REQUEST, f"Bad Request: {e}"))
            return
        self._answer(*send_message(self.messages, found["token"], fields))

    def _fields(self) -> dict[str, Any]:
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        if "json" in (self.headers.get("Content-Type") or ""):
            fields = json.loads(body or "{}")
            if not isinstance(fields, dict):
                raise ValueError("the body is not a JSON object")
            return fields
        return dict(parse_qsl(body))

    def _answer(self, status: int, body: object) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: Any) -> None:
        print(f"fake Telegram: {format % args}", flush=True)


def serve(host: str, port: int) -> ThreadingHTTPServer:
    """The fake on `host`:`port` (0 for any free one), with no messages yet."""
    handler = type("Handler", (_Handler,), {"messages": Messages()})
    return ThreadingHTTPServer((host, port), handler)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8081)
    args = parser.parse_args()
    server = serve(args.host, args.port)
    # In a container it is process 1, which a SIGTERM does not stop unless it says so.
    signal.signal(signal.SIGTERM, lambda number, frame: sys.exit(0))
    print(f"fake Telegram on http://{args.host}:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
