import asyncio
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import backup
import database
import notify
from database import Base
from models import Account, AlertSent, Antenna


def make_db():
    eng = create_engine("sqlite://")
    Base.metadata.create_all(eng)
    return sessionmaker(bind=eng)()


def add_account(db, number="A-1", name="Ana", **kw):
    defaults = dict(
        account_number=number,
        account_name=name,
        client_name=name,
        region_code="VE",
        currency_code="USD",
        is_billing_suspended=False,
        status="Active",
        balance_due=45.0,
        balance_synced_at=datetime(2026, 12, 19, 12, 0),
        next_due_date=datetime(2026, 12, 19, 12, 0) + timedelta(hours=24),
    )
    defaults.update(kw)
    a = Account(**defaults)
    db.add(a)
    db.commit()
    return a


# --- persistencia ---------------------------------------------------------


def test_data_dir_follows_sqlite_path(monkeypatch, tmp_path):
    eng = create_engine(f"sqlite:///{(tmp_path / 'app.db').as_posix()}")
    monkeypatch.setattr(database, "engine", eng)
    assert database.data_dir() == tmp_path.resolve()


def test_alert_sent_unique_kind_key():
    from sqlalchemy.exc import IntegrityError

    db = make_db()
    db.add(AlertSent(kind="cutoff", key="A-1|2026-12-20"))
    db.commit()
    db.add(AlertSent(kind="cutoff", key="A-1|2026-12-20"))
    with pytest.raises(IntegrityError):
        db.commit()


# --- corte ----------------------------------------------------------------


def test_cutoff_accounts_selects_within_72h():
    db = make_db()
    now = datetime(2026, 12, 19, 12, 0)
    add_account(db, "A-1", next_due_date=now + timedelta(hours=48))
    add_account(db, "A-2", next_due_date=now + timedelta(days=5))
    add_account(db, "A-3", hidden_at=now, next_due_date=now + timedelta(hours=10))
    add_account(db, "A-4", next_due_date=now - timedelta(hours=1))
    assert [a.account_number for a in notify.cutoff_accounts(db, now)] == ["A-1"]


def test_format_cutoffs_hides_untrusted_balance():
    now = datetime(2026, 12, 19, 12, 0)
    good = Account(account_number="A-1", client_name="Ana", currency_code="USD",
                   balance_due=45.0, balance_synced_at=now,
                   next_due_date=now + timedelta(hours=10))
    err = Account(account_number="A-2", client_name="Luis", currency_code="USD",
                  balance_due=0.0, balance_error="sync parcial", balance_synced_at=now,
                  next_due_date=now + timedelta(hours=10))
    stale = Account(account_number="A-3", client_name="Eva", currency_code="USD",
                    balance_due=10.0, balance_synced_at=now - timedelta(hours=5),
                    next_due_date=now + timedelta(hours=30))
    paid = Account(account_number="A-4", client_name="Sofía", currency_code="USD",
                   balance_due=0.0, balance_synced_at=now,
                   next_due_date=now + timedelta(hours=48))
    text = notify.format_cutoffs([good, err, stale, paid], now)
    assert "debe USD 45.00" in text
    assert "debe USD 0.00" not in text
    assert text.count("saldo sin confirmar") == 2
    assert "sin saldo pendiente" in text


# --- envío y dedupe -------------------------------------------------------


def _fixed_time(monkeypatch, when, tz="America/Santiago"):
    monkeypatch.setenv("REPORT_TZ", tz)
    monkeypatch.setattr(notify, "_now_utc_naive", lambda: when)


def test_process_alerts_sends_cutoff_once(monkeypatch, tmp_path):
    monkeypatch.setattr(notify, "data_dir", lambda: tmp_path)
    monkeypatch.delenv("WA_URL", raising=False)
    _fixed_time(monkeypatch, datetime(2026, 12, 19, 16, 0))
    db = make_db()
    add_account(db, "A-1", balance_synced_at=datetime(2026, 12, 19, 12, 0))
    asyncio.run(notify.process_alerts(db))
    asyncio.run(notify.process_alerts(db))
    log = (tmp_path / "whatsapp-out.log").read_text(encoding="utf-8")
    assert log.count("Se va a vencer") == 1
    assert "Ana" in log
    assert db.query(AlertSent).filter_by(kind="cutoff").count() == 1


