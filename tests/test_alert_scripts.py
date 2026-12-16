"""The alerts' tooling outside the app: the fake Telegram that CI's end-to-end check posts to, the
check's own pacing rows, and the script that sets n8n up, run against a stand-in for n8n's
command line. The workflow itself runs in n8n only in CI's alerts job."""

import json
import os
import shutil
import signal
import subprocess
import sys
import threading
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import pytest

from adspend.core.pacing import PacingStatus, parse_pacing_document
from tests.support import ROOT, load_script

WORKFLOW = ROOT / "n8n" / "pacing-alerts.json"
SETUP = ROOT / "n8n" / "setup.mjs"
BOT_TOKEN = "1234567890:AAtests-only-bot-token-tests-only"
CHAT = "-1001234567890"


fake_telegram = load_script("fake_telegram")
check_alerts = load_script("check_alerts")


# The fake Telegram


@pytest.fixture
def telegram() -> Iterator[str]:
    server = fake_telegram.serve("127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def test_the_fake_telegram_takes_a_message_and_lists_it(telegram: str) -> None:
    sent = httpx.post(
        f"{telegram}/bot{BOT_TOKEN}/sendMessage",
        json={"chat_id": CHAT, "text": "<b>Kvitka</b> &amp; co", "parse_mode": "HTML"},
    )
    by_form = httpx.post(
        f"{telegram}/bot{BOT_TOKEN}/sendMessage", data={"chat_id": "42", "text": "plain"}
    )

    assert sent.status_code == by_form.status_code == 200
    assert sent.json()["ok"] is True
    assert sent.json()["result"]["message_id"] == 1
    assert sent.json()["result"]["chat"] == {"id": CHAT}
    assert [
        (m["token"], m["chat_id"], m["text"]) for m in httpx.get(f"{telegram}/messages").json()
    ] == [
        (BOT_TOKEN, CHAT, "<b>Kvitka</b> &amp; co"),
        (BOT_TOKEN, "42", "plain"),
    ]


@pytest.mark.parametrize(
    ("path", "fields", "status", "description"),
    [
        ("/botnot-a-token/sendMessage", {"chat_id": CHAT, "text": "x"}, 404, "Not Found"),
        (f"/bot{BOT_TOKEN}/sendMessage", {"text": "x"}, 400, "Bad Request: chat not found"),
        (f"/bot{BOT_TOKEN}/sendMessage", {"chat_id": CHAT, "text": " "}, 400, "text is empty"),
        (
            f"/bot{BOT_TOKEN}/sendMessage",
            {"chat_id": CHAT, "text": "<b>Smith & Sons</b>", "parse_mode": "HTML"},
            400,
            "Bad Request: can't parse entities: an & that is not an entity",
        ),
    ],
)
def test_the_fake_telegram_refuses_what_telegram_would(
    telegram: str, path: str, fields: dict[str, str], status: int, description: str
) -> None:
    refused = httpx.post(f"{telegram}{path}", json=fields)

    assert refused.status_code == status
    assert refused.json()["ok"] is False
    assert description in refused.json()["description"]
    assert httpx.get(f"{telegram}/messages").json() == []


@pytest.mark.parametrize(
    "text",
    [
        "\N{WARNING SIGN}\N{VARIATION SELECTOR-16} <b>Smith &amp; Sons &lt;Shop&gt;</b>\n143.1 %",
        '<a href="https://example.com/?a=1&amp;b=2">link</a> &#8212; &quot;x&quot;',
    ],
)
def test_html_that_telegram_parses_passes(text: str) -> None:
    fake_telegram.check_html(text)


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("<b>Smith & Sons</b>", "an & that is not an entity"),
        ("<b>Kvitka", 'unclosed tag "b"'),
        ("Kvitka</b>", 'unexpected end tag "b"'),
        ("<div>Kvitka</div>", 'unsupported start tag "div"'),
        ("pacing < budget", "a < or > that is not part of a tag"),
        ("&nbsp;spend", "unsupported entity &nbsp;"),
    ],
)
def test_html_that_telegram_refuses_is_refused(text: str, problem: str) -> None:
    with pytest.raises(fake_telegram.HtmlProblem, match=problem):
        fake_telegram.check_html(text)


# The end-to-end check's own data


