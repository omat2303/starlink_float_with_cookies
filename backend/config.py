"""Configuración por entorno.

En producción el backend NO arranca si falta un secreto: preferimos un fallo
ruidoso al arrancar que un panel abierto por olvidar una variable.
"""
import logging
import os

logger = logging.getLogger(__name__)

REQUIRED_IN_PROD = ("PANEL_PASSWORD_HASH", "PANEL_SESSION_SECRET", "INGEST_TOKEN")


def is_prod() -> bool:
    return os.getenv("APP_ENV", "dev").lower() == "production"


def auth_disabled() -> bool:
    """Lee el env en cada llamada: no cachear, o el guard de prod se queda obsoleto."""
    return os.getenv("PANEL_AUTH_DISABLED", "false").lower() == "true"


def _check_whatsapp() -> None:
    """Misconfiguración de WA mata el arranque; WA_URL vacío solo avisa."""
    from zoneinfo import ZoneInfo

    try:
        ZoneInfo(os.getenv("REPORT_TZ", "").strip() or "America/Santiago")
    except Exception:
        raise RuntimeError("REPORT_TZ no es una zona horaria válida (ej. America/Santiago)")

    wa_url = os.getenv("WA_URL", "").strip()
    if not wa_url:
        logger.warning(
            "WA_URL vacío: los avisos de WhatsApp solo se escriben a whatsapp-out.log"
        )
        return
    if not os.getenv("WA_KEY", "").strip():
        raise RuntimeError("WA_URL está definido pero falta WA_KEY")
    if not os.getenv("WA_CHAT", "").strip() and not os.getenv("WA_GROUP", "").strip():
        raise RuntimeError("WA_URL está definido pero falta WA_CHAT o WA_GROUP")


def startup_check() -> None:
    if not is_prod():
        return
    if auth_disabled():
        raise RuntimeError("PANEL_AUTH_DISABLED cannot be enabled in production")
    missing = [name for name in REQUIRED_IN_PROD if not os.getenv(name)]
    if missing:
        raise RuntimeError(
            "Faltan variables obligatorias en producción: " + ", ".join(missing)
        )
    # Compose interpola `$` dentro del .env: un hash sin escapar llega truncado y
    # el panel rechaza la contraseña correcta para siempre. Mejor no arrancar.
    parts = os.getenv("PANEL_PASSWORD_HASH", "").split("$")
    if len(parts) != 3 or parts[0] != "scrypt" or not parts[1] or not parts[2]:
        raise RuntimeError(
            "PANEL_PASSWORD_HASH no tiene formato scrypt$<salt>$<hash>: en el .env "
            "de Docker cada '$' debe ir como '$$' (genera el valor con make_secrets.py)"
        )
    _check_whatsapp()
    logger.info("Configuración de producción validada")
