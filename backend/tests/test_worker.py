from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import worker
from database import Base
from models import Account, Antenna, ClientAlias


class FakePortal:
    def __init__(self, fail_usage=False, fail_lines=False, fail_balance=False,
                 empty_lines=False, balance=(100.0, "USD")):
        self.fail_usage = fail_usage
        self.fail_lines = fail_lines
        self.fail_balance = fail_balance
        self.empty_lines = empty_lines
        self.balance_value = balance

    async def accounts(self):
        return [dict(account_number="ACC-1", account_name="Juan", status="Active",
                     currency="USD", region="VE", is_billing_suspended=True,
                     next_due_date="2026-11-02T00:00:00Z")]

    async def service_lines(self, acc):
        if self.fail_lines:
            raise RuntimeError("service-lines caído")
        if self.empty_lines:
            return []
        return [dict(service_line_number="SL-1", nickname="Casa", plan="Residencial",
                     is_suspended=False, is_standby=False, address="Caracas",
                     latitude=10.4, longitude=-66.9,
                     activation_date="2026-01-01T00:00:00Z",
                     terminals=[dict(kit_number="KIT4M001", active=True,
                                     last_connected="2026-10-13T10:00:00Z")])]

    async def balance(self, acc):
        if self.fail_balance:
            raise RuntimeError("saldo caído")
        return self.balance_value

    async def usage(self, acc, sl):
        return ({"unknown": True, "cycle_gb": None, "limit_gb": None, "total_gb": None}
                if self.fail_usage
                else {"cycle_gb": 6.0, "limit_gb": 100.0, "total_gb": 42.0,
                      "cycles": [{"start": "2026-10-01", "end": None, "gb": 6.0, "limit_gb": 100.0}]})

    async def aclose(self):
        pass


def make_db():
    eng = create_engine("sqlite://")
    Base.metadata.create_all(eng)
    return sessionmaker(bind=eng)()


async def test_sync_creates_rows():
    db = make_db()
    stats = await worker.sync_once(FakePortal(), db)
    assert stats == {"accounts": 1, "antennas": 1, "errors": 0}
    a = db.query(Account).one()
    assert a.client_name == "Juan" and a.is_billing_suspended is True and a.balance_due == 100.0
    ant = db.query(Antenna).one()
    assert ant.model == "Mini" and ant.data_total_gb == 42.0
    assert ant.activation_date is not None                    # fecha de activación guardada
    assert '"gb": 6.0' in (ant.cycles_json or "")             # historial de ciclos guardado


async def test_sync_twice_updates_not_duplicates():
    db = make_db()
    await worker.sync_once(FakePortal(), db)
    await worker.sync_once(FakePortal(), db)
    assert db.query(Antenna).count() == 1


async def test_sync_preserves_custom_name():
    """El sync no debe pisar el nombre propio puesto a mano (campo paralelo a Starlink)."""
    db = make_db()
    await worker.sync_once(FakePortal(), db)
    db.query(Antenna).one().custom_name = "nodo lagunilla"
    db.commit()
    await worker.sync_once(FakePortal(), db)
    assert db.query(Antenna).one().custom_name == "nodo lagunilla"


async def test_unknown_usage_stored_as_null_and_counted():
    db = make_db()
    stats = await worker.sync_once(FakePortal(fail_usage=True), db)
    assert stats["errors"] == 1
    assert db.query(Antenna).one().data_total_gb is None


async def test_client_alias_overrides_name():
    db = make_db()
    db.add(ClientAlias(account_number="ACC-1", client_name="Cliente Real"))
    db.commit()
    await worker.sync_once(FakePortal(), db)
    assert db.query(Account).one().client_name == "Cliente Real"


class FakePortalLongHistory(FakePortal):
    """startDate = inicio del ciclo actual (nuevo); el historial arranca antes."""

    async def service_lines(self, acc):
        lines = await super().service_lines(acc)
        lines[0]["activation_date"] = "2026-10-01T00:00:00Z"
        return lines

    async def usage(self, acc, sl):
        return {
            "cycle_gb": 6.0, "limit_gb": 100.0, "total_gb": 42.0,
            "cycles": [
                {"start": "2026-03-01T00:00:00+00:00", "end": "2026-04-01T00:00:00+00:00",
                 "gb": 1.0, "limit_gb": 100.0},
                {"start": "2026-10-01T00:00:00+00:00", "end": None, "gb": 6.0, "limit_gb": 100.0},
            ],
        }


