import pytest
from fastapi.testclient import TestClient

import main

SECRET = "SUPERSECRETTOKENVALUE"
TOKEN = "token-de-prueba"


@pytest.fixture
def client(monkeypatch):
    # La ingesta exige token siempre (falla cerrado si no está configurado).
    monkeypatch.setenv("INGEST_TOKEN", TOKEN)
    return TestClient(main.app)


@pytest.fixture
def auth():
    return {"X-Ingest-Token": TOKEN}


def test_login_saves_cookie_encrypted(client, auth, tmp_path, monkeypatch):
    monkeypatch.setattr("session_store.SESSION_FILE", tmp_path / "s.enc")
    monkeypatch.setattr("session_store.KEY_FILE", tmp_path / "k.key")
    r = client.post(
        "/api/v1/auth/login",
        json={"cookie": f"Starlink.Com.Sso={SECRET}; starlink.com.account_number=ACC-1"},
        headers=auth,
    )
    assert r.json()["authenticated"] is True
    assert client.get("/api/v1/auth/status").json()["authenticated"] is True
    assert SECRET.encode() not in (tmp_path / "s.enc").read_bytes()  # cifrado, no texto plano


def test_login_without_token_is_rejected(client, tmp_path, monkeypatch):
    monkeypatch.setattr("session_store.SESSION_FILE", tmp_path / "s.enc")
    monkeypatch.setattr("session_store.KEY_FILE", tmp_path / "k.key")
    assert client.post("/api/v1/auth/login", json={"cookie": "a=b"}).status_code == 401
    r = client.post(
        "/api/v1/auth/login",
        json={"cookie": "a=b"},
        headers={"X-Ingest-Token": "token-equivocado"},
    )
    assert r.status_code == 401


def test_login_fails_closed_without_ingest_token(client, auth, monkeypatch):
    """Sin INGEST_TOKEN configurado la ruta no puede quedar abierta."""
    monkeypatch.delenv("INGEST_TOKEN", raising=False)
    r = client.post("/api/v1/auth/login", json={"cookie": "a=b"}, headers=auth)
    assert r.status_code == 503


def test_logout_clears(client, auth, tmp_path, monkeypatch):
    monkeypatch.setattr("session_store.SESSION_FILE", tmp_path / "s.enc")
    monkeypatch.setattr("session_store.KEY_FILE", tmp_path / "k.key")
    client.post("/api/v1/auth/login", json={"cookie": "a=b"}, headers=auth)
    client.post("/api/v1/auth/logout")
    assert client.get("/api/v1/auth/status").json()["authenticated"] is False


def test_login_rejects_empty_values_without_clobbering(client, auth, tmp_path, monkeypatch):
    """Un 'x=' de prueba no debe pisar la sesión real guardada."""
    monkeypatch.setattr("session_store.SESSION_FILE", tmp_path / "s.enc")
    monkeypatch.setattr("session_store.KEY_FILE", tmp_path / "k.key")
    client.post("/api/v1/auth/login", json={"cookie": f"Starlink.Com.Sso={SECRET}"}, headers=auth)
    r = client.post("/api/v1/auth/login", json={"cookie": "x="}, headers=auth)
    assert r.status_code == 400
    assert client.get("/api/v1/auth/status").json()["authenticated"] is True