@pytest.mark.parametrize(
    ("day", "status", "spend", "pacing"),
    [(2, "over", "60000.00", "1.431"), (3, "on_track", "62000.00", "0.986")],
)
def test_the_checks_pacing_follows_the_apps_rules(
    day: int, status: str, spend: str, pacing: str
) -> None:
    (row,) = parse_pacing_document(
        {"rows": [check_alerts.pacing_row(day, status, spend, pacing)]},
        date(2026, 12, day),
        "the check's pacing",
    )

    assert (row.client_id, row.status) == ("kvitka", PacingStatus(status))


# Setting n8n up


def _stand_in_for_n8n(folder: Path) -> Path:
    """An `n8n` command that records each call, and what the files it was given held and how
    they could be read, then does as the STUB_ settings say. STUB_FAIL fails one command and
    STUB_LISTED is what list:workflow prints. With STUB_KEY, a file that stands for n8n's data
    key, the credentials' import fails as n8n 3's does until `start` has made that file;
    STUB_START says how `start` behaves: ready (on its second readiness check), crash,
    never-ready, stubborn (it ignores SIGTERM) or unclean (it exits with 1 on SIGTERM)."""
    command = folder / "n8n"
    command.write_text(
        f"#!{sys.executable}\n"
        + """import http.server, json, os, signal, stat, sys
from pathlib import Path

def record(entry):
    with open(os.environ["STUB_LOG"], "a") as log:
        log.write(json.dumps(entry) + "\\n")

args = sys.argv[1:]
call = {"args": args}
for arg in args:
    if arg.startswith("--input="):
        given = Path(arg.removeprefix("--input="))
        call["mode"] = stat.S_IMODE(given.stat().st_mode)
        call["folder_mode"] = stat.S_IMODE(given.parent.stat().st_mode)
        call["path"] = str(given)
        call["content"] = json.loads(given.read_text())
if args[0] == "start":
    call["pid"] = os.getpid()
    call["listen"] = [os.environ["N8N_LISTEN_ADDRESS"], os.environ["N8N_PORT"]]
record(call)
if os.environ.get("STUB_FAIL") == args[0]:
    print("Error: the database is locked", file=sys.stderr)
    sys.exit(1)
key = Path(os.environ["STUB_KEY"]) if os.environ.get("STUB_KEY") else None
if args[0] == "import:credentials" and key and not key.exists():
    print("An error occurred while importing credentials. See log messages for details.")
    print("No active encryption key found")
    sys.exit(1)
if args[0] == "list:workflow":
    print(os.environ.get("STUB_LISTED", "adspendAlerts001"))
if args[0] == "start":
    behaviour = os.environ.get("STUB_START", "ready")
    if behaviour == "crash":
        print("There was an error initializing DB", file=sys.stderr)
        sys.exit(1)

    def stop(*_):
        record({"args": ["stopped"]})
        os._exit(1 if behaviour == "unclean" else 0)

    signal.signal(signal.SIGTERM, signal.SIG_IGN if behaviour == "stubborn" else stop)
    checks = []

    class Health(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            checks.append(self.path)
            ready = behaviour != "never-ready" and len(checks) > 1
            self.send_response(200 if ready and self.path == "/healthz/readiness" else 503)
            self.end_headers()

        def log_message(self, *_):
            pass

    if key and behaviour != "never-ready":
        key.touch()
    print("n8n is starting", flush=True)
    address, port = call["listen"]
    http.server.HTTPServer((address, int(port)), Health).serve_forever()
"""
    )
    command.chmod(0o755)
    return command


def _is_gone(pid: int) -> bool:
    """Whether the process has ended; one that has not is ended here, so no test leaves it."""
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        return True
    return False


@pytest.fixture
def node() -> str:
    found = shutil.which("node")
    if found:
        return found
    if os.environ.get("CI"):
        pytest.fail("node is not on PATH; the n8n setup script's tests need it in CI")
    pytest.skip("install Node.js to test the n8n setup script")


