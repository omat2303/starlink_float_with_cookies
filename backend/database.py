"""Database setup and session management."""
import os
from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker, DeclarativeBase

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./starlink_fleet.db")

# SQLite needs check_same_thread=False for FastAPI's thread pool
connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}

engine = create_engine(DATABASE_URL, connect_args=connect_args, pool_pre_ping=True)


if DATABASE_URL.startswith("sqlite"):

    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_connection, _record):
        """WAL + espera de lock: permite leer mientras el sync escribe y evita 'database is locked'."""
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.close()


SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""
    pass


def get_db():
    """FastAPI dependency that yields a database session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def ensure_schema() -> None:
    """Añade columnas nuevas a tablas ya creadas (SQLite no las agrega con create_all).

    Idempotente: si la columna ya existe, no hace nada.
    """
    from sqlalchemy import inspect, text

    wanted = {
        "accounts": {
            "hidden_at": "DATETIME",
            "balance_synced_at": "DATETIME",
            "balance_error": "VARCHAR(200)",
            "suspended_at": "DATETIME",
        },
        "antennas": {
            "custom_name": "VARCHAR(200)",
            "activation_date": "DATETIME",
            "cycles_json": "VARCHAR",
            "is_offline": "BOOLEAN",
            "network_status": "INTEGER",
            "last_disconnected": "DATETIME",
            "user_terminal_id": "VARCHAR(100)",
            "last_telemetry_at": "DATETIME",
        },
    }
    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())
    with engine.begin() as conn:
        for table, columns in wanted.items():
            if table not in existing_tables:
                continue
            have = {c["name"] for c in inspector.get_columns(table)}
            for name, ddl in columns.items():
                if name not in have:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))


def data_dir() -> Path:
    """Directorio de la base SQLite (en Docker es /data, el volumen)."""
    db = engine.url.database
    if engine.url.get_backend_name() == "sqlite" and db and db != ":memory:":
        return Path(db).resolve().parent
    return Path.cwd()
