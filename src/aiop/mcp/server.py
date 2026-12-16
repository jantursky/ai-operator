"""MCP server over the fake e-shop (stdio).

`customer_email` (the sender of the ticket) and `received_on` (the day the ticket arrived)
are supplied by the calling application and never by a model. Orders of other customers
are invisible.
"""

from collections.abc import Callable
from datetime import date
from typing import Any

from mcp.server.fastmcp import FastMCP

from aiop.shop import service
from aiop.shop.db import db_path

server = FastMCP("aiop-shop", log_level="WARNING")


def _call(fn: Callable[..., dict[str, Any]], *args: Any) -> dict[str, Any]:
    # Business errors are data for the caller; anything else surfaces as a tool error.
    try:
        return fn(db_path(), *args)
    except service.ShopError as e:
        return {"error": str(e)}


@server.tool()
def get_order(order_id: int, customer_email: str) -> dict[str, Any]:
    """Get an order with its items. Prices are in euro cents."""
    return _call(service.get_order, order_id, customer_email)


@server.tool()
def get_shipment(order_id: int, customer_email: str) -> dict[str, Any]:
    """Get shipment status and delivery date of an order."""
    return _call(service.get_shipment, order_id, customer_email)


@server.tool()
def check_return_eligibility(
    order_id: int, item_ids: list[int], customer_email: str, received_on: date
) -> dict[str, Any]:
    """Check whether the given items can be refunded. Read-only."""
    return _call(service.check_return_eligibility, order_id, item_ids, customer_email, received_on)


@server.tool()
def create_refund(
    order_id: int,
    item_ids: list[int],
    customer_email: str,
    idempotency_key: str,
    received_on: date,
    expected_amount_cents: int,
) -> dict[str, Any]:
    """Refund the given items. The amount is computed and all rules re-checked by the shop."""
    return _call(
        service.create_refund,
        order_id,
        item_ids,
        customer_email,
        idempotency_key,
        received_on,
        expected_amount_cents,
    )


@server.tool()
def check_complaint_eligibility(
    order_id: int, item_ids: list[int], customer_email: str, received_on: date
) -> dict[str, Any]:
    """Check whether a warranty complaint can be opened for the given items. Read-only."""
    return _call(
        service.check_complaint_eligibility, order_id, item_ids, customer_email, received_on
    )


@server.tool()
def create_complaint(
    order_id: int,
    item_ids: list[int],
    customer_email: str,
    idempotency_key: str,
    received_on: date,
) -> dict[str, Any]:
    """Open a warranty complaint for the given items. All rules are re-checked by the shop."""
    return _call(
        service.create_complaint, order_id, item_ids, customer_email, idempotency_key, received_on
    )


@server.tool()
def send_email(to: str, body: str, idempotency_key: str) -> dict[str, Any]:
    """Send an email to a customer (fake outbox)."""
    return _call(service.send_email, to, body, idempotency_key)


if __name__ == "__main__":
    server.run()