def _setup(
    node: str, tmp_path: Path, **environment: str
) -> tuple[subprocess.CompletedProcess[str], list[dict[str, Any]]]:
    log = tmp_path / "calls.jsonl"
    values = {
        "TELEGRAM_BOT_TOKEN": BOT_TOKEN,
        "TELEGRAM_CHAT_ID": CHAT,
        "TELEGRAM_BASE_URL": "https://api.telegram.org",
        "ALERTS_SECRET": "alerts-signing-key-for-tests-only-0123456789",
        **environment,
    }
    run = subprocess.run(  # noqa: S603 - our own script, with node from PATH
        [node, str(SETUP)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        env={
            "PATH": os.environ["PATH"],
            "TMPDIR": str(tmp_path),
            "N8N_BIN": str(_stand_in_for_n8n(tmp_path)),
            "STUB_LOG": str(log),
            **{name: value for name, value in values.items() if value},
        },
    )
    calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    return run, calls


def test_n8n_gets_the_credentials_then_the_workflow_published(node: str, tmp_path: Path) -> None:
    run, calls = _setup(node, tmp_path)

    assert run.returncode == 0, run.stderr
    assert [call["args"] for call in calls] == [
        ["import:credentials", f"--input={calls[0]['path']}"],
        ["import:workflow", f"--input={calls[1]['path']}"],
        ["publish:workflow", "--id=adspendAlerts001"],
        ["list:workflow", "--active=true", "--onlyId"],
    ]
    assert run.stdout.splitlines() == [
        "n8n setup: the signing key and the Telegram bot are stored",
        f"n8n setup: the workflow is published; it posts to Telegram chat {CHAT}",
    ]
    credentials, workflow = calls[0]["content"], calls[1]["content"]
    assert credentials == [
        {
            "id": "adspendAlertsJwt",
            "name": "adspend: alert signing key",
            "type": "jwtAuth",
            "data": {
                "keyType": "passphrase",
                "secret": "alerts-signing-key-for-tests-only-0123456789",
                "algorithm": "HS256",
            },
        },
        {
            "id": "adspendTelegram1",
            "name": "adspend: Telegram bot",
            "type": "telegramApi",
            "data": {"accessToken": BOT_TOKEN, "baseUrl": "https://api.telegram.org"},
        },
    ]
    stored = {(c["type"], c["id"], c["name"]) for c in credentials}
    used = {
        (kind, ref["id"], ref["name"])
        for node_ in workflow["nodes"]
        for kind, ref in node_.get("credentials", {}).items()
    }
    assert used == stored
    (telegram,) = [n for n in workflow["nodes"] if n["type"] == "n8n-nodes-base.telegram"]
    assert telegram["parameters"]["chatId"] == CHAT
    assert workflow["id"] == "adspendAlerts001"
    # The secrets were in files only their owner could read, and nothing is left behind.
    assert {(call["mode"], call["folder_mode"]) for call in calls[:2]} == {(0o600, 0o700)}
    assert not any(tmp_path.glob("adspend-n8n-*"))


@pytest.mark.parametrize(
    ("environment", "message"),
    [
        (
            {"TELEGRAM_BOT_TOKEN": ""},
            "TELEGRAM_BOT_TOKEN is not set; it is the token BotFather gave the bot",
        ),
        ({"TELEGRAM_CHAT_ID": "my chat"}, "TELEGRAM_CHAT_ID is not the chat's number"),
        ({"ALERTS_SECRET": "short"}, "ALERTS_SECRET is not the alerts' signing key"),
        (
            {"TELEGRAM_BASE_URL": "ftp://telegram"},
            "TELEGRAM_BASE_URL is not Telegram's address",
        ),
        ({"N8N_SETUP_WAIT_S": "soon"}, "N8N_SETUP_WAIT_S is not a number of seconds"),
        ({"N8N_SETUP_WAIT_S": "0"}, "N8N_SETUP_WAIT_S is not a number of seconds"),
    ],
)
def test_a_missing_or_wrong_setting_is_named_before_n8n_is_touched(
    node: str, tmp_path: Path, environment: dict[str, str], message: str
) -> None:
    run, calls = _setup(node, tmp_path, **environment)

    assert run.returncode == 1
    assert run.stderr.startswith(f"n8n setup: {message}")
    assert calls == []


def test_a_failing_n8n_command_stops_the_setup_and_says_why(node: str, tmp_path: Path) -> None:
    run, calls = _setup(node, tmp_path, STUB_FAIL="import:workflow")

    assert run.returncode == 1
    assert "n8n setup: n8n import:workflow failed: it exited with 1" in run.stderr
    assert "Error: the database is locked" in run.stderr
    assert [call["args"][0] for call in calls] == ["import:credentials", "import:workflow"]
    assert not any(tmp_path.glob("adspend-n8n-*"))


def test_a_credentials_import_that_fails_for_another_reason_starts_nothing(
    node: str, tmp_path: Path
) -> None:
    # The data key is missing too, but only an import that says so starts n8n.
    run, calls = _setup(
        node, tmp_path, STUB_FAIL="import:credentials", STUB_KEY=str(tmp_path / "key")
    )

    assert run.returncode == 1
    assert "n8n setup: n8n import:credentials failed: it exited with 1" in run.stderr
    assert "Error: the database is locked" in run.stderr
    assert [call["args"][0] for call in calls] == ["import:credentials"]


def test_a_workflow_that_is_not_published_fails_the_setup(node: str, tmp_path: Path) -> None:
    run, _ = _setup(node, tmp_path, STUB_LISTED="someOtherFlow123")

    assert run.returncode == 1
    assert "the workflow was imported but is not published" in run.stderr


def test_on_a_new_volume_n8n_starts_once_to_make_its_key_before_the_credentials(
    node: str, tmp_path: Path
) -> None:
    run, calls = _setup(node, tmp_path, STUB_KEY=str(tmp_path / "key"))

    assert run.returncode == 0, run.stderr
    assert [call["args"][0] for call in calls] == [
        "import:credentials",
        "start",
        "stopped",
        "import:credentials",
        "import:workflow",
        "publish:workflow",
        "list:workflow",
    ]
    assert run.stdout.splitlines() == [
        "n8n setup: n8n has not run on this volume yet, so it starts once to make its key",
        "n8n setup: n8n made its key and stopped",
        "n8n setup: the signing key and the Telegram bot are stored",
        f"n8n setup: the workflow is published; it posts to Telegram chat {CHAT}",
    ]
    start = calls[1]
    # Only this container could reach it, and it stopped when asked.
    assert start["listen"][0] == "127.0.0.1"
    assert _is_gone(start["pid"])
    assert calls[3]["content"] == calls[0]["content"]
    assert not any(tmp_path.glob("adspend-n8n-*"))


@pytest.mark.parametrize(
    ("behaviour", "message", "said"),
    [
        (
            "crash",
            "n8n start ended before it was ready: it exited with 1",
            "There was an error initializing DB",
        ),
        ("never-ready", "n8n start was not ready at http://127.0.0.1:", "n8n is starting"),
        ("stubborn", "n8n start did not stop within 2 s of being asked to", "n8n is starting"),
        ("unclean", "n8n start did not stop cleanly: it exited with 1", "n8n is starting"),
    ],
)
def test_an_n8n_that_does_not_start_and_stop_as_it_should_fails_the_setup(
    node: str, tmp_path: Path, behaviour: str, message: str, said: str
) -> None:
    run, calls = _setup(
        node, tmp_path, STUB_KEY=str(tmp_path / "key"), STUB_START=behaviour, N8N_SETUP_WAIT_S="2"
    )

    assert run.returncode == 1
    assert f"n8n setup: {message}" in run.stderr
    assert said in run.stderr  # what n8n itself said comes with it
    # Nothing is imported after it, and it is not left running.
    assert [call["args"][0] for call in calls if call["args"][0] != "stopped"] == [
        "import:credentials",
        "start",
    ]
    assert _is_gone(calls[1]["pid"])
    assert not any(tmp_path.glob("adspend-n8n-*"))


def test_the_workflow_waits_for_its_chat_and_reads_only_the_signed_notice() -> None:
    workflow = json.loads(WORKFLOW.read_text())
    webhook, telegram = workflow["nodes"]

    assert (webhook["type"], webhook["typeVersion"]) == ("n8n-nodes-base.webhook", 2.2)
    assert webhook["parameters"] == {
        "httpMethod": "POST",
        "path": "adspend-alerts",
        "authentication": "jwtAuth",
        "responseMode": "lastNode",
        "responseData": "firstEntryJson",
        "options": {},
    }
    assert (telegram["type"], telegram["typeVersion"]) == ("n8n-nodes-base.telegram", 1.2)
    assert telegram["parameters"]["chatId"] == "__TELEGRAM_CHAT_ID__"
    assert telegram["parameters"]["text"] == "={{ $json.jwtPayload.text }}"
    assert telegram["parameters"]["additionalFields"] == {
        "appendAttribution": False,
        "parse_mode": "HTML",
    }
    assert workflow["connections"] == {
        webhook["name"]: {"main": [[{"node": telegram["name"], "type": "main", "index": 0}]]}
    }
