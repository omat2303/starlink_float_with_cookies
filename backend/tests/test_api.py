import asyncio
from datetime import datetime, timezone

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import main
from database import Base, get_db
from models import Account, Antenna, SyncState
from portal_client import SessionExpired
from sqlalchemy.exc import OperationalError


def _seed(db):
    usd = Account(account_number="ACC-USD", account_name="Juan", client_name="Juan",
                  currency_code="USD", region_code="VE", status="Active",
                  is_billing_suspended=True, balance_due=50.0,
                  next_due_date=datetime(2026, 11, 2),
                  balance_synced_at=datetime.now(timezone.utc))
    uyu = Account(account_number="ACC-UYU", account_name="Juan", client_name="Juan",
                  currency_code="UYU", region_code="UY", status="Active",
                  is_billing_suspended=False, balance_due=1000.0,
                  next_due_date=datetime(2026, 11, 5),
                  balance_synced_at=datetime.now(timezone.utc))
    db.add_all([usd, uyu])
    db.flush()
    db.add(Antenna(kit_number="KIT4M001", account_id=usd.id, model="Mini",
                   service_line_number="SL-1",
                   plan="Residencial", data_total_gb=42.0, data_cycle_gb=6.0,
                   active=True, is_suspended=False,
                   activation_date=datetime(2026, 1, 1)))
    db.add(Antenna(kit_number="KIT400651113", account_id=uyu.id, model="Standard V4",
                   service_line_number="SL-2",
                   plan="Residencial", data_total_gb=None, data_cycle_gb=None,
                   active=False, is_suspended=True))
    db.commit()


@pytest.fixture
def seeded_client():
    eng = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,  # una sola conexión: la DB en memoria no se pierde entre hilos
    )
    Base.metadata.create_all(eng)
    TestSession = sessionmaker(bind=eng)
    db = TestSession()
    _seed(db)
    db.close()

    def override():
        session = TestSession()
        try:
            yield session
        finally:
            session.close()

    main.app.dependency_overrides[get_db] = override
    client = TestClient(main.app)
    client.test_session = TestSession
    yield client
    main.app.dependency_overrides.clear()


def test_clients_grouped_and_mixed_currency_not_summed(seeded_client):
    body = seeded_client.get("/api/v1/clientes").json()
    assert len(body) == 1
    c = body[0]
    assert c["client_name"] == "Juan"
    assert c["is_suspended"] is True                 # cuenta suspendida ⇒ grupo marcado
    assert set(c["currencies"]) == {"USD", "UYU"}     # por cuenta; nunca un total sumado
    assert "total" not in c
    assert c["accounts"][0]["antennas"][0]["model"] == "Mini"
    assert c["accounts"][0]["antennas"][0]["service_line_number"] == "SL-1"


def test_sync_status_reports_no_session(seeded_client, monkeypatch):
    monkeypatch.setattr("main.session_store.has_session", lambda: False)
    body = seeded_client.get("/api/v1/sync-status").json()
    assert body["has_session"] is False


def test_same_client_name_keeps_accounts_separate(seeded_client):
    body = seeded_client.get("/api/v1/clientes").json()
    assert len(body[0]["accounts"]) == 2       # no se fusionan las cuentas


def test_manual_sync_requires_session(seeded_client, monkeypatch):
    monkeypatch.setattr("main.session_store.load", lambda *a, **k: {})
    assert seeded_client.post("/api/v1/sync").status_code == 409


async def _session_expired(*args, **kwargs):
    raise SessionExpired("401")


async def _db_locked(*args, **kwargs):
    raise OperationalError("UPDATE accounts", {}, Exception("database is locked"))


def test_manual_sync_expired_session_returns_409(seeded_client, monkeypatch):
    """Cookie guardada pero vencida: 409 para que el panel pida pegar una nueva."""
    monkeypatch.setattr("main.session_store.load", lambda *a, **k: {"a": "b"})
    monkeypatch.setattr("main.sync_once", _session_expired)
    assert seeded_client.post("/api/v1/sync").status_code == 409


def test_manual_sync_rejects_concurrent_run(seeded_client, monkeypatch):
    """Doble clic / reintento durante un sync: 409, no un 500 por DB bloqueada."""
    monkeypatch.setattr("main.session_store.load", lambda *a, **k: {"a": "b"})
    monkeypatch.setattr("main._sync_running", True)
    r = seeded_client.post("/api/v1/sync")
    assert r.status_code == 409
    assert "en curso" in r.json()["detail"]


def test_manual_sync_database_locked_returns_409(seeded_client, monkeypatch):
    """El loop de worker.py no mira la guarda: si se cruzan, 409 y no 500."""
    monkeypatch.setattr("main.session_store.load", lambda *a, **k: {"a": "b"})
    monkeypatch.setattr("main.sync_once", _db_locked)
    r = seeded_client.post("/api/v1/sync")
    assert r.status_code == 409
    assert main._sync_running is False  # el finally libera la guarda