async def test_activation_uses_first_consumption_cycle():
    """Sin ``activeFrom``: cae al primer ciclo de consumo, no al ciclo actual."""
    db = make_db()
    await worker.sync_once(FakePortalLongHistory(), db)
    ant = db.query(Antenna).one()
    assert ant.activation_date is not None
    assert (ant.activation_date.year, ant.activation_date.month) == (2026, 3)


class FakePortalLandaeta(FakePortal):
    """Ciclos previos en 0 GB (ruido) y el primero con uso marca la activación."""

    async def service_lines(self, acc):
        lines = await super().service_lines(acc)
        lines[0]["activation_date"] = "2026-09-19T00:00:00Z"  # inicio del ciclo actual
        return lines

    async def usage(self, acc, sl):
        return {
            "cycle_gb": 45.25, "limit_gb": 100.0, "total_gb": 74.12,
            "cycles": [
                {"start": "2026-03-19T00:00:00+00:00", "end": "2026-06-19T00:00:00+00:00",
                 "gb": 0.0, "limit_gb": None, "active_from": None},
                {"start": "2026-06-19T00:00:00+00:00", "end": "2026-07-19T00:00:00+00:00",
                 "gb": 45.25, "limit_gb": None, "active_from": "2026-07-03T00:00:00+00:00"},
                {"start": "2026-07-19T00:00:00+00:00", "end": "2026-08-19T00:00:00+00:00",
                 "gb": 28.87, "limit_gb": None, "active_from": "2026-07-19T00:00:00+00:00"},
            ],
        }


async def test_activation_uses_idle_free_active_from():
    """La activación es el ``activeFrom`` del primer uso real, no el ciclo en 0."""
    db = make_db()
    await worker.sync_once(FakePortalLandaeta(), db)
    ant = db.query(Antenna).one()
    assert ant.activation_date is not None
    assert (ant.activation_date.year, ant.activation_date.month, ant.activation_date.day) == (
        2026, 7, 3,
    )


async def test_balance_se_consulta_aunque_fallen_las_lineas():
    db = make_db()
    stats = await worker.sync_once(
        FakePortal(fail_lines=True, balance=(60.0, "USD")), db
    )
    account = db.query(Account).one()
    assert account.balance_due == 60.0
    assert account.balance_error is None
    assert account.balance_synced_at is not None
    assert stats["errors"] == 1


async def test_balance_fallido_queda_desconocido_y_con_error():
    db = make_db()
    stats = await worker.sync_once(FakePortal(fail_balance=True), db)
    account = db.query(Account).one()
    assert account.balance_due is None
    assert account.balance_error
    assert stats["errors"] == 1


async def test_sync_guarda_estado_de_conexion_del_terminal():
    db = make_db()

    class PortalConConexion(FakePortal):
        async def service_lines(self, acc):
            lines = await super().service_lines(acc)
            lines[0]["network_status"] = 0
            lines[0]["terminals"][0]["is_offline"] = True
            lines[0]["terminals"][0]["last_disconnected"] = "2026-10-13T11:00:00Z"
            return lines

    await worker.sync_once(PortalConConexion(), db)
    ant = db.query(Antenna).one()
    assert ant.is_offline is True
    assert ant.network_status == 0
    assert ant.last_disconnected is not None


class PortalNoSuspendido(FakePortal):
    async def accounts(self):
        rows = await super().accounts()
        rows[0]["is_billing_suspended"] = False
        return rows


async def test_acepta_pago_individual_con_mismo_vencimiento():
    """Un pago suelto puede dar 0 sin mover el vencimiento: se acepta."""
    db = make_db()
    await worker.sync_once(PortalNoSuspendido(), db)
    await worker.sync_once(PortalNoSuspendido(balance=(0.0, "USD")), db)
    account = db.query(Account).one()
    assert account.balance_due == 0.0
    assert account.balance_error is None


