"""StarPanel: panel web del lote Starlink, agrupado por cliente.

Sólo lectura salvo ``POST /sync`` (que consulta el portal y actualiza la DB).
Las cuentas se agrupan por ``client_name``; nunca se suman montos de monedas
distintas.
"""
import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

import session_store
from auth_routes import router as auth_router
from backup import backup_loop
from config import startup_check
from database import Base, SessionLocal, engine, ensure_schema, get_db
from models import Account, Antenna, Gestion, SyncState
from notify import maybe_send_weekly
from panel_auth import router as panel_router
from portal_client import PortalClient, SessionExpired
from worker import refresh_connection as refresh_connection_sync, sync_once

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

SYNC_INTERVAL_SECONDS = 7200  # 2 h, igual que worker
SYNC_RETRY_SECONDS = 300  # 5 min: al despertar la máquina la red/DNS tarda en volver

# Dos syncs a la vez chocan en SQLite ("database is locked"). La marcan el botón
# (POST /sync) y el loop automático: si no, el sync de arranque del loop hacía
# fallar el botón con un 409 que parecía una cookie vencida.
_sync_running = False


def _save_sync_state(db: Session, stats: dict) -> None:
    """Marca la última sincronización (la lee la barra de estado del panel)."""
    state = db.query(SyncState).first()
    if state is None:
        state = SyncState()
        db.add(state)
    state.last_sync = datetime.now(timezone.utc).replace(tzinfo=None)
    state.accounts = stats["accounts"]
    state.antennas = stats["antennas"]
    db.commit()


