"""The restore drill: Neon's API as the drill uses it, what it compares, and the whole drill run
against a stand-in for Neon whose branches are two databases of the test Postgres."""

import json
import os
import re
import secrets
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

import httpx
import psycopg
import pytest
from psycopg import sql

from tests.support import load_script

drill = load_script("restore_drill")

KEY = "napi_tests-only-key"
PROJECT = "cool-forest-12345"
PRODUCTION = "br-production-1"
PREFIX = f"/api/v2/projects/{PROJECT}"
NOWHERE = "postgresql://neondb_owner:tests-only@127.0.0.1:1/neondb"
# Read before the tests run: each test's environment loses its ADSPEND_ variables.
TEST_DATABASE_URL = os.environ.get("ADSPEND_TEST_DATABASE_URL", "")


class FakeTimer:
    """A clock that moves only when the drill waits, by as long as it waits."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.waits: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.waits.append(seconds)
        self.now += seconds


class FakeNeon:
    """Neon's API for one project, as far as the drill uses it. Each operation is running at
    its first poll and finished at the next; a new branch's URI is `copy_uri`."""

    def __init__(self, production_uri: str = NOWHERE, copy_uri: str = NOWHERE) -> None:
        self.uris = {PRODUCTION: production_uri}
        self.copy_uri = copy_uri
        self.branches = {PRODUCTION: "production"}
        self.databases = [{"name": "neondb", "owner_name": "neondb_owner"}]
        self.requests: list[tuple[str, str, Any]] = []
        # Answers given instead of the usual ones, by "METHOD /path", and 423s before any answer.
        self.refuse: dict[str, httpx.Response] = {}
        self.locked = 0
        # The action of the new branch's operations that ends failed, if any.
        self.failing_action = ""
        self._operations: dict[str, dict[str, Any]] = {}
        self._polled: set[str] = set()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == f"Bearer {KEY}"
        assert request.url.path.startswith(PREFIX)
        path = request.url.path.removeprefix(PREFIX)
        body = json.loads(request.content) if request.content else None
        self.requests.append((request.method, path, body))
        if self.locked:
            self.locked -= 1
            return httpx.Response(423, json={"message": "project is locked"})
        refused = self.refuse.get(f"{request.method} {path}")
        if refused is not None:
            return refused
        return self._answer(request, path, body)

    def _answer(self, request: httpx.Request, path: str, body: Any) -> httpx.Response:
        if request.method == "POST" and path == "/branches":
            return self._create(body["branch"]["name"])
        if request.method == "DELETE" and path.startswith("/branches/"):
            del self.branches[path.rsplit("/", maxsplit=1)[-1]]
            return httpx.Response(200, json={"operations": [self._operation("delete_timeline")]})
        if request.method == "GET":
            return self._get(request, path)
        return httpx.Response(405, json={"message": "method not allowed"})

    def _get(self, request: httpx.Request, path: str) -> httpx.Response:
        if path == "/branches":
            listed = [
                {"id": branch, "name": name, "default": branch == PRODUCTION}
                for branch, name in self.branches.items()
            ]
            return httpx.Response(200, json={"branches": listed})
        if path.endswith("/databases"):
            return httpx.Response(200, json={"databases": self.databases})
        if path.startswith("/operations/"):
            operation = self._poll(path.rsplit("/", maxsplit=1)[-1])
            return httpx.Response(200, json={"operation": operation})
        if path == "/connection_uri":
            query = parse_qs(request.url.query.decode())
            return httpx.Response(200, json={"uri": self.uris[query["branch_id"][0]]})
        return httpx.Response(404, json={"message": "not found"})

    def _create(self, name: str) -> httpx.Response:
        branch = f"br-copy-{len(self.branches)}"
        self.branches[branch] = name
        self.uris[branch] = self.copy_uri
        operations = [self._operation("create_branch"), self._operation("start_compute")]
        return httpx.Response(
            201, json={"branch": {"id": branch, "name": name}, "operations": operations}
        )

    def _operation(self, action: str) -> dict[str, Any]:
        operation = {"id": f"op-{len(self._operations) + 1}", "action": action, "status": "running"}
        self._operations[operation["id"]] = operation
        return operation

    def _poll(self, operation_id: str) -> dict[str, Any]:
        operation = self._operations[operation_id]
        if operation_id in self._polled:
            failed = operation["action"] == self.failing_action
            operation["status"] = "failed" if failed else "finished"
        self._polled.add(operation_id)
        return operation


