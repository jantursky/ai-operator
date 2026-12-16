import asyncio
from datetime import UTC, datetime

import pytest
from psycopg_pool import AsyncConnectionPool

import langgraph_countersign as cs
from aiop.rules import PostgresRulesStore, Rules
from aiop.tickets import TicketStatus
from test_api import client, db  # noqa: F401  (fixtures)
from postgres import DSN
from test_graph import FakeModel, NoCitation, emails, new_refunds, scenario


def proposal(*actions, **context):
    return cs.Approval(
        id="p", title="p", actions=actions, context=context, created_at=datetime.now(UTC)
    )


def email(body="Hello"):
    return cs.Action("send_email", {"to": "a@example.com", "body": body})


def refund(cents):
    return cs.Action("refund", {"expected_amount_cents": cents})


COMPLAINT = cs.Action("open_complaint", {})
ALL = Rules(
    refund=True, complaint=True, shipment=True, clarify=True, reject=True, escalate=True
)


@pytest.mark.parametrize(
    "outcome,actions",
    [
        ("refund", (refund(100), email())),
        ("complaint", (COMPLAINT, email())),
        ("shipment", (email(),)),
        ("clarify", (email(),)),
        ("reject", (email(),)),
        ("escalate", (email(),)),
    ],
)
def test_everything_waits_by_default(outcome, actions):
    assert not Rules().allows(outcome, proposal(*actions))
    assert ALL.allows(outcome, proposal(*actions))


@pytest.mark.parametrize("cents,allowed", [(4999, True), (5000, True), (5001, False)])
def test_refund_ceiling(cents, allowed):
    assert ALL.allows("refund", proposal(refund(cents), email())) is allowed


@pytest.mark.parametrize(
    "outcome,p",
    [
        ("shipment", proposal(refund(100), email())),
        ("reject", proposal(COMPLAINT, email())),
        ("shipment", proposal(cs.Action("something_new", {}), email())),
        ("shipment", proposal(email("  "))),
        ("reject", proposal(email(), missing_source=True)),
        (None, proposal(email())),
    ],
)
def test_never_automatic(outcome, p):
    assert not ALL.allows(outcome, p)


def test_ceiling_cannot_exceed_the_shop_limit():
    with pytest.raises(ValueError):
        Rules(refund_max_cents=20_001)


def run(db, rules, body, model=None):  # noqa: F811
    from aiop import runner

    class Preset(runner.MemoryRulesStore):
        def __init__(self):
            super().__init__()
            self._rules = rules

    original, runner.MemoryRulesStore = runner.MemoryRulesStore, Preset
    try:
        scenario(db, model or FakeModel(), "01-small-shoes", body)
    finally:
        runner.MemoryRulesStore = original


def test_allowed_refund_runs_without_a_human(db):  # noqa: F811
    async def body(op, id, _):
        d = await op.details(id)
        assert (d.ticket.status, d.proposal.decided_by) == (TicketStatus.DONE, "rule")
        assert new_refunds(db) == [(1042, 8900)] and len(emails(db)) == 1

    run(db, Rules(refund=True, refund_max_cents=10_000), body)


def test_refund_over_the_ceiling_waits(db):  # noqa: F811
    async def body(op, id, _):
        assert (await op.details(id)).ticket.status is TicketStatus.WAITING
        assert new_refunds(db) == [] and emails(db) == []

    run(db, Rules(refund=True, refund_max_cents=5_000), body)


def test_no_verified_source_waits_even_if_refunds_are_automatic(db):  # noqa: F811
    async def body(op, id, _):
        assert (await op.details(id)).ticket.status is TicketStatus.WAITING
        assert new_refunds(db) == [] and emails(db) == []

    run(db, Rules(refund=True, refund_max_cents=10_000), body, NoCitation())


def test_changing_rules_does_not_release_waiting_tickets(db):  # noqa: F811
    async def body(op, id, _):
        await op.rules.set(Rules(refund=True, refund_max_cents=10_000))
        await op.advance(id)
        await op.recover()
        assert (await op.details(id)).ticket.status is TicketStatus.WAITING
        assert new_refunds(db) == []

    run(db, Rules(), body)


def test_human_approval_is_recorded_as_human(db):  # noqa: F811
    async def body(op, id, _):
        await op.approve(id, 1, "ok")
        assert (await op.details(id)).proposal.decided_by == "human"

    run(db, Rules(), body)


def test_rules_api(client):  # noqa: F811
    assert client.get("/api/rules").json() == Rules().model_dump()
    changed = Rules(shipment=True).model_dump()
    assert client.put("/api/rules", json=changed).status_code == 200
    assert client.get("/api/rules").json() == changed
    assert client.put("/api/rules", json={"refund_max_cents": 999_999}).status_code == 422
    refused = client.put("/api/rules", json=changed, headers={"origin": "https://evil.example"})
    assert refused.status_code == 403


def test_postgres_store():
    async def go():
        pool = AsyncConnectionPool(DSN, open=False, kwargs={"autocommit": False})
        try:
            await pool.open(wait=True, timeout=2)
        except Exception:
            await pool.close()
            pytest.skip("Postgres is not running")
        schema = "rules_test"
        try:
            async with pool.connection() as conn:
                await conn.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")
            scoped = AsyncConnectionPool(
                DSN, open=False, kwargs={"options": f"-c search_path={schema}"}
            )
            await scoped.open(wait=True)
            try:
                store = PostgresRulesStore(scoped)
                await store.setup()
                assert await store.get() == Rules()
                await store.set(Rules(reject=True))
                await store.set(Rules(shipment=True))
                assert await store.get() == Rules(shipment=True)
            finally:
                await scoped.close()
        finally:
            async with pool.connection() as conn:
                await conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
            await pool.close()

    asyncio.run(go())
