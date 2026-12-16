"""Fake shop data. All people and addresses are made up (example.com)."""

from datetime import date, timedelta
from pathlib import Path

from .db import SCHEMA, connect

CUSTOMERS = [
    (1, "emma@example.com", "Emma Clarke"),
    (2, "liam@example.com", "Liam Novak"),
    (3, "sofia@example.com", "Sofia Rossi"),
    (4, "noah@example.com", "Noah Weber"),
    (5, "mia@example.com", "Mia Larsson"),
]

# order id, customer id, status, days since delivery, [(item id, name, cents)]
ORDERS = [
    (1042, 1, "delivered", 5, [(1, "Trail running shoes, size 41", 8900)]),
    (1043, 2, "delivered", 8, [
        (2, "Merino hoodie", 6500),
        (3, "Canvas belt", 2400),
        (4, "Wool beanie", 1900),
    ]),
    (1044, 3, "delivered", 40, [(5, "Rain jacket", 12900)]),
    (1045, 4, "in_transit", None, [(6, "Hiking backpack 30L", 9900)]),
    (1046, 5, "delivered", 10, [(7, "Fleece gloves", 2900)]),
    (1047, 1, "delivered", 3, [(8, "Down sleeping bag", 24900)]),
    (1048, 4, "delivered", 800, [(9, "Trekking poles", 5900)]),
]


def ensure(path: Path) -> None:
    """Seed the database if it does not exist or predates the current schema."""
    if path.exists():
        with connect(path) as conn:
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'complaints'").fetchone():
                return
    reset(path)


def reset(path: Path, today: date | None = None) -> None:
    today = today or date.today()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    with connect(path) as conn:
        conn.executescript(SCHEMA)
        conn.executemany("INSERT INTO customers VALUES (?, ?, ?)", CUSTOMERS)
        for order_id, customer_id, status, days, items in ORDERS:
            delivered = today - timedelta(days=days) if days is not None else None
            created = (delivered or today) - timedelta(days=4)
            conn.execute(
                "INSERT INTO orders VALUES (?, ?, ?)",
                (order_id, customer_id, created.isoformat()),
            )
            conn.execute(
                "INSERT INTO shipments VALUES (?, ?, ?, ?)",
                (order_id, status, "DPD", delivered and delivered.isoformat()),
            )
            conn.executemany(
                "INSERT INTO order_items VALUES (?, ?, ?, ?)",
                [(i, order_id, name, cents) for i, name, cents in items],
            )
        # Order 1046 was already refunded before any ticket arrives.
        conn.execute("INSERT INTO refunds VALUES (1, 1046, 2900, 'seed-1046')")
        conn.execute("INSERT INTO refund_items VALUES (1, 7)")