async def auto_sync_loop() -> None:
    """Sincroniza cada 2 h y, si el intento falla, reintenta en 5 min.

    El loop de ``worker.py`` dormía 2 h después de *cualquier* intento, así que
    un fallo de DNS (típico al despertar la máquina, que reanuda justo cuando
    vence el timer) dejaba el panel sin datos hasta 2 h después. Además sólo
    ``POST /sync`` escribía ``SyncState``: los syncs automáticos no se veían en
    "última sincronización". Ver docs/testing/2026-10-31-auto-sync-2h.md.
    """
    global _sync_running
    while True:
        delay = SYNC_INTERVAL_SECONDS
        db = SessionLocal()
        try:
            cookies = session_store.load()
            if not cookies:
                logger.info("sync automático: sin sesión guardada")
                delay = SYNC_RETRY_SECONDS
            elif _sync_running:
                # Un sync manual está corriendo y va a dejar los datos frescos.
                logger.info("sync automático: hay uno en curso, se omite")
            else:
                client = PortalClient(cookies)
                _sync_running = True
                try:
                    stats = await sync_once(client, db)
                    _save_sync_state(db, stats)
                    logger.info("sync automático: %s", stats)
                finally:
                    _sync_running = False
                    await client.aclose()
        except Exception:  # noqa: BLE001 - el loop nunca debe morir
            logger.exception("sync automático falló; reintento en %d min", SYNC_RETRY_SECONDS // 60)
            delay = SYNC_RETRY_SECONDS
        finally:
            db.close()
        await asyncio.sleep(delay)


async def weekly_report_loop() -> None:
    """Cada 30 min intenta el resumen semanal; maybe_send_weekly decide si toca.

    Poll corto (en vez de dormir 7 días) para que una caída el lunes 08:00 se
    recupere al volver a arrancar, sin reenviar si ya salió.
    """
    while True:
        db = SessionLocal()
        try:
            await maybe_send_weekly(db)
        except Exception:  # noqa: BLE001 - el loop nunca debe morir
            logger.exception("reporte semanal falló")
        finally:
            db.close()
        await asyncio.sleep(1800)


@asynccontextmanager
async def lifespan(app: FastAPI):
    startup_check()  # en producción, falla al arrancar si falta un secreto
    Base.metadata.create_all(bind=engine)
    ensure_schema()
    tasks = [
        asyncio.create_task(auto_sync_loop()),
        asyncio.create_task(weekly_report_loop()),
        asyncio.create_task(backup_loop()),
    ]
    logger.info("StarPanel listo")
    yield
    for task in tasks:
        task.cancel()
    logger.info("StarPanel detenido")


app = FastAPI(title="StarPanel API", version="1.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[os.getenv("PANEL_ORIGIN", "http://localhost:3000")],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth_router)
app.include_router(panel_router)


# ---------------------------------------------------------------------- #
#  Schemas
# ---------------------------------------------------------------------- #

class AntennaOut(BaseModel):
    kit_number: str
    service_line_number: str | None
    nickname: str | None  # sobrenombre (ej. nodo lagunilla)
    custom_name: str | None = None  # nombre propio, paralelo a Starlink
    model: str
    plan: str | None
    active: bool  # terminal registrada en la cuenta (no significa encendida)
    is_suspended: bool  # suscripción suspendida/pausada
    is_standby: bool | None = None  # standby/pausada
    subscription_status: int | None = None  # estado de la suscripción
    activation_date: datetime | None = None
    transferable: bool = False  # activa hace >90 días
    cycles: list[dict] = []
    data_cycle_gb: float | None
    data_limit_gb: float | None
    data_total_gb: float | None
    address: str | None
    latitude: float | None
    longitude: float | None
    last_connected: datetime | None
    is_offline: bool | None = None
    network_status: int | None = None
    last_disconnected: datetime | None = None
    last_telemetry_at: datetime | None = None


class AccountOut(BaseModel):
    account_number: str
    account_name: str
    currency_code: str | None
    region_code: str | None = None
    balance_due: float | None
    next_due_date: datetime | None
    cutoff_date: datetime | None = None
    balance_synced_at: datetime | None = None
    balance_error: str | None = None
    balance_stale: bool = False
    is_billing_suspended: bool
    antennas: list[AntennaOut]


class GestionOut(BaseModel):
    is_administered: bool = True
    is_paid_by_us: bool = False
    cost: float | None = None
    price: float | None = None
    currency: str | None = None
    notes: str | None = None
    margin: float | None = None  # price - cost


class ClientOut(BaseModel):
    client_name: str
    is_suspended: bool
    currencies: list[str]
    next_due_date: datetime | None
    cutoff_date: datetime | None = None
    gestion: GestionOut
    accounts: list[AccountOut]


class CurrencyTotal(BaseModel):
    currency: str
    amount: float


class SummaryOut(BaseModel):
    clientes: int
    cuentas: int
    antenas: int
    suspendidas: int
    por_vencer: int
    por_vencer_72h: int
    por_cobrar: list[CurrencyTotal] = []
    revisar: int = 0


class BalanceRefreshOut(BaseModel):
    account_number: str
    balance_due: float | None
    currency_code: str | None
    balance_synced_at: datetime | None
    balance_error: str | None


class ConnectionStatsOut(BaseModel):
    accounts: int
    antennas: int
    online: int
    offline: int
    unknown: int
    errors: int


class SyncStatusOut(BaseModel):
    has_session: bool
    last_sync: datetime | None
    accounts: int
    antennas: int


# ---------------------------------------------------------------------- #
#  Helpers
# ---------------------------------------------------------------------- #

def _lowest_due(accounts: list[Account]) -> datetime | None:
    dates = [a.next_due_date for a in accounts if a.next_due_date is not None]
    return min(dates) if dates else None


def _is_ve_usd(account: Account) -> bool:
    """La cobranza que se muestra es sólo Venezuela en dólares."""
    return account.region_code == "VE" and (account.currency_code or "").upper() == "USD"


STALE_HOURS = 3


def _cutoff(due: datetime | None) -> datetime | None:
    """Fecha de corte: Starlink corta el día anterior al vencimiento."""
    return due - timedelta(days=1) if due else None


def _balance_is_stale(synced: datetime | None, now: datetime) -> bool:
    """Sin timestamp (o con más de 3 h) el saldo no se puede dar por bueno."""
    if synced is None:
        return True
    return (now - synced.replace(tzinfo=None)).total_seconds() > STALE_HOURS * 3600


TRANSFERABLE_DAYS = 90


def _is_transferable(antenna: Antenna, now: datetime) -> bool:
    """>90 días de activada: candidata a transferible."""
    if antenna.activation_date is None:
        return False
    activated = antenna.activation_date.replace(tzinfo=None)
    return (now - activated).days > TRANSFERABLE_DAYS


def _cycles(antenna: Antenna) -> list[dict]:
    if not antenna.cycles_json:
        return []
    try:
        return json.loads(antenna.cycles_json)
    except (ValueError, TypeError):
        return []


def _to_antenna_out(antenna: Antenna, now: datetime) -> AntennaOut:
    return AntennaOut(
        kit_number=antenna.kit_number,
        service_line_number=antenna.service_line_number,
        nickname=antenna.nickname,
        custom_name=antenna.custom_name,
        model=antenna.model,
        plan=antenna.plan,
        active=antenna.active,
        is_suspended=antenna.is_suspended,
        is_standby=antenna.is_standby,
        subscription_status=antenna.subscription_status,
        activation_date=antenna.activation_date,
        transferable=_is_transferable(antenna, now),
        cycles=_cycles(antenna),
        data_cycle_gb=antenna.data_cycle_gb,
        data_limit_gb=antenna.data_limit_gb,
        data_total_gb=antenna.data_total_gb,
        address=antenna.address,
        latitude=antenna.latitude,
        longitude=antenna.longitude,
        last_connected=antenna.last_connected,
        is_offline=antenna.is_offline,
        network_status=antenna.network_status,
        last_disconnected=antenna.last_disconnected,
        last_telemetry_at=antenna.last_telemetry_at,
    )


def _to_account_out(account: Account, now: datetime) -> AccountOut:
    return AccountOut(
        account_number=account.account_number,
        account_name=account.account_name,
        currency_code=account.currency_code,
        region_code=account.region_code,
        balance_due=account.balance_due,
        next_due_date=account.next_due_date,
        cutoff_date=_cutoff(account.next_due_date),
        balance_synced_at=account.balance_synced_at,
        balance_error=account.balance_error,
        balance_stale=_balance_is_stale(account.balance_synced_at, now),
        is_billing_suspended=account.is_billing_suspended,
        antennas=[
            _to_antenna_out(a, now)
            for a in sorted(account.antennas, key=lambda a: a.kit_number)
        ],
    )


def _gestion_out(gestion: Gestion | None) -> GestionOut:
    if gestion is None:
        return GestionOut()
    margin = (
        gestion.price - gestion.cost
        if gestion.price is not None and gestion.cost is not None
        else None
    )
    return GestionOut(
        is_administered=gestion.is_administered,
        is_paid_by_us=gestion.is_paid_by_us,
        cost=gestion.cost,
        price=gestion.price,
        currency=gestion.currency,
        notes=gestion.notes,
        margin=margin,
    )


# ---------------------------------------------------------------------- #
#  Endpoints
# ---------------------------------------------------------------------- #

@app.get("/api/v1/clientes", response_model=list[ClientOut])
def list_clients(db: Session = Depends(get_db)):
    """Todas las cuentas agrupadas por cliente (monedas por separado, sin total)."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    groups: dict[str, list[Account]] = {}
    for account in (
        db.query(Account)
        .filter(Account.hidden_at.is_(None))
        .order_by(Account.account_number)
        .all()
    ):
        groups.setdefault(account.client_name, []).append(account)

    gestiones = {g.client_name: g for g in db.query(Gestion).all()}

    return [
        ClientOut(
            client_name=client_name,
            is_suspended=any(a.is_billing_suspended for a in accounts),
            currencies=sorted({a.currency_code for a in accounts if a.currency_code}),
            next_due_date=_lowest_due(accounts),
            cutoff_date=_cutoff(_lowest_due(accounts)),
            gestion=_gestion_out(gestiones.get(client_name)),
            accounts=[_to_account_out(a, now) for a in accounts],
        )
        for client_name, accounts in sorted(groups.items())
    ]


@app.get("/api/v1/resumen", response_model=SummaryOut)
def summary(db: Session = Depends(get_db)):
    """Conteos para la tarjeta superior del panel."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    in_a_week = now + timedelta(days=7)
    in_72h = now + timedelta(hours=72)
    accounts = db.query(Account).filter(Account.hidden_at.is_(None)).all()
    por_vencer_72h = 0
    por_cobrar: dict[str, float] = {}
    revisar = 0
    for a in accounts:
        if a.next_due_date is not None:
            d = a.next_due_date.replace(tzinfo=None)
            if d >= now and d <= in_72h:
                por_vencer_72h += 1
        if a.balance_due is None or a.balance_error is not None or _balance_is_stale(
            a.balance_synced_at, now
        ):
            if _is_ve_usd(a):
                revisar += 1
        if _is_ve_usd(a) and a.balance_due is not None and a.balance_due > 0:
            por_cobrar["USD"] = por_cobrar.get("USD", 0.0) + a.balance_due
    return SummaryOut(
        clientes=len({a.client_name for a in accounts}),
        cuentas=len(accounts),
        antenas=db.query(Antenna).join(Account).filter(Account.hidden_at.is_(None)).count(),
        suspendidas=sum(1 for a in accounts if a.is_billing_suspended),
        por_vencer=sum(
            1
            for a in accounts
            if a.next_due_date is not None and now <= a.next_due_date.replace(tzinfo=None) <= in_a_week
        ),
        por_vencer_72h=por_vencer_72h,
        por_cobrar=[
            CurrencyTotal(currency=currency, amount=round(amount, 2))
            for currency, amount in sorted(por_cobrar.items())
        ],
        revisar=revisar,
    )


@app.post("/api/v1/accounts/{account_number}/refresh-balance", response_model=BalanceRefreshOut)
async def refresh_balance(account_number: str, db: Session = Depends(get_db)):
    """Consulta el saldo de una sola cuenta, sin esperar el sync completo."""
    account = db.query(Account).filter(Account.account_number == account_number).first()
    if account is None:
        raise HTTPException(404, "Cuenta inexistente")

    cookies = session_store.load()
    if not cookies:
        raise HTTPException(409, "No hay sesión de Starlink guardada")

    client = PortalClient(cookies)
    try:
        balance = await client.balance(account_number)
    except SessionExpired:
        raise HTTPException(409, "Sesión vencida: vuelve a traer la cookie")
    except Exception:
        logger.exception("saldo %s falló al verificar", account_number)
        raise HTTPException(502, "No se pudo consultar el saldo en Starlink")
    finally:
        await client.aclose()

    if balance is None:
        account.balance_due = None
        account.balance_error = "sin datos de saldo"
    else:
        account.balance_due = balance[0]
        account.currency_code = balance[1] or account.currency_code
        account.balance_error = None
    account.balance_synced_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(account)

    return BalanceRefreshOut(
        account_number=account.account_number,
        balance_due=account.balance_due,
        currency_code=account.currency_code,
        balance_synced_at=account.balance_synced_at,
        balance_error=account.balance_error,
    )


@app.post("/api/v1/refresh-connection", response_model=ConnectionStatsOut)
async def refresh_connection_endpoint(db: Session = Depends(get_db)):
    """Consulta la telemetría de todas las cuentas y actualiza la conexión."""
    cookies = session_store.load()
    if not cookies:
        raise HTTPException(409, "No hay sesión de Starlink guardada")
    client = PortalClient(cookies)
    try:
        stats = await refresh_connection_sync(client, db)
    except SessionExpired:
        raise HTTPException(409, "Sesión vencida: vuelve a traer la cookie")
    finally:
        await client.aclose()
    return stats


class GestionIn(BaseModel):
    """Cuerpo para crear/editar la gestión de un cliente."""

    client_name: str
    is_administered: bool = True
    is_paid_by_us: bool = False
    cost: float | None = None
    price: float | None = None
    currency: str | None = None
    notes: str | None = None


class AntennaNameIn(BaseModel):
    """Cuerpo para renombrar una antena (nombre propio)."""

    custom_name: str | None = None


@app.put("/api/v1/gestiones", response_model=GestionOut)
def upsert_gestion(payload: GestionIn, db: Session = Depends(get_db)):
    """Crea o actualiza la gestión de un cliente (administración, pago, costo/precio)."""
    gestion = db.query(Gestion).filter(Gestion.client_name == payload.client_name).first()
    if gestion is None:
        gestion = Gestion(client_name=payload.client_name)
        db.add(gestion)
    gestion.is_administered = payload.is_administered
    gestion.is_paid_by_us = payload.is_paid_by_us
    gestion.cost = payload.cost
    gestion.price = payload.price
    gestion.currency = payload.currency
    gestion.notes = payload.notes
    db.commit()
    db.refresh(gestion)
    return _gestion_out(gestion)


@app.patch("/api/v1/antennas/{kit_number}", response_model=AntennaOut)
def rename_antenna(kit_number: str, payload: AntennaNameIn, db: Session = Depends(get_db)):
    """Renombra una antena (nombre propio, paralelo al apodo de Starlink)."""
    antenna = db.query(Antenna).filter(Antenna.kit_number == kit_number).first()
    if antenna is None:
        raise HTTPException(status_code=404, detail="Antena no encontrada")
    antenna.custom_name = (payload.custom_name or "").strip() or None
    db.commit()
    db.refresh(antenna)
    return _to_antenna_out(antenna, datetime.now(timezone.utc).replace(tzinfo=None))


@app.get("/api/v1/sync-status", response_model=SyncStatusOut)
def sync_status(db: Session = Depends(get_db)):
    """Estado de la sesión y de la última sincronización."""
    state = db.query(SyncState).first()
    # SQLite guarda UTC sin zona; el panel lo interpretaba como hora local y
    # mostraba la sincronización 3 h en el futuro. Se marca como UTC al salir.
    last_sync = state.last_sync.replace(tzinfo=timezone.utc) if state and state.last_sync else None
    return SyncStatusOut(
        has_session=session_store.has_session(),
        last_sync=last_sync,
        accounts=state.accounts if state else 0,
        antennas=state.antennas if state else 0,
    )


def _reconcile_accounts(db: Session, live: set[str]) -> None:
    """Oculta lo que el portal ya no devuelve y vuelve a mostrar lo que reaparece."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    for account in db.query(Account).all():
        if account.account_number in live:
            account.hidden_at = None
        elif account.hidden_at is None:
            account.hidden_at = now
    db.commit()


# Esta guarda se comparte con `auto_sync_loop`: los dos caminos se turnan en vez
# de chocar en SQLite. `worker.start_sync_loop` no la usa, pero ya nadie lo arranca.
@app.post("/api/v1/sync")
async def trigger_sync(db: Session = Depends(get_db)):
    """Sincroniza ahora mismo contra el portal (requiere sesión guardada)."""
    global _sync_running
    if _sync_running:
        raise HTTPException(status_code=409, detail="Ya hay una sincronización en curso.")

    cookies = session_store.load()
    if not cookies:
        raise HTTPException(
            status_code=409,
            detail="No hay sesión. Pega la cookie de starlink.com en el panel.",
        )

    client = PortalClient(cookies)
    _sync_running = True
    try:
        stats = await sync_once(client, db)
        # `sync_once` sólo hace upsert: lo borrado en el portal quedaba para siempre.
        # Se compara contra la lista del portal y se oculta (nunca se borra).
        try:
            live = {a["account_number"] for a in await client.accounts()}
            if len(live) >= stats["accounts"]:  # <: lista incompleta, no ocultar nada
                _reconcile_accounts(db, live)
        except Exception as exc:  # noqa: BLE001 - reconciliar no debe tirar el sync
            db.rollback()  # deja la sesión usable si falló el commit
            logger.warning("no se pudo reconciliar cuentas: %s", exc)
    except SessionExpired as exc:
        # Cookie guardada pero vencida: que el panel pida pegar una nueva, no un 500.
        raise HTTPException(
            status_code=409,
            detail="Sesión de Starlink vencida. Vuelve a pegar la cookie.",
        ) from exc
    except OperationalError as exc:
        # El loop de worker.py también escribe (arranca con un sync al iniciar):
        # si se cruzan, SQLite espera busy_timeout y falla. Reintentar alcanza.
        if "database is locked" not in str(exc):
            raise
        raise HTTPException(
            status_code=409,
            detail="Hay otra sincronización en curso. Espera un minuto y reintenta.",
        ) from exc
    finally:
        _sync_running = False
        await client.aclose()

    _save_sync_state(db, stats)
    return stats


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=True)
