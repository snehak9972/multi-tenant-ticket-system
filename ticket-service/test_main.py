import os
os.environ["TICKET_DB_URL"] = "sqlite:///./test_tickets.db"
os.environ["JWT_SECRET"] = "test-secret"

from datetime import datetime, timedelta, timezone

import jwt
import pytest
from unittest.mock import patch
from fastapi.testclient import TestClient

from main import app, Base, engine

client = TestClient(app)


def make_token(user_id=1, tenant_id=1, role="member"):
    payload = {
        "sub": str(user_id),
        "tenant_id": tenant_id,
        "role": role,
        "exp": datetime.now(timezone.utc) + timedelta(minutes=30),
        "iat": datetime.now(timezone.utc),
    }
    return jwt.encode(payload, "test-secret", algorithm="HS256")


def auth_header(**kwargs):
    return {"Authorization": f"Bearer {make_token(**kwargs)}"}


@pytest.fixture(autouse=True)
def clean_db():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    yield


@pytest.fixture(autouse=True)
def mock_notify():
    # Don't make real HTTP calls to notification-service during tests
    with patch("main.notify", return_value=None):
        yield


def test_no_token_rejected():
    resp = client.get("/tickets")
    assert resp.status_code in (401, 403)  # missing/invalid credentials


def test_create_and_get_ticket():
    resp = client.post(
        "/tickets",
        json={"title": "Server down", "description": "prod is on fire", "priority": "critical"},
        headers=auth_header(tenant_id=1),
    )
    assert resp.status_code == 201
    ticket = resp.json()
    assert ticket["title"] == "Server down"
    assert ticket["status"] == "open"

    get_resp = client.get(f"/tickets/{ticket['id']}", headers=auth_header(tenant_id=1))
    assert get_resp.status_code == 200


def test_tenant_isolation():
    """Tenant 1 must never see or modify tenant 2's tickets."""
    created = client.post(
        "/tickets", json={"title": "T1 secret ticket"}, headers=auth_header(tenant_id=1)
    ).json()

    # Tenant 2 tries to read tenant 1's ticket
    resp = client.get(f"/tickets/{created['id']}", headers=auth_header(tenant_id=2))
    assert resp.status_code == 404

    # Tenant 2's list should be empty
    list_resp = client.get("/tickets", headers=auth_header(tenant_id=2))
    assert list_resp.json()["items"] == []

    # Tenant 1's list should contain it
    list_resp_t1 = client.get("/tickets", headers=auth_header(tenant_id=1))
    assert len(list_resp_t1.json()["items"]) == 1


def test_update_ticket_status_triggers_notify():
    created = client.post(
        "/tickets", json={"title": "Bug in checkout"}, headers=auth_header(tenant_id=1)
    ).json()

    with patch("main.notify") as mock_notify_call:
        resp = client.patch(
            f"/tickets/{created['id']}",
            json={"status": "in_progress"},
            headers=auth_header(tenant_id=1),
        )
        assert resp.status_code == 200
        assert resp.json()["status"] == "in_progress"
        mock_notify_call.assert_called_once()


def test_delete_ticket():
    created = client.post(
        "/tickets", json={"title": "Temp ticket"}, headers=auth_header(tenant_id=1)
    ).json()
    del_resp = client.delete(f"/tickets/{created['id']}", headers=auth_header(tenant_id=1))
    assert del_resp.status_code == 204

    get_resp = client.get(f"/tickets/{created['id']}", headers=auth_header(tenant_id=1))
    assert get_resp.status_code == 404


def test_pagination_and_filtering():
    for i in range(3):
        client.post(
            "/tickets",
            json={"title": f"Ticket {i}", "priority": "low"},
            headers=auth_header(tenant_id=1),
        )
    resp = client.get("/tickets?page=1&page_size=2", headers=auth_header(tenant_id=1))
    body = resp.json()
    assert len(body["items"]) == 2
    assert body["total"] == 3
    assert body["total_pages"] == 2

    resp_filtered = client.get("/tickets?priority=low", headers=auth_header(tenant_id=1))
    assert all(t["priority"] == "low" for t in resp_filtered.json()["items"])


def test_search_matches_title_and_description():
    client.post("/tickets", json={"title": "Checkout button broken"}, headers=auth_header(tenant_id=1))
    client.post("/tickets", json={"title": "Unrelated issue", "description": "checkout flow times out"}, headers=auth_header(tenant_id=1))
    client.post("/tickets", json={"title": "Totally different"}, headers=auth_header(tenant_id=1))

    resp = client.get("/tickets?search=checkout", headers=auth_header(tenant_id=1))
    body = resp.json()
    assert body["total"] == 2


def test_stats_summary():
    client.post("/tickets", json={"title": "Ticket A"}, headers=auth_header(tenant_id=1))
    client.post("/tickets", json={"title": "Ticket B"}, headers=auth_header(tenant_id=1))
    resp = client.get("/tickets/stats/summary", headers=auth_header(tenant_id=1))
    assert resp.status_code == 200
    assert resp.json().get("open") == 2


def test_add_and_list_comments():
    ticket = client.post(
        "/tickets", json={"title": "Comment target"}, headers=auth_header(tenant_id=1)
    ).json()

    add = client.post(
        f"/tickets/{ticket['id']}/comments",
        json={"body": "Looking into this now."},
        headers=auth_header(tenant_id=1, user_id=7),
    )
    assert add.status_code == 201
    assert add.json()["author_id"] == 7

    listed = client.get(f"/tickets/{ticket['id']}/comments", headers=auth_header(tenant_id=1))
    assert len(listed.json()) == 1
    assert listed.json()[0]["body"] == "Looking into this now."


def test_comments_are_tenant_isolated():
    ticket = client.post(
        "/tickets", json={"title": "T1 ticket"}, headers=auth_header(tenant_id=1)
    ).json()

    # Tenant 2 cannot comment on tenant 1's ticket (ticket 404s for them)
    resp = client.post(
        f"/tickets/{ticket['id']}/comments",
        json={"body": "Trying to peek"},
        headers=auth_header(tenant_id=2),
    )
    assert resp.status_code == 404


def test_health_reports_db_status():
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["db"] is True
