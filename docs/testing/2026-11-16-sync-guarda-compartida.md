# 2026-11-16 — *Sincronizar ahora* fallaba al arrancar el backend (y parecía la cookie)

## Síntoma

Al pulsar **Sincronizar ahora**, el overlay de Next mostraba:

```
API Error: {}
    at src/lib/api.ts:102
    at async Object.triggerSync (src/lib/api.ts:140)
    at async syncNow (src/components/SessionBar.tsx:45)
```

El texto `{}` no decía nada, así que la lectura natural fue "la cookie de
Starlink está vencida". No era eso.

## Evidencia

El detalle real sí quedó en el log de desarrollo del frontend:

```
frontend/.next/dev/logs/next-development.log
22:07:45  detail: "Hay otra sincronización en curso. Espera un minuto y reintenta."
```

Ese texto, en `backend/main.py`, **no** lo emite el `SessionExpired` (que dice
"Sesión de Starlink vencida. Vuelve a pegar la cookie."): lo emite el
`OperationalError` con `database is locked`.

Secuencia de ese día:

```
22:06:42  backend arriba (uvicorn nuevo)
22:07:45  el usuario pulsa *Sincronizar ahora* → 409 "database is locked"
```

`GET /api/v1/sync-status` en ese momento devolvía `has_session: true` y un
`POST /api/v1/sync` directo, con el backend en reposo, respondió **200** con
`{"accounts":65,"antennas":77,"errors":0}`. La cookie estaba bien.

## Causa

`auto_sync_loop()` sincroniza **al iniciar** el backend (por eso el sync de
arranque), pero no marcaba ni consultaba `_sync_running`: esa guarda sólo la
usaba `POST /api/v1/sync`. Un sync completo tarda ~90 s, así que durante el
primer minuto y medio de vida del backend el botón entraba en paralelo, las dos
transacciones se cruzaban en SQLite y el botón recibía el 409 de
`database is locked` en vez de un aviso honesto.

El `{}` de la consola es cosmético: el interceptor imprimía
`error.response?.data`, un objeto que el overlay de Next serializa como `{}`.

## Cambios

| Archivo | Cambio |
| --- | --- |
| `backend/main.py` | `_sync_running` sube junto a las constantes y `auto_sync_loop()` la marca mientras sincroniza y la libera en `finally`; si ya hay un sync manual en curso, el loop se omite esa vuelta |
| `backend/tests/test_api.py` | 2 tests: el loop no toca la DB ni libera la guarda ajena cuando hay un sync manual; y la marca mientras corre y la deja en `False` al terminar |
| `frontend/src/lib/api.ts` | el log del interceptor pasa a imprimir `data.detail` (el texto legible) en vez del objeto crudo |

`worker.py` no se tocó. `worker.start_sync_loop()` sigue sin uso y sin guarda,
pero ya nadie lo arranca: el único loop es el de `main.py`.

## Verificación

```
reinicio del backend  → 22:13:40  StarPanel listo
sync de arranque      → 22:15:09  sync automático: {'accounts': 65, 'antennas': 77, 'errors': 0}   (89 s)
POST /sync en esa ventana → 409 {"detail":"Ya hay una sincronización en curso."}
POST /sync terminado el sync → 200 en 92 s, last_sync = 2026-11-17T01:16:44Z
```

- `pytest`: 55 passed, 1 skipped.
- `tsc --noEmit`: sin errores.

## Límite que queda

Mientras hay un sync corriendo (~90 s, cada 2 h y al arrancar), el botón
devuelve 409 *Ya hay una sincronización en curso*. Es honesto y reintentable,
pero si se prefiere que el botón **espere** al sync en curso y devuelva su
resultado, es otro cambio (guardar la `Task` en vuelo y hacer `await` de ella).
No se hizo acá para no cambiar el contrato del endpoint ni el tiempo de
respuesta sin pedirlo.
