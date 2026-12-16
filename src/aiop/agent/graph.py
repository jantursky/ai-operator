"""LangGraph workflow for a return ticket.

extract -> lookup -> check -> decide -> draft -> propose -> approval -> execute

A node that already knows the outcome (clarify, escalate) routes straight to draft.
Nothing before `execute` has side effects outside this application. `approval` pauses
the run until a human has decided, and `execute` performs only what they approved.
"""

import json
from collections.abc import Callable
from datetime import date
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from mcp import ClientSession

from countersign import Action, Countersign, Handler, Refused, Status

from .model import Model


class State(TypedDict, total=False):
    ticket_id: str
    sender: str
    message: str
    received_on: str  # ISO date; the return window is measured to this day
    order_id: int
    order: dict[str, Any]
    shipment: dict[str, Any]
    item_ids: list[int]
    eligibility: dict[str, Any]
    outcome: str  # refund | reject | clarify | escalate
    reason: str
    draft: str


Log = Callable[[str], None]


async def call_tool(session: ClientSession, name: str, **args: Any) -> dict[str, Any]:
    result = await session.call_tool(name, args)
    text = "".join(c.text for c in result.content if c.type == "text")
    if result.isError:
        raise RuntimeError(f"MCP tool {name} failed: {text}")
    return json.loads(text)


def reply_facts(state: State, item_ids: list[int] | None, amount_cents: int | None) -> dict[str, Any]:
    """What the model is allowed to know when it writes to the customer."""
    facts: dict[str, Any] = {"outcome": state["outcome"], "reason": state["reason"]}
    if state["outcome"] != "escalate" and "order" in state:
        facts["order_id"] = state["order_id"]
        facts["items"] = [
            i["name"] for i in state["order"]["items"] if item_ids is None or i["id"] in item_ids
        ]
        facts["shipment"] = state["shipment"]
    if state["outcome"] == "refund" and amount_cents is not None:
        facts["amount"] = f"{amount_cents / 100:.2f} EUR"
    return facts


def build_actions(
    state: State, body: str, item_ids: list[int] | None, amount_cents: int | None
) -> list[Action]:
    actions = []
    if state["outcome"] == "refund":
        actions.append(
            Action(
                "refund",
                {
                    "order_id": state["order_id"],
                    "item_ids": item_ids,
                    "customer_email": state["sender"],
                    "received_on": state["received_on"],
                    "expected_amount_cents": amount_cents,
                },
            )
        )
    # After the refund: if the refund is refused, the email claiming it must not go out.
    actions.append(Action("send_email", {"to": state["sender"], "body": body}))
    return actions


def build_graph(
    model: Model,
    session: ClientSession,
    approvals: Countersign,
    checkpointer: Any,
    log: Log = lambda _: None,
):
    async def tool(name: str, **args: Any) -> dict[str, Any]:
        data = await call_tool(session, name, **args)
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
            received_on=state["received_on"],
        )
        if "error" in eligibility:
            return stop("escalate", eligibility["error"])
        return {"item_ids": ids, "eligibility": eligibility}

    async def decide(state: State) -> State:
        log("4 decide")
        verdict = state["eligibility"]["verdict"]
        outcome = {"eligible": "refund", "reject": "reject"}.get(verdict, "escalate")
        return stop(outcome, state["eligibility"]["reason"])

    async def draft(state: State) -> State:
        log("5 draft")
        amount = state.get("eligibility", {}).get("amount_cents")
        facts = reply_facts(state, state.get("item_ids"), amount)
        return {"draft": await model.write_reply(facts)}

    async def propose(state: State) -> State:
        log("6 propose")
        amount = state.get("eligibility", {}).get("amount_cents")
        actions = build_actions(state, state["draft"], state.get("item_ids"), amount)
        await approvals.propose(state["ticket_id"], actions)
        return {}

    async def approval(state: State) -> State:
        # This node re-runs from the top on resume, so it must stay free of side effects.
        # The decision is read from the store; the resume value itself is not trusted.
        while (await approvals.get(state["ticket_id"])).status is Status.PENDING:
            interrupt(state["ticket_id"])
        return {}

    async def execute(state: State) -> State:
        log("7 execute")

        def handler(name: str) -> Handler:
            async def run(payload: dict[str, Any], key: str) -> dict[str, Any]:
                result = await tool(
                    "create_refund" if name == "refund" else name, **payload, idempotency_key=key
                )
                if "error" in result:
                    raise Refused(result["error"])
                return result

            return run

        proposal = await approvals.execute(
            state["ticket_id"], {n: handler(n) for n in ("refund", "send_email")}
        )
        log(f"  {proposal.status}" + (f": {proposal.error}" if proposal.error else ""))
        return {}

    async def after_approval(state: State) -> str:
        proposal = await approvals.get(state["ticket_id"])
        return END if proposal.status is Status.REJECTED else "execute"

    def unless_stopped(next_node: str) -> Callable[[State], str]:
        return lambda state: "draft" if "outcome" in state else next_node

    g = StateGraph(State)
    for node in (extract, lookup, check, decide, draft, propose, approval, execute):
        g.add_node(node.__name__, node)
    g.add_edge(START, "extract")
    g.add_conditional_edges("extract", unless_stopped("lookup"), ["lookup", "draft"])
    g.add_conditional_edges("lookup", unless_stopped("check"), ["check", "draft"])
    g.add_conditional_edges("check", unless_stopped("decide"), ["decide", "draft"])
    g.add_edge("decide", "draft")
    g.add_edge("draft", "propose")
    g.add_edge("propose", "approval")
    g.add_conditional_edges("approval", after_approval, ["execute", END])
    g.add_edge("execute", END)
    return g.compile(checkpointer=checkpointer)