def _run(neon: FakeNeon, timer: FakeTimer, *args: str, key: str = KEY) -> int:
    code: int = drill.main(
        ["--project-id", PROJECT, *args],
        environ={"NEON_API_KEY": key} if key else {},
        transport=httpx.MockTransport(neon),
        timer=drill.Timer(clock=timer.clock, sleep=timer.sleep),
    )
    return code


def _client(neon: FakeNeon) -> httpx.Client:
    return httpx.Client(
        base_url=drill.API,
        transport=httpx.MockTransport(neon),
        headers={"Authorization": f"Bearer {KEY}"},
    )


# Comparing a copy with production


def _snapshot(**tables: tuple[int, str]) -> Any:
    return drill.Snapshot(
        datetime(2026, 12, 16, 10, 41, 7, tzinfo=UTC),
        {name: drill.Table(rows, digest) for name, (rows, digest) in tables.items()},
    )


PRODUCTION_TABLES = _snapshot(clients_client=(2, "a1"), django_migrations=(57, "b2"))


@pytest.mark.parametrize(
    ("copy", "found"),
    [
        (_snapshot(clients_client=(2, "a1"), django_migrations=(57, "b2")), []),
        (
            _snapshot(clients_client=(2, "a1")),
            ["django_migrations: missing from the copy"],
        ),
        (
            _snapshot(clients_client=(2, "a1"), django_migrations=(57, "b2"), extra=(0, "")),
            ["extra: only in the copy"],
        ),
        (
            _snapshot(clients_client=(1, "a1"), django_migrations=(57, "b2")),
            ["clients_client: the copy has 1 row, production 2 rows"],
        ),
        (
            _snapshot(clients_client=(2, "ff"), django_migrations=(57, "b2")),
            ["clients_client: as many rows as production, but not the same ones"],
        ),
    ],
)
def test_every_table_must_hold_the_same_rows(copy: Any, found: list[str]) -> None:
    assert drill.differences(PRODUCTION_TABLES, copy) == found


def test_the_restore_point_is_sent_in_utc() -> None:
    moment = datetime(2026, 12, 16, 12, 41, 7, 123456, tzinfo=ZoneInfo("Europe/Kyiv"))

    assert drill.rfc3339(moment) == "2026-12-16T10:41:07.123456Z"


# Neon's API


def test_without_a_key_nothing_is_asked_of_neon(capsys: pytest.CaptureFixture[str]) -> None:
    neon = FakeNeon()

    assert _run(neon, FakeTimer(), key="") == 2
    assert "NEON_API_KEY is not set" in capsys.readouterr().err
    assert neon.requests == []


@pytest.mark.parametrize("project", ["", "My Project", "cool_forest_123", "-cool-forest"])
def test_a_project_id_that_is_not_one_is_refused(
    project: str, capsys: pytest.CaptureFixture[str]
) -> None:
    neon = FakeNeon()

    code = drill.main(
        [f"--project-id={project}"],
        environ={"NEON_API_KEY": KEY},
        transport=httpx.MockTransport(neon),
    )

    assert code == 2
    assert "is not a Neon project ID" in capsys.readouterr().err
    assert neon.requests == []


@pytest.mark.parametrize(
    ("status", "message"),
    [
        (401, "Neon refused the API key in NEON_API_KEY"),
        (404, f"Neon has no project {PROJECT} that this key can see"),
        (500, "Neon answered 500 to GET /branches: it broke"),
    ],
)
def test_a_refusal_from_neon_says_what_it_means(
    status: int, message: str, capsys: pytest.CaptureFixture[str]
) -> None:
    neon = FakeNeon()
    neon.refuse["GET /branches"] = httpx.Response(status, json={"message": "it broke"})

    assert _run(neon, FakeTimer()) == 2
    assert capsys.readouterr().err == f"restore drill: {message}\n"


def test_a_locked_project_is_asked_again_after_longer_and_longer_waits() -> None:
    neon, timer = FakeNeon(), FakeTimer()
    neon.locked = 3

    branch = drill.Neon(
        _client(neon), PROJECT, drill.Timer(timer.clock, timer.sleep)
    ).default_branch()

    assert branch == drill.Branch(PRODUCTION, "production")
    assert timer.waits == [1.0, 2.0, 4.0]


def test_a_project_that_stays_locked_is_given_up_after_five_tries() -> None:
    neon, timer = FakeNeon(), FakeTimer()
    neon.locked = 5

    api = drill.Neon(_client(neon), PROJECT, drill.Timer(timer.clock, timer.sleep))
    with pytest.raises(drill.DrillError, match="Neon answered 423 to GET /branches: project is lo"):
        api.default_branch()
    assert len(neon.requests) == 5