async def test_suspendida_con_saldo_cero_no_se_pisa():
    """Suspendida por pago y saldo 0 es contradictorio: se conserva la deuda."""
    db = make_db()
    await worker.sync_once(FakePortal(), db)  # is_billing_suspended=True
    await worker.sync_once(FakePortal(balance=(0.0, "USD")), db)
    account = db.query(Account).one()
    assert account.balance_due == 100.0
    assert "suspendida" in (account.balance_error or "")


class FakePortalMulti(FakePortal):
    def __init__(self, n=6, balance=100.0):
        super().__init__(balance=(balance, "USD"))
        self.n = n

    async def accounts(self):
        return [
            dict(account_number=f"ACC-{i}", account_name=f"C{i}", status="Active",
                 currency="USD", region="VE", is_billing_suspended=False,
                 next_due_date="2026-11-02T00:00:00Z")
            for i in range(self.n)
        ]

    async def service_lines(self, acc):
        return [dict(service_line_number=f"SL-{acc}", nickname=None, plan="Residencial",
                     is_suspended=False, is_standby=False, address=None,
                     latitude=None, longitude=None, activation_date=None,
                     terminals=[dict(kit_number=f"KIT{acc}", active=True,
                                     last_connected=None)])]


async def test_revierte_lote_de_ceros_sospechosos():
    """22 cuentas a 0 de golpe con el mismo vencimiento = sync parcial."""
    db = make_db()
    await worker.sync_once(FakePortalMulti(), db)
    stats = await worker.sync_once(FakePortalMulti(balance=0.0), db)
    assert db.query(Account).filter(Account.balance_due == 100.0).count() == 6
    assert stats["errors"] == 6
    assert all(
        "lote" in (a.balance_error or "") for a in db.query(Account).all()
    )


async def test_actualiza_cero_cuando_el_vencimiento_avanzo():
    """Un pago real mueve el próximo vencimiento: ahí sí se acepta el 0."""
    db = make_db()
    await worker.sync_once(PortalNoSuspendido(), db)

    class PortalPagado(PortalNoSuspendido):
        async def accounts(self):
            rows = await super().accounts()
            rows[0]["next_due_date"] = "2026-12-02T00:00:00Z"
            return rows

    await worker.sync_once(PortalPagado(balance=(0.0, "USD")), db)
    account = db.query(Account).one()
    assert account.balance_due == 0.0
    assert account.balance_error is None


async def test_no_pisa_deuda_si_service_lines_vacio():
    """La cookie sin scopear devuelve service-lines vacío: no se toca el saldo."""
    db = make_db()
    await worker.sync_once(FakePortal(), db)
    stats = await worker.sync_once(FakePortal(empty_lines=True, balance=(0.0, "USD")), db)
    account = db.query(Account).one()
    assert account.balance_due == 100.0
    assert "service-lines" in (account.balance_error or "")
    assert stats["errors"] == 1

async def test_suspension_transition_sets_and_clears_suspended_at(monkeypatch):
    async def noop(db):
        return None

    monkeypatch.setattr(worker, "process_alerts", noop)
    db = make_db()
    # Primera vez que se ve la cuenta y ya viene suspendida: NO se marca.
    await worker.sync_once(FakePortal(), db)
    assert db.query(Account).one().suspended_at is None

    # False -> True en una cuenta conocida: se marca.
    await worker.sync_once(PortalNoSuspendido(), db)
    await worker.sync_once(FakePortal(), db)
    assert db.query(Account).one().suspended_at is not None

    # Se reactiva: se limpia para que una re-suspension vuelva a avisar.
    await worker.sync_once(PortalNoSuspendido(), db)
    assert db.query(Account).one().suspended_at is None


async def test_sync_calls_process_alerts_and_survives_failure(monkeypatch):
    called = []

    async def boom(db):
        called.append(1)
        raise RuntimeError("WAHA caido")

    monkeypatch.setattr(worker, "process_alerts", boom)
    db = make_db()
    stats = await worker.sync_once(FakePortal(), db)
    assert called == [1]
    assert stats["accounts"] == 1
