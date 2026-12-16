"""Shop operations and business rules. Everything that touches money is decided here."""

import sqlite3
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from .db import connect

RETURN_WINDOW_DAYS = 14
WARRANTY_YEARS = 2
# Cumulative per order, so splitting a return into several requests cannot bypass it.
AUTO_REFUND_LIMIT_CENTS = 20_000


class ShopError(Exception):
    pass


def _owned_order(conn: sqlite3.Connection, order_id: int, email: str) -> sqlite3.Row:
    row = conn.execute(
        """SELECT o.id, o.created_on FROM orders o JOIN customers c ON c.id = o.customer_id
           WHERE o.id = ? AND c.email = ?""",
        (order_id, email.strip().lower()),
    ).fetchone()
    if row is None:
        # Same answer for "does not exist" and "belongs to someone else".
        raise ShopError("order_not_found")
    return row


def get_order(path: Path, order_id: int, email: str) -> dict[str, Any]:
    with connect(path) as conn:
        order = _owned_order(conn, order_id, email)
        items = conn.execute(
            """SELECT i.id, i.name, i.price_cents,
                      EXISTS (SELECT 1 FROM refund_items r WHERE r.order_item_id = i.id) AS refunded
               FROM order_items i WHERE i.order_id = ? ORDER BY i.id""",
            (order_id,),
        ).fetchall()
        return {
            "order_id": order_id,
            "created_on": order["created_on"],
            "items": [{**dict(i), "refunded": bool(i["refunded"])} for i in items],
        }


def get_shipment(path: Path, order_id: int, email: str) -> dict[str, Any]:
    with connect(path) as conn:
        _owned_order(conn, order_id, email)
        row = conn.execute(
            "SELECT status, carrier, delivered_on FROM shipments WHERE order_id = ?",
            (order_id,),
        ).fetchone()
        return dict(row)


def _evaluate(
    conn: sqlite3.Connection, order_id: int, item_ids: list[int], email: str, today: date
) -> dict[str, Any]:
    _owned_order(conn, order_id, email)
    ids = sorted(set(item_ids))
    if not ids:
        raise ShopError("no_items")
    marks = ",".join("?" * len(ids))
    items = conn.execute(
        f"SELECT id, price_cents FROM order_items WHERE order_id = ? AND id IN ({marks})",
        (order_id, *ids),
    ).fetchall()
    if len(items) != len(ids):
        raise ShopError("item_not_in_order")

    amount = sum(i["price_cents"] for i in items)

    def verdict(value: str, reason: str) -> dict[str, Any]:
        return {"verdict": value, "reason": reason, "amount_cents": amount}

    if conn.execute(
        f"SELECT 1 FROM refund_items WHERE order_item_id IN ({marks})", ids
    ).fetchone():
        return verdict("reject", "already_refunded")

    shipment = conn.execute(
        "SELECT status, delivered_on FROM shipments WHERE order_id = ?", (order_id,)
    ).fetchone()
    if shipment["status"] != "delivered":
        return verdict("reject", "not_delivered")

    deadline = date.fromisoformat(shipment["delivered_on"]) + timedelta(days=RETURN_WINDOW_DAYS)
    if today > deadline:
        return verdict("reject", "window_expired")

    (already,) = conn.execute(
        "SELECT COALESCE(SUM(amount_cents), 0) FROM refunds WHERE order_id = ?", (order_id,)
    ).fetchone()
    if already + amount > AUTO_REFUND_LIMIT_CENTS:
        return verdict("escalate", "over_auto_limit")

    return verdict("eligible", "within_return_window")


def check_return_eligibility(
    path: Path, order_id: int, item_ids: list[int], email: str, received_on: date
) -> dict[str, Any]:
    """The return window is measured to the day the request arrived, not the day it is handled."""
    with connect(path) as conn:
        return _evaluate(conn, order_id, item_ids, email, received_on)