def test_process_alerts_suspension_once(monkeypatch, tmp_path):
    monkeypatch.setattr(notify, "data_dir", lambda: tmp_path)
    monkeypatch.delenv("WA_URL", raising=False)
    _fixed_time(monkeypatch, datetime(2026, 12, 19, 16, 0))
    db = make_db()
    add_account(db, "A-1", name="Luis", is_billing_suspended=True,
                suspended_at=datetime(2026, 12, 19, 11, 0))
    asyncio.run(notify.process_alerts(db))
    asyncio.run(notify.process_alerts(db))
    log = (tmp_path / "whatsapp-out.log").read_text(encoding="utf-8")
    assert log.count("Se suspendieron 1") == 1
    assert db.query(AlertSent).filter_by(kind="suspended").count() == 1


def test_quiet_hours_send_and_mark_nothing(monkeypatch, tmp_path):
    monkeypatch.setattr(notify, "data_dir", lambda: tmp_path)
    monkeypatch.delenv("WA_URL", raising=False)
    _fixed_time(monkeypatch, datetime(2026, 12, 19, 6, 0))  # 03:00 en Santiago
    db = make_db()
    add_account(db, "A-1")
    asyncio.run(notify.process_alerts(db))
    assert not (tmp_path / "whatsapp-out.log").exists()
    assert db.query(AlertSent).count() == 0


class _Resp:
    def __init__(self, status=200, data=None):
        self.status_code = status
        self._data = data

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class _FakeClient:
    calls: list = []
    status = 200

    def __init__(self, *a, **kw):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def get(self, url, params=None, headers=None):
        self.calls.append(("get", url, None))
        return _Resp(200, [{"id": "999@g.us", "name": "Avisos Starlink"}])

    async def post(self, url, headers=None, json=None):
        self.calls.append(("post", url, json))
        return _Resp(self.status)


def test_send_whatsapp_uses_waha_group(monkeypatch):
    _FakeClient.calls = []
    _FakeClient.status = 200
    monkeypatch.setattr(notify.httpx, "AsyncClient", _FakeClient)
    monkeypatch.setenv("WA_URL", "http://waha:3000/")
    monkeypatch.setenv("WA_KEY", "k")
    monkeypatch.setenv("WA_GROUP", "Avisos Starlink")
    monkeypatch.delenv("WA_CHAT", raising=False)
    asyncio.run(notify.send_whatsapp("hola"))
    post = [c for c in _FakeClient.calls if c[0] == "post"][0]
    assert post[1] == "http://waha:3000/api/sendText"
    assert post[2] == {"session": "default", "chatId": "999@g.us", "text": "hola"}


def test_send_failure_does_not_mark_sent(monkeypatch, tmp_path):
    _FakeClient.calls = []
    _FakeClient.status = 500
    monkeypatch.setattr(notify.httpx, "AsyncClient", _FakeClient)
    monkeypatch.setattr(notify, "data_dir", lambda: tmp_path)
    monkeypatch.setenv("WA_URL", "http://waha:3000")
    monkeypatch.setenv("WA_KEY", "k")
    monkeypatch.setenv("WA_CHAT", "999@g.us")
    _fixed_time(monkeypatch, datetime(2026, 12, 19, 16, 0))
    db = make_db()
    add_account(db, "A-1")
    asyncio.run(notify.process_alerts(db))
    assert db.query(AlertSent).count() == 0


def test_missing_group_raises_with_available_names(monkeypatch):
    _FakeClient.calls = []
    monkeypatch.setattr(notify.httpx, "AsyncClient", _FakeClient)
    monkeypatch.setenv("WA_URL", "http://waha:3000")
    monkeypatch.setenv("WA_KEY", "k")
    monkeypatch.setenv("WA_GROUP", "Otro Nombre")
    monkeypatch.delenv("WA_CHAT", raising=False)
    with pytest.raises(RuntimeError, match="Avisos Starlink"):
        asyncio.run(notify.send_whatsapp("hola"))


