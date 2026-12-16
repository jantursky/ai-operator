"""LangGraph workflow for a return ticket.

extract -> lookup -> check -> decide -> execute -> reply

A node that already knows the outcome (clarify, escalate) routes straight to reply.
"""

import hashlib
import json
from collections.abc import Callable
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from mcp import ClientSession

from .model import Model


class State(TypedDict, total=False):
    sender: str
    message: str
    order_id: int
    order: dict[str, Any]
    shipment: dict[str, Any]
    item_ids: list[int]
    eligibility: dict[str, Any]
    outcome: str  # refund | reject | clarify | escalate
    reason: str
    refund: dict[str, Any]
    reply: str


Log = Callable[[str], None]


def build_graph(model: Model, session: ClientSession, log: Log = lambda _: None):
    async def tool(name: str, **args: Any) -> dict[str, Any]:
        result = await session.call_tool(name, args)
        text = "".join(c.text for c in result.content if c.type == "text")
        if result.isError:
            raise RuntimeError(f"MCP tool {name} failed: {text}")
        data = json.loads(text)
        log(f"  mcp {name} {json.dumps(data)}")
        return data

    def stop(outcome: str, reason: str) -> State:
        log(f"  {outcome}: {reason}")
        return {"outcome": outcome, "reason": reason}

    async def extract(state: State) -> State:
        log("1 extract")
        found = await model.extract(state["message"])
        log(f"  intent={found.intent} order_id={found.order_id}")
        if found.intent != "return":
            return stop("escalate", "not_a_return")
        if found.order_id is None:
            return stop("clarify", "missing_order_id")
        return {"order_id": found.order_id}

    async def lookup(state: State) -> State:
        log("2 lookup")
        who = {"order_id": state["order_id"], "customer_email": state["sender"]}
        order = await tool("get_order", **who)
        if "error" in order:
            return stop("clarify", order["error"])
        shipment = await tool("get_shipment", **who)
        return {"order": order, "shipment": shipment}

    async def check(state: State) -> State:
        log("3 check")
        items = state["order"]["items"]
        selected = (await model.select_items(state["message"], items)).item_ids
        ids = sorted(set(selected))
        if not ids or not set(ids) <= {i["id"] for i in items}:
            return stop("clarify", "unclear_items")
        eligibility = await tool(
            "check_return_eligibility",
            order_id=state["order_id"],
            item_ids=ids,
            customer_email=state["sender"],
        )
        if "error" in eligibility:
            return stop("escalate", eligibility["error"])
        return {"item_ids": ids, "eligibility": eligibility}

    async def decide(state: State) -> State:
        log("4 decide")
        verdict = state["eligibility"]["verdict"]
        outcome = {"eligible": "refund", "reject": "reject"}.get(verdict, "escalate")
        return stop(outcome, state["eligibility"]["reason"])

    async def execute(state: State) -> State:
        log("5 execute")
        # Same ticket and same items give the same key, so a retry cannot pay twice.
        key = hashlib.sha256(
            json.dumps(
                [state["sender"], state["message"], state["order_id"], state["item_ids"]]
            ).encode()
        ).hexdigest()
        refund = await tool(
            "create_refund",
            order_id=state["order_id"],
            item_ids=state["item_ids"],
            customer_email=state["sender"],
            idempotency_key=key,
        )
        if "error" in refund:
            return stop("escalate", refund["error"])
        return {"refund": refund}

    async def reply(state: State) -> State:
        log("6 reply")
        facts: dict[str, Any] = {"outcome": state["outcome"], "reason": state["reason"]}
        if state["outcome"] != "escalate" and "order" in state:
            ids = state.get("item_ids")
            facts["order_id"] = state["order_id"]
            facts["items"] = [
                i["name"] for i in state["order"]["items"] if ids is None or i["id"] in ids
            ]
            facts["shipment"] = state["shipment"]
        if state["outcome"] == "refund":
            facts["amount"] = f"{state['refund']['amount_cents'] / 100:.2f} EUR"
        return {"reply": await model.write_reply(facts)}

    def unless_stopped(next_node: str) -> Callable[[State], str]:
        return lambda state: "reply" if "outcome" in state else next_node

    g = StateGraph(State)
    for node in (extract, lookup, check, decide, execute, reply):
        g.add_node(node.__name__, node)
    g.add_edge(START, "extract")
    g.add_conditional_edges("extract", unless_stopped("lookup"), ["lookup", "reply"])
    g.add_conditional_edges("lookup", unless_stopped("check"), ["check", "reply"])
    g.add_conditional_edges("check", unless_stopped("decide"), ["decide", "reply"])
    g.add_conditional_edges(
        "decide",
        lambda s: "execute" if s["outcome"] == "refund" else "reply",
        ["execute", "reply"],
    )
    g.add_edge("execute", "reply")
    g.add_edge("reply", END)
    return g.compile()