def test_sync_status_last_sync_sale_en_utc(seeded_client):
    """SQLite guarda UTC sin zona y el panel lo mostraba como hora local."""
    db = seeded_client.test_session()
    db.add(SyncState(last_sync=datetime(2026, 10, 21, 1, 49, 15), accounts=1, antennas=1))
    db.commit()
    db.close()
    last_sync = seeded_client.get("/api/v1/sync-status").json()["last_sync"]
    assert last_sync.endswith(("Z", "+00:00"))


_LIVE: list[str] = []


class _FakePortal:
    """Portal mínimo: sólo la lista de cuentas que devuelve la sesión."""

    def __init__(self, cookies):
        pass

    async def accounts(self):
        return [{"account_number": n} for n in _LIVE]

    async def aclose(self):
        pass


async def _sync_ok(*args, **kwargs):
    return {"accounts": len(_LIVE), "antennas": 0, "errors": 0}


def test_cuentas_que_ya_no_estan_en_el_portal_no_se_muestran(seeded_client, monkeypatch):
    """El sync sólo hacía upsert: lo borrado en Starlink seguía apareciendo."""
    monkeypatch.setattr("main.session_store.load", lambda *a, **k: {"a": "b"})
    monkeypatch.setattr("main.PortalClient", _FakePortal)
    monkeypatch.setattr("main.sync_once", _sync_ok)

    _LIVE[:] = ["ACC-USD"]
    assert seeded_client.post("/api/v1/sync").status_code == 200
    body = seeded_client.get("/api/v1/clientes").json()
    assert [a["account_number"] for c in body for a in c["accounts"]] == ["ACC-USD"]
    resumen = seeded_client.get("/api/v1/resumen").json()
    assert resumen["cuentas"] == 1
    assert resumen["antenas"] == 1  # la antena de la cuenta oculta no cuenta

    # Si el portal la vuelve a devolver, se muestra otra vez.
    _LIVE[:] = ["ACC-USD", "ACC-UYU"]
    assert seeded_client.post("/api/v1/sync").status_code == 200
    body = seeded_client.get("/api/v1/clientes").json()
    assert sorted(a["account_number"] for c in body for a in c["accounts"]) == [
        "ACC-USD",
        "ACC-UYU",
    ]


def test_auto_sync_reintenta_en_5_min_si_falla_de_red(seeded_client, monkeypatch):
    """Un DNS caído al despertar la máquina costaba 2 h de panel viejo."""
    delays = []

    async def _sin_red(*args, **kwargs):
        raise httpx.ConnectError("[Errno 11001] getaddrinfo failed")

    async def _sleep(seconds):
        delays.append(seconds)
        if len(delays) == 2:
            raise asyncio.CancelledError  # corta el loop infinito

    monkeypatch.setattr("main.SessionLocal", seeded_client.test_session)
    monkeypatch.setattr("main.session_store.load", lambda *a, **k: {"a": "b"})
    monkeypatch.setattr("main.PortalClient", _FakePortal)
    monkeypatch.setattr("main.sync_once", _sin_red)
    monkeypatch.setattr("main.asyncio.sleep", _sleep)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(main.auto_sync_loop())
    assert delays == [main.SYNC_RETRY_SECONDS, main.SYNC_RETRY_SECONDS]


def test_auto_sync_actualiza_ultima_sincronizacion(seeded_client, monkeypatch):
    """Sin esto el panel decía "última sincronización" sólo de los syncs manuales."""

    async def _sleep(seconds):
        raise asyncio.CancelledError

    monkeypatch.setattr("main.SessionLocal", seeded_client.test_session)
    monkeypatch.setattr("main.session_store.load", lambda *a, **k: {"a": "b"})
    monkeypatch.setattr("main.PortalClient", _FakePortal)
    monkeypatch.setattr("main.sync_once", _sync_ok)
    monkeypatch.setattr("main.asyncio.sleep", _sleep)

    _LIVE[:] = ["ACC-USD"]
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(main.auto_sync_loop())

    body = seeded_client.get("/api/v1/sync-status").json()
    assert body["last_sync"] is not None
    assert body["accounts"] == 1


def test_auto_sync_no_choca_con_el_sync_manual(seeded_client, monkeypatch):
    """El loop sincroniza al arrancar; si el botón se pulsaba a la vez, SQLite
    devolvía 409 "database is locked" y parecía una cookie vencida."""
    llamadas = []

    async def _sync(*args, **kwargs):
        llamadas.append(1)
        return {"accounts": 1, "antennas": 1, "errors": 0}

    async def _sleep(seconds):
        raise asyncio.CancelledError

    monkeypatch.setattr("main.SessionLocal", seeded_client.test_session)
    monkeypatch.setattr("main.session_store.load", lambda *a, **k: {"a": "b"})
    monkeypatch.setattr("main.PortalClient", _FakePortal)
    monkeypatch.setattr("main.sync_once", _sync)
    monkeypatch.setattr("main.asyncio.sleep", _sleep)
    monkeypatch.setattr("main._sync_running", True)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(main.auto_sync_loop())

    assert llamadas == []  # el sync manual ya está corriendo: el loop no toca la DB
    assert main._sync_running is True  # y no libera la guarda ajena


