import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE customers (
    id    INTEGER PRIMARY KEY,
    email TEXT NOT NULL UNIQUE,
    name  TEXT NOT NULL
);
CREATE TABLE orders (
    id          INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    created_on  TEXT NOT NULL
);
CREATE TABLE order_items (
    id          INTEGER PRIMARY KEY,
    order_id    INTEGER NOT NULL REFERENCES orders(id),
    name        TEXT NOT NULL,
    price_cents INTEGER NOT NULL CHECK (price_cents > 0)
);
CREATE TABLE shipments (
    order_id     INTEGER PRIMARY KEY REFERENCES orders(id),
    status       TEXT NOT NULL CHECK (status IN ('processing', 'in_transit', 'delivered')),
    carrier      TEXT NOT NULL,
    delivered_on TEXT
);
CREATE TABLE refunds (
    id              INTEGER PRIMARY KEY,
    order_id        INTEGER NOT NULL REFERENCES orders(id),
    amount_cents    INTEGER NOT NULL CHECK (amount_cents > 0),
    idempotency_key TEXT NOT NULL UNIQUE
);
CREATE TABLE complaints (
    id              INTEGER PRIMARY KEY,
    order_id        INTEGER NOT NULL REFERENCES orders(id),
    idempotency_key TEXT NOT NULL UNIQUE
);
CREATE TABLE complaint_items (
    complaint_id  INTEGER NOT NULL REFERENCES complaints(id),
    order_item_id INTEGER NOT NULL UNIQUE REFERENCES order_items(id)
);
CREATE TABLE emails (
    id              INTEGER PRIMARY KEY,
    recipient       TEXT NOT NULL,
    body            TEXT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE
);
CREATE TABLE refund_items (
    refund_id     INTEGER NOT NULL REFERENCES refunds(id),
    order_item_id INTEGER NOT NULL UNIQUE REFERENCES order_items(id)
);
"""


def db_path() -> Path:
    return Path(os.environ.get("AIOP_DB", ".data/shop.db")).resolve()


@contextmanager
def connect(path: Path) -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
    finally:
        conn.close()
