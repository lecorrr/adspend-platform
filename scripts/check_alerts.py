"""The alerts' end-to-end check, as CI runs it on the compose stack: the app receives a day's
pacing that opens an alert for Kvitka, then a day that resolves it; the relay sends both notices
to n8n, signed, and n8n posts them to the fake Telegram. It passes when both messages arrived
there, in order, word for word as the app wrote them, in the chat n8n was set up with.

    python3 scripts/check_alerts.py [--app URL] [--telegram URL] [--wait SECONDS]

The app's API token is ADSPEND_WEB_API_TOKEN and the chat ADSPEND_TELEGRAM_CHAT_ID, as the
compose file has them. Standard library only, like the fake Telegram it reads.
"""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from typing import Any

OPENED = (
    "\N{WARNING SIGN}\N{VARIATION SELECTOR-16} <b>Kvitka Flowers is over budget in December "
    "2026</b>\n"
    "Through 2 December it has spent 143.1\N{NO-BREAK SPACE}% of what its budget's pace expects "
    "by then."
)
RESOLVED = (
    "\N{WHITE HEAVY CHECK MARK} <b>Kvitka Flowers: the over budget alert for December 2026 is "
    "resolved</b>\nBack on track as of 3 December."
)


class Failed(Exception):
    pass


def pacing_row(day: int, status: str, spend: str, pacing: str) -> dict[str, Any]:
    """Kvitka's December 2026 through `day`, as the daily job would send it."""
    return {
        "client_id": "kvitka",
        "month": "2026-12-01",
        "through_day": f"2026-12-{day:02d}",
        "days_elapsed": day,
        "days_in_month": 31,
        "budget_uah": "650000.00",
        "spend_to_date_uah": spend,
        "expected_to_date_uah": f"{650000 * day / 31:.2f}",
        "pacing": pacing,
        "projected_spend_uah": f"{float(spend) * 31 / day:.2f}",
        "status": status,
    }


def _call(method: str, url: str, token: str = "", body: object = None) -> Any:
    if not url.startswith(("http://", "https://")):
        raise Failed(f"{url} is not an http:// or https:// address")
    request = urllib.request.Request(url, method=method)  # noqa: S310 - http(s) only, as checked
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, data, timeout=30) as response:  # noqa: S310 - as above
            return json.load(response)
    except urllib.error.HTTPError as e:
        raise Failed(f"{method} {url}: {e.code} {e.read().decode()[:500]}") from e


def _send_pacing(app: str, token: str, day: int, row: dict[str, Any], change: str) -> None:
    answer = _call("PUT", f"{app}/api/v1/pacing/2026-12-{day:02d}", token, {"rows": [row]})
    if answer["alerts"][change] != 1:
        raise Failed(f"the pacing of 2026-12-{day:02d} should have {change} one alert: {answer}")
    print(f"ok   pacing of 2026-12-{day:02d}: one alert {change}", flush=True)


def _wait_for(telegram: str, count: int, wait_s: float) -> list[dict[str, Any]]:
    deadline = time.monotonic() + wait_s
    while True:
        messages: list[dict[str, Any]] = _call("GET", f"{telegram}/messages")
        if len(messages) >= count:
            return messages
        if time.monotonic() > deadline:
            raise Failed(f"{len(messages)} messages reached Telegram in {wait_s:g} s, not {count}")
        time.sleep(1)


def _check(message: dict[str, Any], chat: str, text: str) -> None:
    if str(message.get("chat_id")) != chat:
        raise Failed(f"a message went to chat {message.get('chat_id')}, not {chat}")
    if message.get("parse_mode") != "HTML":
        raise Failed(f"a message was not sent as HTML: {message}")
    if message.get("text") != text:
        raise Failed(f"a message said {message.get('text')!r}, not {text!r}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--app", default="http://127.0.0.1:8000")
    parser.add_argument("--telegram", default="http://127.0.0.1:8081")
    parser.add_argument("--wait", type=float, default=120.0, help="seconds for each message")
    args = parser.parse_args()
    token = os.environ.get("ADSPEND_WEB_API_TOKEN", "")
    chat = os.environ.get("ADSPEND_TELEGRAM_CHAT_ID", "")
    try:
        if not token or not chat:
            raise Failed("set ADSPEND_WEB_API_TOKEN and ADSPEND_TELEGRAM_CHAT_ID")
        if _call("GET", f"{args.telegram}/messages"):
            raise Failed("the fake Telegram already has messages; start it afresh")
        _send_pacing(args.app, token, 2, pacing_row(2, "over", "60000.00", "1.431"), "opened")
        _check(_wait_for(args.telegram, 1, args.wait)[0], chat, OPENED)
        print("ok   the opening reached Telegram through n8n", flush=True)
        resolving = pacing_row(3, "on_track", "62000.00", "0.986")
        _send_pacing(args.app, token, 3, resolving, "resolved")
        _check(_wait_for(args.telegram, 2, args.wait)[1], chat, RESOLVED)
        print("ok   the resolution reached Telegram through n8n, after the opening", flush=True)
    except Failed as e:
        print(f"FAILED: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