@pytest.mark.parametrize(
    ("branches", "message"),
    [
        ("all", "Neon's answer has no list of branches"),
        ([], "Neon names 0 default branches for the project, not 1"),
        ([{"name": "production", "default": True}], "Neon's answer has no id"),
        (
            [{"id": "a", "name": "a", "default": True}, {"id": "b", "name": "b", "default": True}],
            "Neon names 2 default branches for the project, not 1",
        ),
    ],
)
def test_answers_of_another_shape_are_refused(branches: object, message: str) -> None:
    neon = FakeNeon()
    neon.refuse["GET /branches"] = httpx.Response(200, json={"branches": branches})

    with pytest.raises(drill.DrillError, match=re.escape(message)):
        drill.Neon(_client(neon), PROJECT).default_branch()


def test_the_database_is_the_branchs_only_one_or_the_one_named() -> None:
    neon = FakeNeon()
    neon.databases = [
        {"name": "neondb", "owner_name": "neondb_owner"},
        {"name": "adspend", "owner_name": "adspend_owner"},
    ]
    api = drill.Neon(_client(neon), PROJECT)
    production = drill.Branch(PRODUCTION, "production")

    assert api.database(production, "adspend") == ("adspend", "adspend_owner")
    with pytest.raises(drill.DrillError, match="the branch has: adspend, neondb"):
        api.database(production, None)


# The drill against Postgres


@pytest.fixture
def server() -> str:
    if TEST_DATABASE_URL:
        return TEST_DATABASE_URL
    if os.environ.get("CI"):
        pytest.fail("ADSPEND_TEST_DATABASE_URL is not set; the restore drill's tests need it")
    pytest.skip("set ADSPEND_TEST_DATABASE_URL to run the restore drill against Postgres")


def _database(server: str, name: str) -> str:
    return urlunsplit(urlsplit(server)._replace(path=f"/{name}"))


def _fill(uri: str) -> None:
    with psycopg.connect(uri, autocommit=True) as connection:
        connection.execute(
            "CREATE TABLE clients_client (id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,"
            " name text NOT NULL, budget numeric(19, 2))"
        )
        connection.execute(
            "INSERT INTO clients_client (name, budget)"
            " VALUES ('Kvitka Flowers', 650000), ('Lisova Kava', 120000.50)"
        )
        connection.execute(
            "CREATE TABLE django_migrations (id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,"
            " app text NOT NULL, name text NOT NULL, applied timestamptz NOT NULL)"
        )
        connection.execute(
            "INSERT INTO django_migrations (app, name, applied) VALUES"
            " ('clients', '0001_initial', '2026-12-01T09:00:00Z'),"
            " ('pacing', '0001_initial', '2026-12-01T09:00:01Z')"
        )
        connection.execute("CREATE TABLE pacing_empty (id integer)")
        # Only the app's schema is compared.
        connection.execute("CREATE SCHEMA elsewhere")
        connection.execute("CREATE TABLE elsewhere.ignored (id integer)")


@pytest.fixture
def databases(server: str) -> Iterator[tuple[str, str]]:
    """Two databases of the test Postgres with the same tables and rows: production, its copy."""
    suffix = secrets.token_hex(4)
    names = [f"drill_production_{suffix}", f"drill_copy_{suffix}"]
    uris = [_database(server, name) for name in names]
    with psycopg.connect(server, autocommit=True) as admin:
        for name in names:
            admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    try:
        for uri in uris:
            _fill(uri)
        yield uris[0], uris[1]
    finally:
        with psycopg.connect(server, autocommit=True) as admin:
            for name in names:
                admin.execute(
                    sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name))
                )


def _change(uri: str, *statements: str) -> None:
    with psycopg.connect(uri, autocommit=True) as connection:
        for statement in statements:
            connection.execute(statement.encode())


def _created(neon: FakeNeon) -> dict[str, Any]:
    (body,) = [
        body for method, path, body in neon.requests if (method, path) == ("POST", "/branches")
    ]
    created: dict[str, Any] = body
    return created


