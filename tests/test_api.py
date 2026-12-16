import time

import pytest
from fastapi.testclient import TestClient

from aiop.api import create_app
from aiop.runner import memory_operator
from aiop.shop import seed
from test_graph import FakeModel, emails, fake_index, new_refunds


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "shop.db"
    seed.reset(path)
    return path


@pytest.fixture
def client(db):
    app = create_app(lambda: memory_operator(FakeModel(), fake_index(), db))
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client


@pytest.fixture
def emma(client):
    """Id of the 'small shoes' ticket, waiting for approval."""
    client.post("/api/samples")
    for _ in range(300):
        tickets = client.get("/api/tickets").json()
        if all(t["status"] != "processing" for t in tickets):
            return next(t["id"] for t in tickets if "too small. I'd like" in t["message"])
        time.sleep(0.1)
    pytest.fail("tickets did not finish processing")


def test_approve(client, db, emma):
    ticket = client.get(f"/api/tickets/{emma}").json()
    assert ticket["status"] == "waiting"
    assert [a["kind"] for a in ticket["proposal"]["actions"]] == ["refund", "send_email"]
    assert ticket["proposal"]["citations"] and not ticket["proposal"]["missing_source"]
    assert new_refunds(db) == [] and emails(db) == []

    response = client.post(f"/api/tickets/{emma}/approve", json={"version": 1, "email_body": "Hi"})
    assert response.json()["status"] == "done"
    assert new_refunds(db) == [(1042, 8900)]
    assert emails(db) == [("emma@example.com", "Hi")]


def test_recipient_and_amount_cannot_be_overridden(client, db, emma):
    body = {"version": 1, "email_body": "Hi", "to": "eve@example.com", "expected_amount_cents": 1}
    assert client.post(f"/api/tickets/{emma}/approve", json=body).status_code == 200
    assert new_refunds(db) == [(1042, 8900)]
    assert emails(db) == [("emma@example.com", "Hi")]


def test_reject(client, db, emma):
    response = client.post(f"/api/tickets/{emma}/reject", json={"version": 1, "reason": "no"})
    assert response.json()["status"] == "rejected"
    assert new_refunds(db) == [] and emails(db) == []


def test_stale_version_is_a_conflict(client, emma):
    response = client.post(f"/api/tickets/{emma}/approve", json={"version": 7, "email_body": "Hi"})
    assert response.status_code == 409


def test_empty_email_is_invalid(client, emma):
    response = client.post(f"/api/tickets/{emma}/approve", json={"version": 1, "email_body": "  "})
    assert response.status_code == 422


def test_unknown_ticket(client):
    assert client.get("/api/tickets/nope").status_code == 404


def test_cross_origin_write_is_refused(client, db, emma):
    response = client.post(
        f"/api/tickets/{emma}/approve",
        json={"version": 1, "email_body": "Hi"},
        headers={"origin": "https://evil.example"},
    )
    assert response.status_code == 403
    assert new_refunds(db) == [] and emails(db) == []


def test_foreign_host_header_is_refused(client):
    assert client.get("/api/tickets", headers={"host": "evil.example"}).status_code == 400
