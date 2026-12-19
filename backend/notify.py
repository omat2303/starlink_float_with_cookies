"""Avisos por WhatsApp para el dueño: cortes próximos, suspensiones y reporte semanal.

Un solo camino de envío: si ``WA_URL`` está vacío el mensaje se escribe en
``<data_dir>/whatsapp-out.log`` (desarrollo en la laptop, sin Docker ni número);
si está definido se publica en el grupo vía WAHA. El HTTP va antes de escribir
la fila de dedupe: si falla, no se marca y el siguiente sync reintenta.
"""
import logging
import os
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy.orm import Session

from database import data_dir
from models import Account, AlertSent, Antenna, SyncState

logger = logging.getLogger(__name__)

CUTOFF_HOURS = 72
STALE_HOURS = 3
QUIET_START, QUIET_END = 8, 22
DEFAULT_GROUP = "Avisos Starlink"

CUTOFF_KIND = "cutoff"
SUSPEND_KIND = "suspended"
WEEKLY_KIND = "weekly"

_GROUP_CACHE: dict[str, str] = {}


def report_tz() -> ZoneInfo:
    name = os.getenv("REPORT_TZ", "").strip() or "America/Santiago"
    try:
        return ZoneInfo(name)
    except Exception:
        logger.warning("REPORT_TZ inválida (%s); uso America/Santiago", name)
        return ZoneInfo("America/Santiago")


def _now_utc_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# --- envío ---------------------------------------------------------------


def _log_only(text: str) -> None:
    path = data_dir() / "whatsapp-out.log"
    try:
        with path.open("a", encoding="utf-8") as fh:
            fh.write(f"\n=== {_now_utc_naive().isoformat()}Z ===\n{text}\n")
        logger.info("WhatsApp (modo log): mensaje escrito en %s", path)
    except OSError:
        logger.exception("WhatsApp (modo log): no se pudo escribir %s", path)
        logger.info("WhatsApp (modo log):\n%s", text)


async def _resolve_chat(client: httpx.AsyncClient, base: str, key: str, session: str) -> str:
    chat = os.getenv("WA_CHAT", "").strip()
    if chat:
        return chat
    cached = _GROUP_CACHE.get(session)
    if cached:
        return cached
    group_name = os.getenv("WA_GROUP", "").strip() or DEFAULT_GROUP
    resp = await client.get(
        f"{base}/api/{session}/groups",
        params={"limit": 100},
        headers={"X-Api-Key": key},
    )
    resp.raise_for_status()
    groups = resp.json()
    for g in groups:
        name = (g.get("name") or g.get("subject") or "").strip()
        if name == group_name:
            _GROUP_CACHE[session] = g["id"]
            return g["id"]
    names = ", ".join(sorted((g.get("name") or g.get("subject") or "?") for g in groups))[:300]
    raise RuntimeError(
        f"No encontré el grupo '{group_name}' en WhatsApp. Grupos disponibles: {names}"
    )


async def send_whatsapp(text: str) -> None:
    """Publica el texto en el grupo. Sin WA_URL: modo log, sin HTTP."""
    base = os.getenv("WA_URL", "").strip().rstrip("/")
    if not base:
        _log_only(text)
        return
    key = os.getenv("WA_KEY", "").strip()
    session = os.getenv("WA_SESSION", "").strip() or "default"
    headers = {"X-Api-Key": key}
    async with httpx.AsyncClient(timeout=20) as client:
        try:
            chat = await _resolve_chat(client, base, key, session)
            resp = await client.post(
                f"{base}/api/sendText",
                headers=headers,
                json={"session": session, "chatId": chat, "text": text},
            )
            if resp.status_code >= 400:
                _GROUP_CACHE.pop(session, None)  # el id pudo quedar viejo
                resp.raise_for_status()
        except Exception:
            _GROUP_CACHE.pop(session, None)
            raise
    logger.info("WhatsApp: mensaje enviado a %s", chat)


# --- corte próximo -------------------------------------------------------


def cutoff_accounts(db: Session, now: datetime) -> list[Account]:
    limit = now + timedelta(hours=CUTOFF_HOURS)
    out: list[Account] = []
    for a in db.query(Account).filter(Account.hidden_at.is_(None)).all():
        if a.next_due_date is None:
            continue
        due = a.next_due_date.replace(tzinfo=None)
        if now <= due <= limit:
            out.append(a)
    return sorted(out, key=lambda a: a.next_due_date.replace(tzinfo=None))


def _balance_ok(a: Account, now: datetime) -> bool:
    if a.balance_due is None or a.balance_error is not None or a.balance_synced_at is None:
        return False
    synced = a.balance_synced_at.replace(tzinfo=None)
    return now - synced <= timedelta(hours=STALE_HOURS)


def _balance_text(a: Account, now: datetime) -> str:
    if not _balance_ok(a, now):
        return "saldo sin confirmar"
    if a.balance_due == 0:
        return "sin saldo pendiente"
    return f"debe {(a.currency_code or 'USD')} {a.balance_due:,.2f}"


def format_cutoffs(accounts: list[Account], now: datetime) -> str:
    lines = ["⏰ Se va a vencer (menos de 72 h)", ""]
    for a in accounts:
        due = a.next_due_date.replace(tzinfo=None)
        days = (due.date() - now.date()).days
        when = "hoy" if days <= 0 else "mañana" if days == 1 else f"en {days} días"
        lines.append(f"• {a.client_name} — {a.account_number}")
        lines.append(f"  vence {when} ({due:%d/%m}) · {_balance_text(a, now)}")
    return "\n".join(lines)