# --- semanal --------------------------------------------------------------


def test_weekly_sends_after_monday_8_and_not_twice(monkeypatch, tmp_path):
    monkeypatch.setattr(notify, "data_dir", lambda: tmp_path)
    monkeypatch.delenv("WA_URL", raising=False)
    db = make_db()
    add_account(db, "A-1")
    tz = ZoneInfo("America/Santiago")
    monday_early = datetime(2026, 12, 21, 7, 0, tzinfo=tz)
    monday_late = datetime(2026, 12, 21, 9, 0, tzinfo=tz)
    assert asyncio.run(notify.maybe_send_weekly(db, monday_early)) is False
    assert asyncio.run(notify.maybe_send_weekly(db, monday_late)) is True
    assert asyncio.run(notify.maybe_send_weekly(db, monday_late)) is False
    tuesday = datetime(2026, 12, 22, 9, 0, tzinfo=tz)
    assert asyncio.run(notify.maybe_send_weekly(db, tuesday)) is False
    log = (tmp_path / "whatsapp-out.log").read_text(encoding="utf-8")
    assert log.count("resumen semanal") == 1
    assert "Clientes: 1" in log


def test_weekly_catchup_on_wednesday(monkeypatch, tmp_path):
    monkeypatch.setattr(notify, "data_dir", lambda: tmp_path)
    monkeypatch.delenv("WA_URL", raising=False)
    db = make_db()
    add_account(db, "A-1")
    tz = ZoneInfo("America/Santiago")
    wednesday = datetime(2026, 12, 23, 15, 0, tzinfo=tz)
    assert asyncio.run(notify.maybe_send_weekly(db, wednesday)) is True
    assert asyncio.run(notify.maybe_send_weekly(db, wednesday)) is False


# --- backup ---------------------------------------------------------------


def _file_engine(monkeypatch, tmp_path):
    path = tmp_path / "app.db"
    eng = create_engine(f"sqlite:///{path.as_posix()}")
    Base.metadata.create_all(eng)
    monkeypatch.setattr(database, "engine", eng)
    monkeypatch.setattr(backup, "engine", eng)
    s = sessionmaker(bind=eng)()
    add_account(s, "A-1")
    s.close()
    return path


def test_run_backup_creates_valid_copy_and_noops_same_day(monkeypatch, tmp_path):
    _file_engine(monkeypatch, tmp_path)
    now_local = datetime(2026, 12, 19, 10, 0, tzinfo=ZoneInfo("America/Santiago"))
    out = backup.run_backup(now_local=now_local, keep=14)
    assert out is not None and out.exists()
    assert out.name == "starpanel-2026-12-19.db"
    conn = sqlite3.connect(out)
    try:
        assert conn.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        assert conn.execute("select count(*) from accounts").fetchone()[0] == 1
    finally:
        conn.close()

    mtime = out.stat().st_mtime_ns
    assert backup.run_backup(now_local=now_local, keep=14) == out
    assert list(out.parent.glob("*.db")) == [out]
    assert out.stat().st_mtime_ns == mtime


def test_run_backup_prunes_old_copies(monkeypatch, tmp_path):
    _file_engine(monkeypatch, tmp_path)
    folder = tmp_path / "backups"
    folder.mkdir()
    for day in range(1, 17):
        (folder / f"starpanel-2026-11-{day:02d}.db").write_bytes(b"x")
    now_local = datetime(2026, 12, 19, 10, 0, tzinfo=ZoneInfo("America/Santiago"))
    backup.run_backup(now_local=now_local, keep=14)
    names = sorted(p.name for p in folder.glob("*.db"))
    assert len(names) == 14
    assert names[-1] == "starpanel-2026-12-19.db"
    assert names[0] == "starpanel-2026-11-04.db"