def test_a_copy_like_production_passes_and_its_branch_is_deleted(
    databases: tuple[str, str], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    production, copy = databases
    neon, timer = FakeNeon(production, copy), FakeTimer()
    snapshots: list[Any] = []
    read = drill.read_snapshot

    def recorded(connection: Any) -> Any:
        snapshots.append(read(connection))
        return snapshots[-1]

    monkeypatch.setattr(drill, "read_snapshot", recorded)

    assert _run(neon, timer) == 0

    out, err = capsys.readouterr()
    lines = out.splitlines()
    assert err == ""
    assert re.fullmatch(
        r"restore drill: production has 3 tables and 4 rows at \d{4}-\d\d-\d\d \d\d:\d\d:\d\d UTC",
        lines[0],
    )
    name = _created(neon)["branch"]["name"]
    assert lines[1:] == [
        f"restore drill: the branch {name} was ready after 2.0 s",
        "restore drill: its data was read 0.0 s later, 2.0 s after the restore began",
        "restore drill: the copy matches production: 3 tables, every row the same",
        f"restore drill: the branch {name} is deleted",
    ]
    # A branch of production as it was at the moment of production's snapshot, with a compute.
    created = _created(neon)
    moment = snapshots[0].taken_at.astimezone(UTC)
    assert created["branch"]["parent_id"] == PRODUCTION
    assert created["branch"]["parent_timestamp"] == drill.rfc3339(moment)
    assert created["endpoints"] == [{"type": "read_write"}]
    assert timedelta(0) <= datetime.now(UTC) - moment < timedelta(minutes=1)
    assert name == f"restore-drill-{moment:%Y%m%d-%H%M%S}"
    assert neon.branches == {PRODUCTION: "production"}
    # The URIs carry the role's password; nothing the drill prints does.
    password = urlsplit(production).password
    assert password
    assert password not in out


def test_a_copy_that_differs_is_named_table_by_table_and_its_branch_is_deleted(
    databases: tuple[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    production, copy = databases
    _change(
        copy,
        "UPDATE clients_client SET budget = 1 WHERE name = 'Lisova Kava'",
        "DELETE FROM django_migrations WHERE app = 'pacing'",
        "DROP TABLE pacing_empty",
        "CREATE TABLE stray (id integer)",
    )
    neon = FakeNeon(production, copy)

    assert _run(neon, FakeTimer()) == 1

    out, err = capsys.readouterr()
    assert err.splitlines() == [
        "restore drill: the copy differs from production:",
        "  pacing_empty: missing from the copy",
        "  stray: only in the copy",
        "  clients_client: as many rows as production, but not the same ones",
        "  django_migrations: the copy has 1 row, production 2 rows",
    ]
    assert out.splitlines()[-1].endswith(" is deleted")
    assert neon.branches == {PRODUCTION: "production"}


Arrange = Callable[[FakeNeon], None]


def _failing_compute(neon: FakeNeon) -> None:
    neon.failing_action = "start_compute"


def _unreachable_copy(neon: FakeNeon) -> None:
    neon.copy_uri = NOWHERE


@pytest.mark.parametrize(
    ("arrange", "message"),
    [
        (_failing_compute, "restore drill: Neon's start_compute ended failed"),
        (_unreachable_copy, "restore drill: the database took no connection within 300 s: "),
    ],
)
def test_a_branch_that_does_not_come_up_fails_the_drill_and_is_deleted(
    databases: tuple[str, str],
    arrange: Arrange,
    message: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    neon = FakeNeon(*databases)
    arrange(neon)

    assert _run(neon, FakeTimer()) == 2

    assert capsys.readouterr().err.startswith(message)
    assert neon.branches == {PRODUCTION: "production"}


def test_a_branch_neon_will_not_create_is_named_in_case_it_exists(
    databases: tuple[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    neon = FakeNeon(*databases)
    neon.refuse["POST /branches"] = httpx.Response(422, json={"message": "branches limit exceeded"})

    assert _run(neon, FakeTimer()) == 2

    err = capsys.readouterr().err
    assert re.fullmatch(
        r"restore drill: Neon answered 422 to POST /branches: branches limit exceeded;"
        r" if Neon's console shows a branch restore-drill-\d{8}-\d{6}, delete it there\n",
        err,
    )
    assert [method for method, _, _ in neon.requests].count("DELETE") == 0


def test_a_branch_that_cannot_be_deleted_is_named_for_deleting_by_hand(
    databases: tuple[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    neon = FakeNeon(*databases)
    neon.refuse["DELETE /branches/br-copy-1"] = httpx.Response(500, json={"message": "busy"})

    assert _run(neon, FakeTimer()) == 2

    out, err = capsys.readouterr()
    name = _created(neon)["branch"]["name"]
    assert "the copy matches production" in out
    assert err == (
        f"restore drill: the branch {name} could not be deleted (Neon answered 500 to DELETE"
        " /branches/br-copy-1: busy); delete it on the Branches page of Neon's console\n"
    )