def format_suspensions(accounts: list[Account], now: datetime) -> str:
    lines = [f"⚠️ Se suspendieron {len(accounts)}:", ""]
    for a in accounts:
        lines.append(f"• {a.client_name} — {a.account_number} · {_balance_text(a, now)}")
    return "\n".join(lines)


def in_quiet_hours(now_local: datetime) -> bool:
    return not (QUIET_START <= now_local.hour < QUIET_END)


def _cutoff_key(a: Account) -> str:
    return f"{a.account_number}|{a.next_due_date.replace(tzinfo=None):%Y-%m-%d}"


def _suspend_key(a: Account) -> str:
    return f"{a.account_number}|{a.suspended_at.replace(tzinfo=None):%Y-%m-%d}"


async def process_alerts(db: Session) -> None:
    """Envía cortes próximos y suspensiones nuevas, una vez por evento."""
    now = _now_utc_naive()
    local = now.replace(tzinfo=timezone.utc).astimezone(report_tz())
    if in_quiet_hours(local):
        return

    def already(kind: str, key: str) -> bool:
        return (
            db.query(AlertSent)
            .filter(AlertSent.kind == kind, AlertSent.key == key)
            .first()
            is not None
        )

    cut = [a for a in cutoff_accounts(db, now) if not already(CUTOFF_KIND, _cutoff_key(a))]
    if cut:
        try:
            await send_whatsapp(format_cutoffs(cut, now))
        except Exception:  # noqa: BLE001 - se reintenta en el próximo sync
            logger.exception("aviso de corte no enviado")
        else:
            for a in cut:
                db.add(AlertSent(kind=CUTOFF_KIND, key=_cutoff_key(a)))
            db.commit()

    suspended = [
        a
        for a in db.query(Account)
        .filter(Account.suspended_at.isnot(None), Account.hidden_at.is_(None))
        .all()
        if not already(SUSPEND_KIND, _suspend_key(a))
    ]
    if suspended:
        try:
            await send_whatsapp(format_suspensions(suspended, now))
        except Exception:  # noqa: BLE001
            logger.exception("aviso de suspensión no enviado")
        else:
            for a in suspended:
                db.add(AlertSent(kind=SUSPEND_KIND, key=_suspend_key(a)))
            db.commit()


# --- reporte semanal -----------------------------------------------------


def weekly_key(now_local: datetime) -> str:
    iso = now_local.isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


def _last_backup() -> str:
    folder = data_dir() / "backups"
    files = sorted(folder.glob("starpanel-*.db")) if folder.exists() else []
    return files[-1].name.replace("starpanel-", "").replace(".db", "") if files else "sin backup"


def weekly_text(db: Session, now_local: datetime) -> str:
    # main importa notify: el import diferido rompe el ciclo.
    from main import _balance_is_stale, _is_ve_usd

    now = _now_utc_naive()
    accounts = db.query(Account).filter(Account.hidden_at.is_(None)).all()
    deben = [a for a in accounts if _is_ve_usd(a) and a.balance_due is not None and a.balance_due > 0]
    total = sum(a.balance_due for a in deben)
    cortes = [
        a
        for a in accounts
        if a.next_due_date is not None
        and now <= a.next_due_date.replace(tzinfo=None) <= now + timedelta(days=7)
    ]
    state = db.query(SyncState).first()
    last = state.last_sync.replace(tzinfo=None) if state and state.last_sync else None
    last_txt = (
        last.replace(tzinfo=timezone.utc).astimezone(report_tz()).strftime("%d/%m %H:%M")
        if last
        else "nunca"
    )
    lines = [
        "📊 StarPanel — resumen semanal",
        "",
        f"Clientes: {len({a.client_name for a in accounts})} "
        f"({len(accounts)} cuentas, "
        f"{db.query(Antenna).join(Account).filter(Account.hidden_at.is_(None)).count()} antenas)",
        f"Deben: {len(deben)} · US$ {total:,.2f}",
        f"Cortes próximos 7 días: {len(cortes)}",
        f"Suspendidas: {sum(1 for a in accounts if a.is_billing_suspended)}",
        f"Revisar saldo: "
        f"{sum(1 for a in accounts if _is_ve_usd(a) and (a.balance_due is None or a.balance_error is not None or _balance_is_stale(a.balance_synced_at, now)))}",
        f"Último sync: {last_txt}",
        f"Backup: {_last_backup()}",
    ]
    return "\n".join(lines)


async def maybe_send_weekly(db: Session, now_local: datetime | None = None) -> bool:
    """Manda el resumen si ya pasó el lunes 08:00 de esta semana y no se ha enviado."""
    now_local = now_local or datetime.now(report_tz())
    monday = (now_local - timedelta(days=now_local.weekday())).replace(
        hour=8, minute=0, second=0, microsecond=0
    )
    if now_local < monday:
        return False
    key = weekly_key(now_local)
    if db.query(AlertSent).filter(AlertSent.kind == WEEKLY_KIND, AlertSent.key == key).first():
        return False
    await send_whatsapp(weekly_text(db, now_local))
    db.add(AlertSent(kind=WEEKLY_KIND, key=key))
    db.commit()
    return True
