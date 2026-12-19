import pytest

import config
import panel_auth

GOOD = panel_auth.hash_password("s3creta")


@pytest.fixture
def prod(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("PANEL_SESSION_SECRET", "k" * 32)
    monkeypatch.setenv("INGEST_TOKEN", "t" * 32)
    monkeypatch.setenv("PANEL_PASSWORD_HASH", GOOD)
    monkeypatch.delenv("PANEL_AUTH_DISABLED", raising=False)


def test_prod_arranca_con_hash_valido(prod):
    config.startup_check()


@pytest.mark.parametrize(
    "bad",
    [
        GOOD.replace("$", "$$"),  # copiado del .env de Docker sin desescapar
        "scrypt$" + GOOD.split("$")[1],  # truncado en el segundo $ por Compose
        "scrypt$abc$",  # hash vacío
        "basura",
    ],
)
def test_prod_no_arranca_con_hash_malformado(prod, monkeypatch, bad):
    monkeypatch.setenv("PANEL_PASSWORD_HASH", bad)
    with pytest.raises(RuntimeError, match="PANEL_PASSWORD_HASH"):
        config.startup_check()


def test_escapado_de_make_secrets_es_el_que_espera_compose():
    """Compose convierte $$ en $ al leer el .env: el escapado debe volver al original."""
    escapado = GOOD.replace("$", "$$")
    assert escapado.count("$$") == 2
    assert escapado.replace("$$", "$") == GOOD
    assert panel_auth.verify_password("s3creta", escapado) is False  # sin desescapar no vale

def test_prod_wa_url_sin_key_falla(prod, monkeypatch):
    monkeypatch.setenv("WA_URL", "http://waha:3000")
    monkeypatch.delenv("WA_KEY", raising=False)
    with pytest.raises(RuntimeError, match="WA_KEY"):
        config.startup_check()


def test_prod_wa_url_sin_destino_falla(prod, monkeypatch):
    monkeypatch.setenv("WA_URL", "http://waha:3000")
    monkeypatch.setenv("WA_KEY", "k")
    monkeypatch.delenv("WA_CHAT", raising=False)
    monkeypatch.delenv("WA_GROUP", raising=False)
    with pytest.raises(RuntimeError, match="WA_CHAT o WA_GROUP"):
        config.startup_check()


def test_prod_wa_url_vacio_solo_avisa(prod, monkeypatch):
    monkeypatch.delenv("WA_URL", raising=False)
    config.startup_check()


def test_prod_report_tz_invalida_falla(prod, monkeypatch):
    monkeypatch.setenv("REPORT_TZ", "Marte/Olimpo")
    with pytest.raises(RuntimeError, match="REPORT_TZ"):
        config.startup_check()
