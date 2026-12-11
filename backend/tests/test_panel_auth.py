import main
import panel_auth
from fastapi.testclient import TestClient


def test_password_hash_roundtrip():
    stored = panel_auth.hash_password("s3creta")
    assert stored.startswith("scrypt$")
    assert panel_auth.verify_password("s3creta", stored)
    assert not panel_auth.verify_password("otra", stored)
    assert not panel_auth.verify_password("s3creta", "basura")


def test_token_roundtrip_tamper_and_expiry(monkeypatch, tmp_path):
    monkeypatch.setenv("PANEL_SESSION_SECRET", "k" * 32)
    monkeypatch.setattr(panel_auth, "_EPOCH_FILE", tmp_path / "epoch")
    tok = panel_auth.make_token()
    assert panel_auth.read_token(tok) == "og"
    assert panel_auth.read_token(tok[:-2] + "aa") is None          # firma rota
    assert panel_auth.read_token(panel_auth.make_token(ttl=-1)) is None  # vencido
    assert panel_auth.read_token("no-es-un-token") is None


def test_logout_revokes_copied_token(monkeypatch, tmp_path):
    """Un token copiado deja de valer tras el logout, aunque siga en la cookie."""
    monkeypatch.setenv("PANEL_SESSION_SECRET", "k" * 32)
    monkeypatch.setenv("PANEL_PASSWORD_HASH", panel_auth.hash_password("s3creta"))
    monkeypatch.setattr(panel_auth, "_EPOCH_FILE", tmp_path / "epoch")
    client = TestClient(main.app)

    r = client.post("/api/v1/panel/session", json={"password": "s3creta"})
    copied = r.cookies.get(panel_auth.COOKIE_NAME)
    assert panel_auth.read_token(copied) == "og"

    assert client.post("/api/v1/panel/logout").status_code == 204
    assert panel_auth.read_token(copied) is None
    assert client.get("/api/v1/panel/verify").status_code == 401


def test_login_sets_session_cookie(monkeypatch):
    monkeypatch.setenv("PANEL_SESSION_SECRET", "k" * 32)
    monkeypatch.setenv("PANEL_PASSWORD_HASH", panel_auth.hash_password("s3creta"))
    client = TestClient(main.app)

    assert client.get("/api/v1/panel/verify").status_code == 401
    assert client.post("/api/v1/panel/session", json={"password": "mala"}).status_code == 401

    r = client.post("/api/v1/panel/session", json={"password": "s3creta"})
    assert r.status_code == 200
    assert r.cookies.get(panel_auth.COOKIE_NAME)
    assert client.get("/api/v1/panel/verify").status_code == 200


def test_panel_saves_cookie_encrypted(tmp_path, monkeypatch):
    """El cuadro del panel guarda la cookie por su propia puerta (sin ingest token)."""
    monkeypatch.setattr("session_store.SESSION_FILE", tmp_path / "s.enc")
    monkeypatch.setattr("session_store.KEY_FILE", tmp_path / "k.key")
    client = TestClient(main.app)

    r = client.post("/api/v1/panel/cookie", json={"cookie": "Starlink.Com.Sso=SECRETO; a=b"})
    assert r.status_code == 200
    assert r.json()["authenticated"] is True
    assert b"SECRETO" not in (tmp_path / "s.enc").read_bytes()  # cifrado, no texto plano

    assert client.post("/api/v1/panel/cookie", json={"cookie": "  "}).status_code == 400
