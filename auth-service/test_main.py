import os
import uuid

os.environ["AUTH_DB_URL"] = "sqlite:///./test_auth.db"

import pytest
from fastapi.testclient import TestClient
from main import app, Base, engine

client = TestClient(app)


@pytest.fixture(autouse=True)
def clean_db():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    yield


def unique_tenant():
    return f"acme-{uuid.uuid4().hex[:8]}"


def test_register_new_user_creates_tenant_and_returns_token():
    tenant = unique_tenant()
    resp = client.post("/register", json={
        "tenant_name": tenant, "email": "alice@example.com",
        "password": "secret123", "role": "admin",
    })
    assert resp.status_code == 201
    body = resp.json()
    assert body["token_type"] == "bearer"
    assert body["role"] == "admin"
    assert "access_token" in body
    assert "refresh_token" in body


def test_duplicate_registration_rejected():
    tenant = unique_tenant()
    payload = {"tenant_name": tenant, "email": "bob@example.com", "password": "secret123"}
    first = client.post("/register", json=payload)
    assert first.status_code == 201
    second = client.post("/register", json=payload)
    assert second.status_code == 400


def test_login_success_and_failure():
    tenant = unique_tenant()
    client.post("/register", json={
        "tenant_name": tenant, "email": "carol@example.com", "password": "correcthorse",
    })
    ok = client.post("/login", json={
        "tenant_name": tenant, "email": "carol@example.com", "password": "correcthorse",
    })
    assert ok.status_code == 200

    bad = client.post("/login", json={
        "tenant_name": tenant, "email": "carol@example.com", "password": "wrongpass",
    })
    assert bad.status_code == 401


def test_login_unknown_tenant_fails():
    resp = client.post("/login", json={
        "tenant_name": "does-not-exist", "email": "x@example.com", "password": "whatever",
    })
    assert resp.status_code == 401


def test_refresh_token_rotates_and_old_one_is_revoked():
    tenant = unique_tenant()
    reg = client.post("/register", json={
        "tenant_name": tenant, "email": "dave@example.com", "password": "secret123",
    }).json()
    old_refresh = reg["refresh_token"]

    refreshed = client.post("/refresh", json={"refresh_token": old_refresh})
    assert refreshed.status_code == 200
    assert refreshed.json()["refresh_token"] != old_refresh

    # old refresh token must now be rejected (rotation)
    reused = client.post("/refresh", json={"refresh_token": old_refresh})
    assert reused.status_code == 401


def test_logout_revokes_refresh_token():
    tenant = unique_tenant()
    reg = client.post("/register", json={
        "tenant_name": tenant, "email": "erin@example.com", "password": "secret123",
    }).json()
    refresh_token = reg["refresh_token"]

    logout = client.post("/logout", json={"refresh_token": refresh_token})
    assert logout.status_code == 204

    reuse = client.post("/refresh", json={"refresh_token": refresh_token})
    assert reuse.status_code == 401


def test_health_reports_db_status():
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["db"] is True
