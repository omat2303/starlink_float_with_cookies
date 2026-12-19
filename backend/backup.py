"""Copia diaria de la base SQLite al volumen de datos.

Usa la API de backup en línea de sqlite3 (no un copy: con WAL y escrituras del
sync una copia de archivo puede salir corrupta). Límite conocido: el backup vive
en el mismo disco que la base; protege de un borrado o de datos dañados, no de
que muera el disco.
"""
import asyncio
import logging
import os
import sqlite3
from datetime import datetime
from pathlib import Path

from database import data_dir, engine
from notify import report_tz

logger = logging.getLogger(__name__)

KEEP_DEFAULT = 14


def backup_dir() -> Path:
    return data_dir() / "backups"


def _prune(keep: int) -> None:
    files = sorted(backup_dir().glob("starpanel-*.db"))
    for old in files[:-keep] if keep > 0 else files:
        old.unlink(missing_ok=True)


def run_backup(now_local: datetime | None = None, keep: int | None = None) -> Path | None:
    """Crea la copia del día si no existe. Devuelve la ruta o None si no aplica."""
    db_path = engine.url.database
    if engine.url.get_backend_name() != "sqlite" or not db_path or db_path == ":memory:":
        return None
    src_path = Path(db_path)
    if not src_path.exists():
        return None

    now_local = now_local or datetime.now(report_tz())
    keep = KEEP_DEFAULT if keep is None else keep
    if keep == KEEP_DEFAULT:
        try:
            keep = int(os.getenv("BACKUP_KEEP", KEEP_DEFAULT))
        except ValueError:
            keep = KEEP_DEFAULT

    target = backup_dir() / f"starpanel-{now_local:%Y-%m-%d}.db"
    if target.exists():
        return target

    backup_dir().mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    tmp.unlink(missing_ok=True)
    src = sqlite3.connect(src_path)
    dst = sqlite3.connect(tmp)
    try:
        src.backup(dst)
        check = dst.execute("PRAGMA quick_check").fetchone()[0]
    finally:
        dst.close()
        src.close()
    if check != "ok":
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"backup corrupto: quick_check={check}")
    tmp.replace(target)
    _prune(keep)
    logger.info("backup: %s (%d KB)", target.name, target.stat().st_size // 1024)
    return target


async def backup_loop() -> None:
    """Al arrancar y cada hora: run_backup no hace nada si la copia del día ya existe."""
    while True:
        try:
            await asyncio.to_thread(run_backup)
        except Exception:  # noqa: BLE001 - el loop nunca debe morir
            logger.exception("backup diario falló")
        await asyncio.sleep(3600)
