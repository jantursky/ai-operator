"""Against Postgres when it is reachable, in a schema of its own."""

import uuid

import psycopg
import pytest
from psycopg.conninfo import make_conninfo
from psycopg.types.json import Jsonb

import langgraph_countersign as cs
from aiop.migrate import MigrationError, migrate, unmigrated
from postgres import DSN


@pytest.fixture
def url():
    schema = f"migrate_test_{uuid.uuid4().hex}"
    try:
        admin = psycopg.connect(DSN, autocommit=True, connect_timeout=2)
    except psycopg.OperationalError:
        pytest.skip("Postgres is not running")
    with admin:
        admin.execute(f"CREATE SCHEMA {schema}")
        try:
            url = make_conninfo(DSN, options=f"-c search_path={schema}")
            yield url
        finally:
            admin.execute(f"DROP SCHEMA {schema} CASCADE")


def old(url, *rows):
    with psycopg.connect(url) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS countersign_proposals (id text PRIMARY KEY, data jsonb)"
        )
        for id, status, extra in rows:
            data = {
                "id": id, "status": status, "version": 3, "results": [], "context": {"k": 1},
                "actions": [{"kind": "send_email", "payload": {"to": "a@example.com", "body": "hi"}}],
                **extra,
            }
            conn.execute("INSERT INTO countersign_proposals VALUES (%s, %s)", (id, Jsonb(data)))


def get(url, id):
    store = cs.PostgresStore(url)
    try:
        return store.get(id)
    finally:
        store.close()


def test_nothing_to_do_on_a_fresh_database(url):
    assert unmigrated(url) == 0
    assert migrate(url) == 0


def test_copies_decided_and_pending_approvals_once(url):
    old(
        url,
        ("a", "pending", {}),
        ("b", "done", {"approved_by": "rule", "results": [{"ok": True}]}),
        ("c", "rejected", {"reason": "fraud"}),
        ("d", "failed", {"error": "refund: amount_changed"}),
    )
    assert unmigrated(url) == 4
    assert migrate(url) == 4
    assert (unmigrated(url), migrate(url)) == (0, 0)

    pending = get(url, "a")
    assert (pending.status, pending.version, pending.context) == (cs.Status.PENDING, 3, {"k": 1})
    assert pending.actions[0].editable == ("body",)
    assert (get(url, "b").decided_by, get(url, "b").results) == ("rule", ({"ok": True},))
    assert get(url, "c").reason == "fraud"
    assert get(url, "d").error == "refund: amount_changed"


@pytest.mark.parametrize("status", ["approved", "executing"])
def test_refuses_while_an_approval_is_unfinished(url, status):
    old(url, ("a", "pending", {}), ("b", status, {}))
    with pytest.raises(MigrationError, match="b"):
        migrate(url)
    assert get(url, "a") is None


def test_approvals_without_a_ticket_are_left_behind(url):
    old(url, ("a", "pending", {}), ("orphan", "executing", {}))
    with psycopg.connect(url) as conn:
        conn.execute("CREATE TABLE tickets (id text PRIMARY KEY, created_at timestamptz)")
        conn.execute("INSERT INTO tickets VALUES ('a', now())")
    assert unmigrated(url) == 1
    assert migrate(url) == 1
    assert get(url, "a") is not None and get(url, "orphan") is None
