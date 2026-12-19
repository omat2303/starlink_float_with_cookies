"""Sincronización periódica del portal Starlink hacia la base de datos.

``sync_once`` recibe el cliente y la sesión de DB inyectados para poder testearlo
sin red. ``start_sync_loop`` corre cada 2 h; un fallo de red no mata el loop.
"""
import asyncio
import json
import logging
from datetime import datetime, timezone

from sqlalchemy.orm import Session

import session_store
from database import SessionLocal
from kit_models import kit_model
from models import Account, Antenna, ClientAlias
from notify import process_alerts
from portal_client import PortalClient

logger = logging.getLogger(__name__)

SYNC_INTERVAL_SECONDS = 7200  # 2 h

_UNKNOWN_USAGE = {"unknown": True, "cycle_gb": None, "limit_gb": None, "total_gb": None}


def _parse_dt(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def client_name_for(account_name: str, alias: ClientAlias | None) -> str:
    """Nombre del cliente: el alias manual manda sobre el nombre de la cuenta."""
    return alias.client_name if alias else account_name


async def sync_once(client, db: Session) -> dict:
    """Un ciclo: lee todas las cuentas del portal y hace upsert en la DB."""
    stats = {"accounts": 0, "antennas": 0, "errors": 0}
    # Pagos individuales con el mismo vencimiento son válidos; un lote de ceros
    # con el mismo vencimiento es el portal devolviendo vacío (sync parcial).
    ceros_en_lote: list[tuple[Account, float, datetime | None]] = []

    for acc_data in await client.accounts():
        reset = getattr(client, "reset", None)
        if reset is not None:
            await reset()  # jar limpio: el scope de la cuenta no se arrastra
        number = acc_data["account_number"]
        alias = db.query(ClientAlias).filter(ClientAlias.account_number == number).first()
        account = db.query(Account).filter(Account.account_number == number).first()
        existing = account is not None
        if account is None:
            account = Account(account_number=number)
            db.add(account)

        old_balance = account.balance_due
        old_due = account.next_due_date
        old_synced = account.balance_synced_at
        was_suspended = bool(account.is_billing_suspended)

        account.account_name = acc_data.get("account_name") or number
        account.client_name = client_name_for(account.account_name, alias)
        account.region_code = acc_data.get("region")
        account.currency_code = acc_data.get("currency")
        account.is_billing_suspended = bool(acc_data.get("is_billing_suspended"))
        # Solo la transición observada False->True de una cuenta ya conocida avisa:
        # así no se alerta de las 12 que ya estaban suspendidas al desplegar.
        if existing:
            if account.is_billing_suspended and not was_suspended:
                account.suspended_at = datetime.now(timezone.utc).replace(tzinfo=None)
            elif not account.is_billing_suspended:
                account.suspended_at = None
        account.next_due_date = _parse_dt(acc_data.get("next_due_date"))
        account.status = acc_data.get("status") or "active"
        db.flush()
        had_antennas = (
            db.query(Antenna).filter(Antenna.account_id == account.id).count() > 0
        )
        stats["accounts"] += 1

        try:
            lines = await client.service_lines(number)
        except Exception as exc:  # noqa: BLE001 - una cuenta mala no debe parar el sync
            logger.warning("service-lines %s falló: %s", number, exc)
            stats["errors"] += 1
            lines = []

        # Un service-lines vacío en una cuenta que ya tenía antenas es un sync
        # parcial (la cookie no quedó scopeada), no una baja real: no se toca el saldo.
        if not lines and had_antennas:
            account.balance_error = "service-lines vacío (posible sync parcial)"
            stats["errors"] += 1
            db.commit()
            continue

        try:
            balance = await client.balance(number)
            new_balance = balance[0] if balance else None
            same_due = (
                old_due is not None
                and account.next_due_date is not None
                and old_due.replace(tzinfo=None) == account.next_due_date.replace(tzinfo=None)
            )
            if new_balance is None:
                account.balance_due = old_balance
                account.balance_error = "sin datos de saldo"
                stats["errors"] += 1
            elif (
                new_balance == 0
                and bool(account.is_billing_suspended)
                and old_balance is not None
                and old_balance > 0
            ):
                # Suspendida por pago y saldo 0 es contradictorio: no se pisa.
                account.balance_due = old_balance
                account.balance_error = "saldo 0 en cuenta suspendida"
                stats["errors"] += 1
            else:
                account.balance_due = new_balance
                account.balance_synced_at = datetime.now(timezone.utc)
                account.balance_error = None
                if (
                    new_balance == 0
                    and old_balance is not None
                    and old_balance > 0
                    and same_due
                ):
                    ceros_en_lote.append((account, old_balance, old_synced))
        except Exception as exc:  # noqa: BLE001
            logger.warning("saldo %s falló: %s", number, exc)
            account.balance_due = old_balance
            account.balance_error = str(exc)[:200]
            stats["errors"] += 1

        for line in lines:
            try:
                usage = await client.usage(number, line["service_line_number"])
            except Exception as exc:  # noqa: BLE001
                logger.warning("consumo %s/%s falló: %s", number, line["service_line_number"], exc)
                usage = _UNKNOWN_USAGE
            if usage.get("unknown"):
                stats["errors"] += 1

            for terminal in line.get("terminals") or []:
                kit = terminal["kit_number"]
                antenna = db.query(Antenna).filter(Antenna.kit_number == kit).first()
                if antenna is None:
                    antenna = Antenna(kit_number=kit)
                    db.add(antenna)

                antenna.account_id = account.id
                antenna.service_line_number = line["service_line_number"]
                antenna.user_terminal_id = terminal.get("user_terminal_id")
                antenna.nickname = line.get("nickname")
                antenna.model = kit_model(kit)
                antenna.plan = line.get("plan")
                antenna.active = bool(terminal.get("active"))
                antenna.is_suspended = bool(line.get("is_suspended"))
                antenna.is_standby = bool(line.get("is_standby")) if line.get("is_standby") is not None else None
                try:
                    st = line.get("subscription_status")
                    antenna.subscription_status = int(st) if st is not None else None
                except Exception:
                    antenna.subscription_status = None
                # Activación real: el ``activeFrom`` del primer ciclo con consumo
                # (el portal no la expone en otro campo). Fallback: primer ciclo,
                # luego startDate. Nos quedamos con la más antigua.
                cycles = usage.get("cycles") or []
                actives = [c["active_from"] for c in cycles if c.get("active_from")]
                if actives:
                    first_used = _parse_dt(min(actives))
                else:
                    first_used = _parse_dt(
                        min((c["start"] for c in cycles if c.get("start")), default=None)
                    )
                stamps = [d for d in (first_used, _parse_dt(line.get("activation_date"))) if d]
                antenna.activation_date = (
                    min(stamps, key=lambda d: d.replace(tzinfo=None)) if stamps else None
                )
                antenna.cycles_json = json.dumps(cycles, ensure_ascii=False)
                antenna.data_cycle_gb = usage.get("cycle_gb")
                antenna.data_limit_gb = usage.get("limit_gb")
                antenna.data_total_gb = usage.get("total_gb")
                antenna.address = line.get("address")
                antenna.latitude = line.get("latitude")
                antenna.longitude = line.get("longitude")
                antenna.last_connected = _parse_dt(terminal.get("last_connected"))
                antenna.is_offline = terminal.get("is_offline")
                antenna.network_status = line.get("network_status")
                antenna.last_disconnected = _parse_dt(terminal.get("last_disconnected"))
                stats["antennas"] += 1

        # Commit por cuenta: sin esto el sync mantiene el lock de SQLite minutos y
        # bloquea cualquier edición (nombre propio, gestión) desde el panel.
        db.commit()
        await asyncio.sleep(0.6)  # pausa: el portal corta si se piden 69 seguidas

    db.commit()  # por si la última cuenta salteó el commit (fallo de service-lines)

    # Un lote grande de ceros con el mismo vencimiento es un sync parcial: se
    # revierte a la deuda conocida y queda en Revisar. Un pago individual (1-4)
    # se acepta.
    if len(ceros_en_lote) >= 5:
        for account, old_balance, old_synced in ceros_en_lote:
            account.balance_due = old_balance
            account.balance_synced_at = old_synced
            account.balance_error = "saldo 0 en lote (posible sync parcial)"
            stats["errors"] += 1
        db.commit()

    try:
        await process_alerts(db)
    except Exception:  # noqa: BLE001 - WhatsApp nunca debe tumbar un sync
        logger.exception("avisos tras el sync fallaron")

    return stats


CONNECTION_ONLINE_MINUTES = 15
CONNECTION_OFFLINE_MINUTES = 60


async def refresh_connection(client, db: Session) -> dict:
    """Lee la telemetría de cada cuenta y marca la última vez que el equipo reportó."""
    stats = {
        "accounts": 0,
        "antennas": 0,
        "online": 0,
        "offline": 0,
        "unknown": 0,
        "errors": 0,
    }
    now = datetime.now(timezone.utc)
    for account in db.query(Account).filter(Account.hidden_at.is_(None)).all():
        reset = getattr(client, "reset", None)
        if reset is not None:
            await reset()
        try:
            seen = await client.telemetry(account.account_number)
        except Exception as exc:  # noqa: BLE001 - una cuenta mala no para el resto
            logger.warning("telemetría %s falló: %s", account.account_number, exc)
            stats["errors"] += 1
            continue

        for antenna in account.antennas:
            uid = antenna.user_terminal_id
            ts = seen.get(uid) if uid else None
            antenna.last_telemetry_at = ts
            stats["antennas"] += 1
            if ts is None:
                stats["unknown"] += 1
                continue
            minutes = (now - ts).total_seconds() / 60
            if minutes <= CONNECTION_ONLINE_MINUTES:
                stats["online"] += 1
            elif minutes >= CONNECTION_OFFLINE_MINUTES:
                stats["offline"] += 1
            else:
                stats["unknown"] += 1
        db.commit()
        stats["accounts"] += 1
        await asyncio.sleep(1.0)  # pausa: el portal corta si se piden 69 seguidas
    return stats


async def start_sync_loop() -> None:
    """Sincroniza cada ``SYNC_INTERVAL_SECONDS`` hasta que el proceso pare."""
    while True:
        db = SessionLocal()
        try:
            cookies = session_store.load()
            if cookies:
                client = PortalClient(cookies)
                try:
                    logger.info("sync: %s", await sync_once(client, db))
                finally:
                    await client.aclose()
            else:
                logger.info("sync: sin sesión guardada")
        except Exception:  # noqa: BLE001 - el loop nunca debe morir
            logger.exception("sync falló")
        finally:
            db.close()
        await asyncio.sleep(SYNC_INTERVAL_SECONDS)