def test_auto_sync_marca_la_guarda_mientras_corre(seeded_client, monkeypatch):
    """Así el botón recibe un 409 honesto en vez de chocar en SQLite."""
    vistos = []

    async def _sync(*args, **kwargs):
        vistos.append(main._sync_running)
        return {"accounts": 1, "antennas": 1, "errors": 0}

    async def _sleep(seconds):
        raise asyncio.CancelledError

    monkeypatch.setattr("main.SessionLocal", seeded_client.test_session)
    monkeypatch.setattr("main.session_store.load", lambda *a, **k: {"a": "b"})
    monkeypatch.setattr("main.PortalClient", _FakePortal)
    monkeypatch.setattr("main.sync_once", _sync)
    monkeypatch.setattr("main.asyncio.sleep", _sleep)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(main.auto_sync_loop())

    assert vistos == [True]
    assert main._sync_running is False  # el finally la libera


def test_antenna_transferable_after_90_days(seeded_client):
    body = seeded_client.get("/api/v1/clientes").json()
    antennas = [t for a in body[0]["accounts"] for t in a["antennas"]]
    mini = next(t for t in antennas if t["kit_number"] == "KIT4M001")
    otro = next(t for t in antennas if t["kit_number"] == "KIT400651113")
    assert mini["transferable"] is True          # activada hace >90 días
    assert otro["transferable"] is False         # sin fecha de activación


def test_rename_antenna_sets_custom_name(seeded_client):
    r = seeded_client.patch("/api/v1/antennas/KIT4M001", json={"custom_name": "nodo lagunilla"})
    assert r.status_code == 200
    assert r.json()["custom_name"] == "nodo lagunilla"
    assert seeded_client.patch("/api/v1/antennas/KITX", json={"custom_name": "x"}).status_code == 404


def test_upsert_gestion_computes_margin(seeded_client):
    r = seeded_client.put(
        "/api/v1/gestiones",
        json={"client_name": "Juan", "is_administered": True, "is_paid_by_us": True,
              "cost": 60, "price": 120, "currency": "USD"},
    )
    assert r.status_code == 200
    assert r.json()["margin"] == 60
    body = seeded_client.get("/api/v1/clientes").json()
    assert body[0]["gestion"]["price"] == 120
    # Actualizar el mismo cliente no duplica: sigue existiendo una sola gestión.
    seeded_client.put("/api/v1/gestiones", json={"client_name": "Juan", "cost": 70, "price": 120})
    body = seeded_client.get("/api/v1/clientes").json()
    assert body[0]["gestion"]["margin"] == 50


def test_clientes_incluye_corte_y_metadatos_de_saldo(seeded_client):
    body = seeded_client.get("/api/v1/clientes").json()
    account = body[0]["accounts"][0]
    assert account["cutoff_date"].startswith("2026-11-01")
    assert account["balance_stale"] is False
    assert "balance_synced_at" in account
    assert "balance_error" in account


def test_resumen_separa_por_cobrar_por_moneda(seeded_client):
    """La cobranza es sólo Venezuela en USD; UYU no entra al total."""
    data = seeded_client.get("/api/v1/resumen").json()
    assert data["por_cobrar"] == [{"currency": "USD", "amount": 50.0}]
    assert data["revisar"] == 0


def test_resumen_cuenta_sin_dato_como_revisar(seeded_client):
    db = seeded_client.test_session()
    acc = db.query(Account).filter(Account.account_number == "ACC-USD").one()
    acc.balance_due = None
    acc.balance_error = "timeout"
    db.commit()
    db.close()

    data = seeded_client.get("/api/v1/resumen").json()
    assert data["revisar"] == 1
    body = seeded_client.get("/api/v1/clientes").json()
    usd = next(a for a in body[0]["accounts"] if a["account_number"] == "ACC-USD")
    assert usd["balance_due"] is None
    assert usd["balance_error"] == "timeout"


def test_refresh_balance_actualiza_la_cuenta(seeded_client, monkeypatch):
    class FakePortal:
        def __init__(self, cookies):
            pass

        async def balance(self, account_number):
            return (60.0, "USD")

        async def aclose(self):
            pass

    monkeypatch.setattr("main.session_store.load", lambda *a, **k: {"a": "b"})
    monkeypatch.setattr("main.PortalClient", FakePortal)
    r = seeded_client.post("/api/v1/accounts/ACC-USD/refresh-balance")
    assert r.status_code == 200
    assert r.json()["balance_due"] == 60.0

    db = seeded_client.test_session()
    account = db.query(Account).filter(Account.account_number == "ACC-USD").one()
    assert account.balance_due == 60.0
    assert account.balance_synced_at is not None
    db.close()


def test_refresh_balance_sin_sesion_409(seeded_client, monkeypatch):
    monkeypatch.setattr("main.session_store.load", lambda *a, **k: {})
    assert seeded_client.post("/api/v1/accounts/ACC-USD/refresh-balance").status_code == 409


def test_refresh_balance_cuenta_inexistente_404(seeded_client, monkeypatch):
    monkeypatch.setattr("main.session_store.load", lambda *a, **k: {"a": "b"})
    assert seeded_client.post("/api/v1/accounts/ACC-X/refresh-balance").status_code == 404