def create_refund(
    path: Path,
    order_id: int,
    item_ids: list[int],
    email: str,
    idempotency_key: str,
    received_on: date,
    expected_amount_cents: int,
) -> dict[str, Any]:
    ids = sorted(set(item_ids))
    with connect(path) as conn:
        # Take the write lock first: rules are re-checked and the refund written atomically.
        conn.execute("BEGIN IMMEDIATE")
        try:
            _owned_order(conn, order_id, email)
            existing = conn.execute(
                "SELECT id, order_id, amount_cents FROM refunds WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            if existing:
                stored = [
                    r[0]
                    for r in conn.execute(
                        "SELECT order_item_id FROM refund_items WHERE refund_id = ? ORDER BY 1",
                        (existing["id"],),
                    )
                ]
                if existing["order_id"] != order_id or stored != ids:
                    raise ShopError("idempotency_key_reused")
                conn.execute("ROLLBACK")
                return {"refund_id": existing["id"], "amount_cents": existing["amount_cents"]}

            result = _evaluate(conn, order_id, ids, email, received_on)
            if result["verdict"] != "eligible":
                raise ShopError(result["reason"])
            if result["amount_cents"] != expected_amount_cents:
                raise ShopError("amount_changed")

            refund_id = conn.execute(
                "INSERT INTO refunds (order_id, amount_cents, idempotency_key) VALUES (?, ?, ?)",
                (order_id, result["amount_cents"], idempotency_key),
            ).lastrowid
            conn.executemany(
                "INSERT INTO refund_items VALUES (?, ?)", [(refund_id, i) for i in ids]
            )
            conn.execute("COMMIT")
            return {"refund_id": refund_id, "amount_cents": result["amount_cents"]}
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise


def send_email(path: Path, to: str, body: str, idempotency_key: str) -> dict[str, Any]:
    """Put a message into the fake outbox. Nothing leaves the machine."""
    with connect(path) as conn:
        conn.execute(
            "INSERT INTO emails (recipient, body, idempotency_key) VALUES (?, ?, ?) "
            "ON CONFLICT (idempotency_key) DO NOTHING",
            (to, body, idempotency_key),
        )
        row = conn.execute(
            "SELECT id, recipient, body FROM emails WHERE idempotency_key = ?", (idempotency_key,)
        ).fetchone()
        if (row["recipient"], row["body"]) != (to, body):
            raise ShopError("idempotency_key_reused")
        return {"email_id": row["id"]}


def _warranty_end(delivered: date) -> date:
    try:
        return delivered.replace(year=delivered.year + WARRANTY_YEARS)
    except ValueError:  # delivered on 29 February
        return delivered.replace(year=delivered.year + WARRANTY_YEARS, day=28)


def _evaluate_complaint(
    conn: sqlite3.Connection, order_id: int, item_ids: list[int], email: str, received_on: date
) -> dict[str, Any]:
    _owned_order(conn, order_id, email)
    ids = sorted(set(item_ids))
    if not ids:
        raise ShopError("no_items")
    marks = ",".join("?" * len(ids))
    (found,) = conn.execute(
        f"SELECT COUNT(*) FROM order_items WHERE order_id = ? AND id IN ({marks})", (order_id, *ids)
    ).fetchone()
    if found != len(ids):
        raise ShopError("item_not_in_order")

    if conn.execute(f"SELECT 1 FROM refund_items WHERE order_item_id IN ({marks})", ids).fetchone():
        return {"verdict": "reject", "reason": "already_refunded"}
    if conn.execute(
        f"SELECT 1 FROM complaint_items WHERE order_item_id IN ({marks})", ids
    ).fetchone():
        return {"verdict": "reject", "reason": "complaint_exists"}

    shipment = conn.execute(
        "SELECT status, delivered_on FROM shipments WHERE order_id = ?", (order_id,)
    ).fetchone()
    if shipment["status"] != "delivered":
        return {"verdict": "reject", "reason": "not_delivered"}
    if received_on > _warranty_end(date.fromisoformat(shipment["delivered_on"])):
        return {"verdict": "reject", "reason": "warranty_expired"}
    return {"verdict": "eligible", "reason": "within_warranty"}


def check_complaint_eligibility(
    path: Path, order_id: int, item_ids: list[int], email: str, received_on: date
) -> dict[str, Any]:
    with connect(path) as conn:
        return _evaluate_complaint(conn, order_id, item_ids, email, received_on)


def create_complaint(
    path: Path,
    order_id: int,
    item_ids: list[int],
    email: str,
    idempotency_key: str,
    received_on: date,
) -> dict[str, Any]:
    ids = sorted(set(item_ids))
    with connect(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            _owned_order(conn, order_id, email)
            existing = conn.execute(
                "SELECT id, order_id FROM complaints WHERE idempotency_key = ?", (idempotency_key,)
            ).fetchone()
            if existing:
                stored = [
                    r[0]
                    for r in conn.execute(
                        "SELECT order_item_id FROM complaint_items WHERE complaint_id = ? ORDER BY 1",
                        (existing["id"],),
                    )
                ]
                if existing["order_id"] != order_id or stored != ids:
                    raise ShopError("idempotency_key_reused")
                conn.execute("ROLLBACK")
                return {"complaint_id": existing["id"]}

            result = _evaluate_complaint(conn, order_id, ids, email, received_on)
            if result["verdict"] != "eligible":
                raise ShopError(result["reason"])

            complaint_id = conn.execute(
                "INSERT INTO complaints (order_id, idempotency_key) VALUES (?, ?)",
                (order_id, idempotency_key),
            ).lastrowid
            conn.executemany(
                "INSERT INTO complaint_items VALUES (?, ?)", [(complaint_id, i) for i in ids]
            )
            conn.execute("COMMIT")
            return {"complaint_id": complaint_id}
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
