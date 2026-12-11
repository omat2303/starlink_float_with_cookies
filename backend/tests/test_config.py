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
