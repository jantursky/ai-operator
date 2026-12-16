"""Writing the customer email, grounded in policy documents where a policy is involved."""

from dataclasses import asdict
from typing import Any

from aiop.knowledge import Index, Passage

from .model import Citation, Model

# Outcomes that tell the customer something about shop policy, with the query used to find
# the source. An email for any of these is only drafted if it cites a verified source.
# Queries are fixed here so that customer text never reaches retrieval or the writer.
POLICY_QUERIES = {
    ("refund", "within_return_window"): "refund for items returned within the return window",
    ("reject", "window_expired"): "return request made after the 14-day return window has passed",
    ("reject", "not_delivered"): "can an order be returned before it has been delivered",
    ("complaint", "within_warranty"): "how a complaint about a defective item is handled",
    ("reject", "warranty_expired"): "complaint made after the 24-month warranty period",
}


def policy_query(facts: dict[str, Any]) -> str | None:
    """The query for the source this email needs, or None if it states no policy."""
    if facts.get("request") == "complaint" and facts["reason"] == "not_delivered":
        return "can a complaint be opened before the order has been delivered"
    return POLICY_QUERIES.get((facts["outcome"], facts["reason"]))


def reply_facts(
    state: dict[str, Any], item_ids: list[int] | None, amount_cents: int | None
) -> dict[str, Any]:
    """What the model is allowed to know about this case when it writes to the customer."""
    facts: dict[str, Any] = {"outcome": state["outcome"], "reason": state["reason"]}
    if state["outcome"] != "escalate" and "order" in state:
        facts["order_id"] = state["order_id"]
        facts["request"] = state.get("intent")
        facts["items"] = [
            i["name"] for i in state["order"]["items"] if item_ids is None or i["id"] in item_ids
        ]
        facts["shipment"] = state["shipment"]
    if state["outcome"] == "refund" and amount_cents is not None:
        facts["amount"] = f"{amount_cents / 100:.2f} EUR"
    return facts


def _squash(text: str) -> str:
    return " ".join(text.split())


def verified(citations: list[Citation], passages: list[Passage]) -> list[dict[str, str]]:
    """Keep the citations whose quote really appears in the passage they point to."""
    by_id = {p.id: p for p in passages}
    result = []
    for c in citations:
        passage, quote = by_id.get(c.passage_id), _squash(c.quote)
        if passage and len(quote.split()) >= 4 and quote in _squash(passage.text):
            result.append(
                {"document": passage.document, "heading": passage.heading, "quote": quote}
            )
    return result


async def compose(
    model: Model, index: Index, facts: dict[str, Any]
) -> tuple[str, dict[str, Any]]:
    """Return the email body and the reviewer-facing context for it.

    If the outcome needs a source and none can be verified, the body is empty and the
    operator has to write the email.
    """
    query = policy_query(facts)
    if query is None:
        reply = await model.write_reply(facts, [])
        return reply.body, {"citations": [], "missing_source": False}

    passages = await index.search(query)
    if passages:
        reply = await model.write_reply(facts, [asdict(p) for p in passages])
        citations = verified(reply.citations, passages)
        if citations and reply.body.strip():
            return reply.body, {"citations": citations, "missing_source": False}
    return "", {"citations": [], "missing_source": True}
