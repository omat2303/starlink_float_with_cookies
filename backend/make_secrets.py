"""Genera los secretos del panel.  Uso:  python make_secrets.py 'tu-contraseña'

La contraseña se hashea aquí (y sólo aquí) para que el formato scrypt$...$...
coincida exactamente con el que valida ``panel_auth.verify_password``.

OJO con el hash: Compose interpola los ``$`` dentro de un ``.env``, así que la
copia que va al ``.env`` de Docker lleva cada ``$`` escapado como ``$$``.  Sin
escapar, el valor se corta en el primer ``$`` y el login falla siempre con
"credenciales inválidas".
"""
import secrets
import sys

from panel_auth import hash_password

print("PANEL_SESSION_SECRET=" + secrets.token_urlsafe(48))
print("INGEST_TOKEN=" + secrets.token_urlsafe(32))
if len(sys.argv) > 1:
    hashed = hash_password(sys.argv[1])
    print("# Para el .env de Docker (los $ van escapados):")
    print("PANEL_PASSWORD_HASH=" + hashed.replace("$", "$$"))
    print("# Para local (backend/.env, se lee tal cual, SIN escapar):")
    print("# PANEL_PASSWORD_HASH=" + hashed)
else:
    print("# PANEL_PASSWORD_HASH: pasa la contraseña como argumento para generarlo")
