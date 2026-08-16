import os
os.environ["NOTIF_DB_URL"] = "sqlite:///./test_notifications.db"

import pytest
from fastapi.testclient import TestClient
from main import app, Base, engine

client = TestClient(app)


@pytest.fixture(autouse=True)
def clean_db():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    yield


def test_notify_creates_record_and_returns_message():
    resp = client.post("/notify", json={
        "event": "ticket_created", "ticket_id": 1, "tenant_id": 5,
        "title": "Payment failing", "status": "open", "assignee_email": "dev@example.com",
    })
    assert resp.status_code == 201
    body = resp.json()
    assert body["delivered"] is True
    assert "Payment failing" in body["message"]


def test_list_notifications_scoped_by_tenant():
    client.post("/notify", json={
        "event": "ticket_created", "ticket_id": 1, "tenant_id": 1,
        "title": "T1 issue", "status": "open",
    })
    client.post("/notify", json={
        "event": "ticket_created", "ticket_id": 2, "tenant_id": 2,
        "title": "T2 issue", "status": "open",
    })
    resp = client.get("/notifications?tenant_id=1")
    results = resp.json()
    assert len(results) == 1
    assert results[0]["ticket_id"] == 1


def test_unknown_event_falls_back_to_generic_message():
    resp = client.post("/notify", json={
        "event": "something_new", "ticket_id": 9, "tenant_id": 1,
        "title": "X", "status": "open",
    })
    assert resp.status_code == 201
    assert "something_new" in resp.json()["message"]
