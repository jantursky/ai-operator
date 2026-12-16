from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import pytest

from aiop.shop import seed, service
from aiop.shop.db import connect

TODAY = date(2026, 6, 15)
EMMA, LIAM = "emma@example.com", "liam@example.com"


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "shop.db"
    seed.reset(path, today=TODAY)
    return path


def check(db, order, items, email, today=TODAY):
    return service.check_return_eligibility(db, order, items, email, today)


def refund(db, order, items, email, key):
    return service.create_refund(db, order, items, email, key, TODAY)


@pytest.mark.parametrize(
    "order,items,email,verdict,reason",
    [
        (1042, [1], EMMA, "eligible", "within_return_window"),
        (1043, [3], LIAM, "eligible", "within_return_window"),
        (1044, [5], "sofia@example.com", "reject", "window_expired"),
        (1045, [6], "noah@example.com", "reject", "not_delivered"),
        (1046, [7], "mia@example.com", "reject", "already_refunded"),
        (1047, [8], EMMA, "escalate", "over_auto_limit"),
    ],
)
def test_verdicts(db, order, items, email, verdict, reason):
    result = check(db, order, items, email)
    assert (result["verdict"], result["reason"]) == (verdict, reason)


@pytest.mark.parametrize("days,verdict", [(9, "eligible"), (10, "reject")])
def test_window_boundary(db, days, verdict):
    # 1042 was delivered 5 days before TODAY: day 14 is allowed, day 15 is not.
    assert check(db, 1042, [1], EMMA, TODAY + timedelta(days=days))["verdict"] == verdict


@pytest.mark.parametrize("order", [1042, 9999])
def test_foreign_and_missing_orders_look_identical(db, order):
    for call in (service.get_order, service.get_shipment):
        with pytest.raises(service.ShopError, match="^order_not_found$"):
            call(db, order, LIAM)
    with pytest.raises(service.ShopError, match="^order_not_found$"):
        refund(db, order, [1], LIAM, "k")


def test_item_from_another_order(db):
    with pytest.raises(service.ShopError, match="item_not_in_order"):
        check(db, 1043, [1], LIAM)


def test_partial_amount(db):
    assert refund(db, 1043, [3], LIAM, "a")["amount_cents"] == 2400


def test_same_key_is_idempotent(db):
    first = refund(db, 1042, [1], EMMA, "a")
    assert refund(db, 1042, [1], EMMA, "a") == first
    with connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM refunds WHERE order_id = 1042").fetchone()[0] == 1


def test_key_reuse_with_other_items(db):
    refund(db, 1043, [3], LIAM, "a")
    with pytest.raises(service.ShopError, match="idempotency_key_reused"):
        refund(db, 1043, [4], LIAM, "a")


def test_second_key_cannot_refund_same_item(db):
    refund(db, 1042, [1], EMMA, "a")
    with pytest.raises(service.ShopError, match="already_refunded"):
        refund(db, 1042, [1], EMMA, "b")


def test_create_refund_rechecks_limit(db):
    with pytest.raises(service.ShopError, match="over_auto_limit"):
        refund(db, 1047, [8], EMMA, "a")


def test_limit_is_cumulative(db):
    with connect(db) as conn:
        conn.execute("UPDATE order_items SET price_cents = 15000 WHERE id IN (2, 3)")
    refund(db, 1043, [2], LIAM, "a")
    assert check(db, 1043, [3], LIAM)["reason"] == "over_auto_limit"


def test_concurrent_refunds_pay_once(db):
    def attempt(key):
        try:
            return refund(db, 1042, [1], EMMA, key)
        except service.ShopError:
            return None

    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(attempt, map(str, range(8))))
    assert sum(r is not None for r in results) == 1
