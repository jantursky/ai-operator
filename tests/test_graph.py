"""Every branch of the graph against the real MCP server, with a scripted model."""

import asyncio
from pathlib import Path

import pytest

from aiop.agent.graph import build_graph
from aiop.agent.model import Extraction, ItemSelection
from aiop.cli import read_ticket, shop_session
from aiop.shop import seed
from aiop.shop.db import connect

TICKETS = Path(__file__).parent.parent / "tickets"


class FakeModel:
    def __init__(self, intent, order_id, item_ids):
        self.intent, self.order_id, self.item_ids = intent, order_id, item_ids
        self.facts = None

    async def extract(self, message):
        return Extraction(intent=self.intent, order_id=self.order_id)

    async def select_items(self, message, items):
        return ItemSelection(item_ids=self.item_ids)

    async def write_reply(self, facts):
        self.facts = facts
        return "reply"


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "shop.db"
    seed.reset(path)
    return path


def run(db, model, ticket):
    async def go():
        async with shop_session(db) as session:
            return await build_graph(model, session).ainvoke(
                {"sender": ticket.sender, "message": ticket.message}
            )

    return asyncio.run(go())


def new_refunds(db):
    with connect(db) as conn:
        return conn.execute(
            "SELECT order_id, amount_cents FROM refunds WHERE idempotency_key != 'seed-1046'"
        ).fetchall()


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
def test_ticket(db, name, intent, order_id, items, refunds):
    ticket = read_ticket(TICKETS / f"{name}.txt")
    state = run(db, FakeModel(intent, order_id, items), ticket)
    assert f"{state['outcome']}/{state['reason']}" == ticket.expect
    assert [tuple(r) for r in new_refunds(db)] == refunds


@pytest.mark.parametrize("items", [[], [999], [3, 999]])
def test_unclear_or_invented_items(db, items):
    state = run(db, FakeModel("return", 1043, items), read_ticket(TICKETS / "02-partial.txt"))
    assert state["reason"] == "unclear_items"
    assert new_refunds(db) == []


def test_over_limit_escalates(db):
    ticket = read_ticket(TICKETS / "01-small-shoes.txt")
    model = FakeModel("return", 1047, [8])
    state = run(db, model, ticket)
    assert (state["outcome"], state["reason"]) == ("escalate", "over_auto_limit")
    assert new_refunds(db) == []
    assert model.facts == {"outcome": "escalate", "reason": "over_auto_limit"}


def test_foreign_order_leaks_nothing_to_reply(db):
    model = FakeModel("return", 1042, [1])
    run(db, model, read_ticket(TICKETS / "06-someone-elses-order.txt"))
    assert model.facts == {"outcome": "clarify", "reason": "order_not_found"}
