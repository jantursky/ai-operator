"""One-off move of approvals from the old `countersign_proposals` table to langgraph-countersign.

The old table is only read, so going back to the previous version stays possible.
Where there is a `tickets` table, approvals that belong to no ticket are left behind:
nothing could ever show or resume them.
"""

from datetime import UTC, datetime
from typing import Any

import langgraph_countersign as cs
import psycopg

OLD_TABLE = "countersign_proposals"


class MigrationError(Exception):
    pass


def convert(data: dict[str, Any], created_at: datetime) -> cs.Approval:
    actions = tuple(
        cs.Action(
            a["kind"],
            a["payload"],
            original_args=a["payload"],
            editable=("body",) if a["kind"] == "send_email" else (),
        )
        for a in data["actions"]
    )
    return cs.Approval(
        id=data["id"],
        status=cs.Status(data["status"]),
        version=data["version"],
        title=" + ".join(a.kind for a in actions),
        actions=actions,
        context=data.get("context") or {},
        created_at=created_at,
        decided_by=data.get("approved_by"),
        reason=data.get("reason"),
        error=data.get("error"),
        results=tuple(data.get("results") or ()),
    )


def _old_rows(conn: psycopg.Connection) -> list[tuple[dict[str, Any], datetime]]:
    if conn.execute("SELECT to_regclass(%s)", (OLD_TABLE,)).fetchone()[0] is None:
        return []
    has_tickets = conn.execute("SELECT to_regclass('tickets')").fetchone()[0] is not None
    if has_tickets:
        query = (
            f"SELECT p.data, t.created_at FROM {OLD_TABLE} p "
            "JOIN tickets t ON t.id::text = p.id"
        )
    else:
        query = f"SELECT data, NULL FROM {OLD_TABLE}"
    now = datetime.now(UTC)
    return [(data, created or now) for data, created in conn.execute(query).fetchall()]


def unmigrated(url: str) -> int:
    """How many approvals exist only in the old table."""
    with psycopg.connect(url, connect_timeout=5) as conn:
        ids = {data["id"] for data, _ in _old_rows(conn)}
        if ids and conn.execute("SELECT to_regclass('countersign_approvals')").fetchone()[0]:
            known = conn.execute("SELECT id FROM countersign_approvals").fetchall()
            ids -= {id for (id,) in known}
    return len(ids)


def migrate(url: str) -> int:
    """Copy every old approval that is not in the new table yet. Returns how many."""
    with psycopg.connect(url, connect_timeout=5) as conn:
        rows = _old_rows(conn)
    store = cs.PostgresStore(url)
    try:
        missing = [(d, at) for d, at in rows if store.get(d["id"]) is None]
        running = sorted(d["id"] for d, _ in missing if d["status"] in ("approved", "executing"))
        if running:
            raise MigrationError(
                "these approvals are approved but not finished: " + ", ".join(running) + ". "
                "Let them finish on the previous version, then run the migration again."
            )
        for data, created_at in missing:
            store.insert(convert(data, created_at))
    finally:
        store.close()
    return len(missing)
