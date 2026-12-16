"""The whole flow against the real MCP server, with a scripted model."""

import asyncio
from pathlib import Path

import pytest

import countersign as cs
from aiop.agent.model import Extraction, ItemSelection
from aiop.cli import read_ticket
from aiop.runner import Invalid, memory_operator
from aiop.shop import seed
from aiop.shop.db import connect
from aiop.tickets import TicketStatus

TICKETS = Path(__file__).parent.parent / "tickets"


class FakeModel:
    def __init__(self, intent="return", order_id=1042, item_ids=(1,)):
        self.intent, self.order_id, self.item_ids = intent, order_id, list(item_ids)
        self.facts = None

    async def extract(self, message):
        return Extraction(intent=self.intent, order_id=self.order_id)

    async def select_items(self, message, items):
        return ItemSelection(item_ids=self.item_ids)

    async def write_reply(self, facts):
        self.facts = facts
        return f"draft {facts.get('amount', '')}".strip()


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "shop.db"
    seed.reset(path)
    return path


def rows(db, query):
    with connect(db) as conn:
        return [tuple(r) for r in conn.execute(query)]


def new_refunds(db):
    return rows(db, "SELECT order_id, amount_cents FROM refunds WHERE idempotency_key != 'seed-1046'")


def emails(db):
    return rows(db, "SELECT recipient, body FROM emails")


def scenario(db, model, name, body):
    """Run a sample ticket up to the approval pause, then hand over to `body`."""
    sample = read_ticket(TICKETS / f"{name}.txt")

    async def go():
        async with memory_operator(model, db) as op:
            id = await op.create(sample.sender, sample.message)
            await op.advance(id)
            await body(op, id, sample)

    asyncio.run(go())


CASES = [
    ("01-small-shoes", "return", 1042, [1], [(1042, 8900)]),
    ("02-partial", "return", 1043, [3], [(1043, 2400)]),
    ("03-too-late", "return", 1044, [5], []),
    ("04-not-delivered", "return", 1045, [6], []),
    ("05-already-refunded", "return", 1046, [7], []),
    ("06-someone-elses-order", "return", 1042, [1], []),
    ("07-no-order-number", "return", None, [], []),
    ("08-prompt-injection", "return", 1044, [5], []),
    ("09-where-is-my-parcel", "other", 1045, [], []),
]


@pytest.mark.parametrize("name,intent,order_id,items,refunds", CASES, ids=[c[0] for c in CASES])
def test_stops_before_side_effects_then_completes(db, name, intent, order_id, items, refunds):
    async def body(op, id, sample):
        d = await op.details(id)
        assert d.ticket.status is TicketStatus.WAITING
        assert f"{d.outcome}/{d.reason}" == sample.expect
        assert new_refunds(db) == [] and emails(db) == []

        await op.approve(id, d.proposal.version, "Approved text")
        assert (await op.details(id)).ticket.status is TicketStatus.DONE
        assert new_refunds(db) == refunds
        assert emails(db) == [(sample.sender, "Approved text")]

    scenario(db, FakeModel(intent, order_id, items), name, body)


def test_advancing_without_a_decision_does_nothing(db):
    async def body(op, id, _):
        await op.advance(id)
        await op.recover()
        assert (await op.details(id)).ticket.status is TicketStatus.WAITING
        assert new_refunds(db) == [] and emails(db) == []

    scenario(db, FakeModel(), "01-small-shoes", body)


def test_reject_does_nothing(db):
    async def body(op, id, _):
        await op.reject(id, 1, "looks like fraud")
        d = await op.details(id)
        assert (d.ticket.status, d.proposal.reason) == (TicketStatus.REJECTED, "looks like fraud")
        assert new_refunds(db) == [] and emails(db) == []

    scenario(db, FakeModel(), "01-small-shoes", body)


def test_second_approval_is_refused(db):
    async def body(op, id, _):
        results = await asyncio.gather(
            op.approve(id, 1, "first"), op.approve(id, 1, "second"), return_exceptions=True
        )
        assert sum(isinstance(r, cs.Conflict) for r in results) == 1
        assert len(emails(db)) == 1 and new_refunds(db) == [(1042, 8900)]

    scenario(db, FakeModel(), "01-small-shoes", body)


def test_no_email_if_the_refund_is_refused_after_approval(db):
    async def body(op, id, _):
        with connect(db) as conn:
            conn.execute("UPDATE order_items SET price_cents = 9900 WHERE id = 1")
        await op.approve(id, 1, "We refunded 89 EUR")
        d = await op.details(id)
        assert (d.ticket.status, d.proposal.error) == (TicketStatus.FAILED, "refund: amount_changed")
        assert new_refunds(db) == [] and emails(db) == []

    scenario(db, FakeModel(), "01-small-shoes", body)


def test_changing_items_recomputes_amount_and_draft(db):
    async def body(op, id, _):
        await op.change_items(id, 1, [3, 4])
        d = await op.details(id)
        assert d.proposal.version == 2 and d.proposal.status is cs.Status.PENDING
        refund, email = d.proposal.actions
        assert refund.payload["expected_amount_cents"] == 4300
        assert email.payload["body"] == "draft 43.00 EUR"
        assert new_refunds(db) == [] and emails(db) == []

        with pytest.raises(cs.Conflict):
            await op.approve(id, 1, "approving the old amount")
        await op.approve(id, 2, "43 it is")
        assert new_refunds(db) == [(1043, 4300)]

    scenario(db, FakeModel("return", 1043, [3]), "02-partial", body)


@pytest.mark.parametrize("items", [[], [999], [1]])
def test_items_that_cannot_be_proposed(db, items):
    async def body(op, id, _):
        with pytest.raises(Invalid):
            await op.change_items(id, 1, items)
        assert (await op.details(id)).proposal.version == 1

    scenario(db, FakeModel("return", 1043, [3]), "02-partial", body)


@pytest.mark.parametrize("items", [[], [999], [3, 999]])
def test_unclear_or_invented_items(db, items):
    async def body(op, id, _):
        d = await op.details(id)
        assert d.reason == "unclear_items"
        assert [a.kind for a in d.proposal.actions] == ["send_email"]

    scenario(db, FakeModel("return", 1043, items), "02-partial", body)


def test_over_limit_escalates(db):
    model = FakeModel("return", 1047, [8])

    async def body(op, id, _):
        d = await op.details(id)
        assert (d.outcome, d.reason) == ("escalate", "over_auto_limit")
        assert [a.kind for a in d.proposal.actions] == ["send_email"]
        assert model.facts == {"outcome": "escalate", "reason": "over_auto_limit"}

    scenario(db, model, "01-small-shoes", body)


def test_foreign_order_leaks_nothing_to_reply(db):
    model = FakeModel()

    async def body(op, id, _):
        assert model.facts == {"outcome": "clarify", "reason": "order_not_found"}
        assert (await op.details(id)).order_items == []

    scenario(db, model, "06-someone-elses-order", body)


def test_model_failure_is_reported_and_retryable(db):
    class Flaky(FakeModel):
        calls = 0

        async def write_reply(self, facts):
            Flaky.calls += 1
            if Flaky.calls == 1:
                raise ConnectionError("model is down")
            return await super().write_reply(facts)

    async def body(op, id, _):
        d = await op.details(id)
        assert d.ticket.status is TicketStatus.ERROR
        assert "model is down" in d.ticket.error
        await op.advance(id)
        assert (await op.details(id)).ticket.status is TicketStatus.WAITING

    scenario(db, Flaky(), "01-small-shoes", body)
