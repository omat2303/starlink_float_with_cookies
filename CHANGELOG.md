# Changelog

Formato basado en [Keep a Changelog](https://keepachangelog.com/es-ES/1.1.0/)
y versionado [SemVer](https://semver.org/lang/es/).

Todavía no hay una instancia desplegada: ver [docs/deployment](docs/deployment/README.md).

## [Sin publicar]

### Corregido

- El despliegue Docker **no arrancaba**: `nginx.conf` se monta como `conf.d/default.conf` y las zonas de rate-limit como `conf.d/limits.conf`, y nginx incluye `conf.d/*.conf` en orden alfabético, así que `default.conf` se parseaba antes de que existieran `sp_login`/`sp_api` → `nginx -t` fallaba con *limit_req zone "sp_login" is unknown*. Ahora se monta como `conf.d/00-limits.conf`. En la instalación nativa no pasaba porque ahí el server va en `sites-enabled/`, que nginx incluye después de `conf.d/`.

- *Sincronizar ahora* fallaba con `409 database is locked` (y en el navegador se veía como `API Error: {}`) si se pulsaba en el primer minuto y medio de vida del backend: `auto_sync_loop()` sincroniza al arrancar y no marcaba la guarda `_sync_running`, así que el botón entraba en paralelo. Ahora el loop usa la misma guarda y el botón recibe *Ya hay una sincronización en curso* sólo cuando de verdad hay una. El log del interceptor del frontend imprime el `detail` legible en vez del objeto crudo. Detalle en [docs/testing/2026-11-16-sync-guarda-compartida.md](docs/testing/2026-11-16-sync-guarda-compartida.md).
- El sync automático no actualizaba cada 2 h cuando el primer intento fallaba: dormía 2 h *después de cualquier* intento, así que un DNS caído al despertar la máquina dejaba el panel viejo media mañana. Ahora reintenta a los 5 min. Y cada sync automático escribe `SyncState`, así que *Última sincronización* ya no muestra sólo los syncs manuales. Detalle en [docs/testing/2026-10-31-auto-sync-2h.md](docs/testing/2026-10-31-auto-sync-2h.md).

### Seguridad

- `follow-redirects` (dependencia transitiva de `axios` en el frontend) se sube de 1.16.1 a 1.16.2 por [GHSA-mrwp-f3q8-3g9p](https://github.com/advisories/GHSA-mrwp-f3q8-3g9p): severidad alta, descartaba `sensitiveHeaders` y podía reenviar credenciales en una redirección. Era la causa del job `Frontend` en rojo. Sólo cambia el `package-lock.json`; el `package.json` no declara `follow-redirects`.

### Cambiado

- La URL del panel ya no está escrita en el código de la extensión: se configura en sus **Opciones** (junto al token de ingesta) y Chrome pide el permiso de host al guardar (`optional_host_permissions`). La misma extensión sirve entonces para el panel en `localhost` y para uno desplegado en un servidor, sin editar `manifest.json` por cada instancia (antes había que reemplazar `panel.ejemplo.org` a mano). La ruta de ingesta pasa a ser `<url-del-panel>/api/auth/login`, que reescriben nginx en el servidor y el proxy de Next en local, las dos hacia `/api/v1/auth/login`. Límite: el botón dentro del panel sólo aparece en `localhost` (un content script no puede registrarse para un dominio que se configura después de instalar); en el servidor se usa el icono de la extensión. Versión de la extensión: 1.1.4.
- Next.js 16.4.2 → 16.4.6 (parche dentro de la misma minor: sin cambios de API). `next` sigue fijado con versión exacta para que la instalación sea reproducible.
- El CI del backend ahora prueba Python 3.10 y 3.12: el runbook asume Ubuntu 22.04, que trae 3.10, y antes sólo se validaba 3.12.
- El README tenía **dos** secciones de despliegue (una vieja que sólo apuntaba al runbook nativo y otra nueva al final). Ahora hay una sola, con Docker primero como camino recomendado.
- Las opciones de la extensión ya no mencionan a un operador concreto: explican que el `INGEST_TOKEN` está en el `.env` del panel o que hay que pedírselo a quien lo desplegó. El repo es público y cualquiera puede montar su propia instancia.
- Tildes en los nombres visibles del CI (`Frontend (tipos, build, auditoría)`, `Auditoría de dependencias de producción`), que se leen en la pestaña Actions de GitHub.
- La extensión deduplica las cookies por nombre y se queda con la más reciente, y sólo con las de `starlink.com` (no de subdominios). `parse_cookies` del backend es *last-wins*: una cookie huérfana de una sesión anterior podía tapar la recién iniciada, que era la causa de "toma una cookie vieja y no la nueva sesión". Versión de la extensión: 1.1.3.

### Añadido

- **Fecha de corte** en el panel: se muestra `vencimiento − 1 día` por cuenta (Gómez: vence 23/12 → corte 22/12), con el chip `Corte <72h`, el histograma de los próximos 7 días y la tarjeta `Por cobrar` con totales separados por moneda.
- **Saldo confiable**: cada cuenta guarda `balance_synced_at` y `balance_error`; `Al día` solo se muestra si el saldo se consultó y dio 0. Sin dato, error o más de 3 h pasa a `Revisar` (ámbar). Se suman todos los `balances` que devuelve el portal, no solo el primero. Si un sync devuelve `service-lines` vacío para una cuenta con antenas, si una cuenta suspendida viene con 0, o si **5 o más cuentas** pasan de deuda a 0 de golpe con el mismo vencimiento, **no pisa la deuda**: conserva el último saldo y marca `Revisar` (guarda contra el sync parcial que causaba los falsos "no debe"). Un pago individual sí se acepta.
- **Verificar saldo ahora**: botón por cuenta y `POST /api/v1/accounts/{account_number}/refresh-balance`, que consulta solo esa cuenta en Starlink (~1-2 s) sin esperar el sync completo.
- **Proyección de consumo para itinerantes de 100 GB**: promedio de los últimos 3 ciclos cerrados y ritmo del ciclo actual; muestra `proyecta ~X GB (+Y)` cuando puede pasarse. Los ilimitados y los historiales no comparables (cambio de plan) quedan fuera.
- **Cobranza sólo Venezuela en USD**: el KPI `Por cobrar` suma únicamente cuentas con `region_code = VE` y `currency_code = USD` (US$ 2.750,24 al momento de la medición); el resto de países no entra en los totales ni en los badges de deuda. El panel abre filtrado a `VE`.
- **Conexión real por telemetría**: la columna `Conexión` consulta `/device-data/cache/v1/telemetry` por cuenta: `En línea` si el equipo reportó en los últimos 15 min, `Apagada` si hace más de 60, `Sin dato` si el portal no devolvió. Botón **Actualizar conexión**. `active` deja de mostrarse como "Encendida".
- **Cliente nuevo por cuenta en el sync**: reusar el mismo cliente hacía que el portal devolviera `service-lines` vacío después de la primera cuenta (y con eso saldos en 0). Ahora se resetea el jar por cuenta y se agrega una pausa de 0,6 s (sync) / 1 s (conexión) para no gatillar el rate-limit.
- El buscador del panel también encuentra por **número de cuenta** (p. ej. `ACC-DF`) y por nombre de la cuenta, además de cliente, kit, nombre propio y SL. Antes sólo miraba el cliente y las antenas, así que buscar una cuenta como `ACC-DF-16478556-42761-58` no devolvía nada.
- Filtros por **país** y por **tipo de servicio** en el panel, en dos filas propias que se combinan con las de estado. El país sale de `region_code` (VE, UY, CO, PE, CL, AR) sin lista fija; el tipo sale del `plan` de las antenas: Residencial, Itinerante, Mixto (tiene de las dos y sigue en una sola tarjeta) y En espera / pausadas (plan `Modo de espera`). Ver [docs/testing/2026-10-30-filtros-pais-tipo.md](docs/testing/2026-10-30-filtros-pais-tipo.md).
- Filtros **Deben** y **Al día** en el panel, separados del resto: el primero muestra los clientes con alguna cuenta con `balance_due > 0` y el segundo los que están en 0, sin tocar Todas / Suspendidas / Pausadas / Vencen <72h. En esas dos vistas la lista se ordena por fecha de pago (los del día 4 primero, los sin fecha al final), que es como se cobra. El saldo es por cuenta, no por antena: el cliente entra si **alguna** de sus cuentas debe. Ver [docs/testing/2026-10-30-filtro-deudas.md](docs/testing/2026-10-30-filtro-deudas.md).
- Despliegue Docker/Portainer: compose con Caddy (HTTPS automático) y nginx como puerta ya auditada; volumen para los datos; variables configurables con `SESSION_DIR`; documentación en [docs/deployment/docker.md](docs/deployment/docker.md).
- **Descarga de la extensión** empaquetada en el repo: [`docs/downloads/starpanel-extension-v1.1.4.zip`](docs/downloads/starpanel-extension-v1.1.4.zip) (carpeta `extension/` dentro, lista para *Cargar descomprimida*). Enlazada desde el README, desde [docker.md](docs/deployment/docker.md) y desde el runbook nativo, para instalarla sin clonar el repo entero. El zip se regenera con `Compress-Archive -Path extension/* -DestinationPath docs/downloads/starpanel-extension-v1.1.4.zip` cada vez que cambie la extensión.
- Si la extensión no tiene token guardado ya no manda una petición inútil que acaba en 401: el icono avisa directamente *Falta el token de ingesta: abre las Opciones de la extensión y pégalo*.
- `POST /api/v1/auth/login` rechaza cookies cuyo valor esté vacío (p. ej. un `x=` de prueba): antes ese dict casi vacío pisaba la sesión real guardada y el panel se quedaba con datos viejos hasta volver a enviar la cookie.
- [docs/DEPENDENCIAS.md](docs/DEPENDENCIAS.md): revisión de los 12 PRs de Dependabot con veredicto, motivo y orden de merge (incluye cerrar `mcp` 2.x y `tailwindcss` 4).

### Corregido

- El panel mostraba "Falló la sincronización" a los 30 s aunque el backend siguiera sincronizando: el proxy de `next dev` corta a los 30 s por defecto y un sync completo tarda 60-90 s. Se subió `experimental.proxyTimeout` a 900 s en `frontend/next.config.js` (en Docker no aplicaba: nginx habla directo con el backend, con `proxy_read_timeout 900s`). Verificado de punta a punta: `POST /api/sync` por `:3000` responde 200 en 84 s.
- Dos syncs simultáneos (doble clic, o reintento mientras el anterior seguía corriendo) devolvían 500 por `database is locked`. Ahora `POST /api/v1/sync` rechaza el segundo con 409 *Ya hay una sincronización en curso*, y si el cruce es con el loop de `worker.py` (que sincroniza al arrancar y cada 2 h) también responde 409 en vez de 500.
- *Última sincronización* se mostraba 3 h en el futuro: SQLite guarda UTC sin zona y el navegador lo interpretaba como hora local. `sync-status` ahora marca el valor como UTC (`Z`) y el panel lo convierte a la hora del equipo. Detalle en [docs/testing/2026-10-20-fix-sync-30s.md](docs/testing/2026-10-20-fix-sync-30s.md).
- Las cuentas borradas en Starlink seguían apareciendo para siempre: el sync sólo hace *upsert* y el panel lista toda la tabla (57 filas contra 49 que devolvía el portal). Ahora, al sincronizar a mano, se comparan contra la lista del portal y las que ya no están se **ocultan** (`hidden_at`), no se borran: si reaparecen, vuelven. `/clientes` y `/resumen` filtran las ocultas. Detalle en [docs/testing/2026-10-20-cuentas-fantasma.md](docs/testing/2026-10-20-cuentas-fantasma.md).
- La extensión de Chrome mandaba la cookie a `https://panel.ejemplo.org` (el dominio de ejemplo del repo) y no declaraba permiso para el backend local, así que la cookie nunca llegaba al panel en `localhost`. Ahora apunta a `http://localhost:8000/api/v1/auth/login`, declara ese host, y su botón aparece también en el panel (`localhost:3000`). `StarPanel.bat` carga `backend/.env` (`--env-file`) para que el `INGEST_TOKEN` sea determinista y coincida con el que se pega en las opciones.
- La extensión fallaba sin decir por qué: si la petición no llegaba (backend caído, permiso ausente) la promesa se rompía en silencio, y el badge rojo `!` no daba el motivo. Ahora todo error se reporta, el tooltip del icono dice la causa, y un `HTTP 401` avisa explícitamente que hay que revisar el token de ingesta en las Opciones.
- La última sección del README tenía dos caracteres rotos (`producci?n`, `autom?tico`): se había escrito con una redirección de PowerShell que pierde la codificación. Todo el README vuelve a estar en UTF-8 válido.
- `requirements.txt` no acotaba `mcp`: una instalación limpia resolvía **2.x**, que eliminó `FastMCP` (`mcp.server.fastmcp` ahora lanza `ModuleNotFoundError`), y dejaba el servidor MCP opcional roto sin aviso. Ahora el rango es `mcp>=1.9.4,<2`, Dependabot ignora ese major, y `tests/test_mcp_server.py` importa el servidor y verifica sus tres herramientas (se saltea si `mcp` no está instalado).
- `requirements.txt` tampoco acotaba `sqlalchemy`: la línea 2.1 exige Python ≥3.11 y el CI y el runbook mantienen 3.10 (Ubuntu 22.04), así que el PR de Dependabot rompía el check de 3.10. Ahora el rango es `sqlalchemy>=2.0.0,<2.1`.

- El runbook copiaba el conf final de nginx antes de emitir el certificado, y `nginx -t` fallaba porque `fullchain.pem` todavía no existía (callejón sin salida en el paso 5). Ahora primero se emite con un `server` mínimo por HTTP y después se instala el conf del repo.
- El runbook hacía `chown` antes de copiar el repo: si clonabas como root, `npm ci` fallaba por permisos. El `chown` va después de copiar.
- La verificación final usaba `findstr`, que es de Windows, en una guía para Ubuntu. Ahora usa `grep -Ei`.

## [0.1.0] - 2026-10-16

Primera versión usable del panel.

### Añadido

- Panel web de gestión de flota: clientes, cuentas, antenas, suspensiones y gestiones.
- Login propio del panel (scrypt + cookie HMAC firmada), validado en nginx con `auth_request`.
- Extensión de Chrome que sube la cookie de sesión de starlink.com (`X-Ingest-Token`).
- `POST /api/v1/panel/cookie` para pegar la cookie a mano desde el panel.
- Servidor MCP opcional de solo lectura: resumen de flota, búsqueda de antenas por cliente y estado de sincronización.
- Cabecera `Content-Security-Policy` en la configuración de nginx.
- Integración continua (GitHub Actions): tests del backend, tipos y build del frontend, auditoría de dependencias de producción.
- Dependabot para pip, npm y GitHub Actions.

### Cambiado

- Next.js 14.1.0 → 16.4.2 y React 18 → 19 (React 18 ya está deprecado en Next 16).
- El dominio real se sustituye por `panel.ejemplo.org` en toda la documentación publicada.

### Corregido

- El cuadro "pegar cookie" del panel devolvía 401 en producción: apuntaba a la ruta de la extensión, que exige `X-Ingest-Token`. Ahora usa `POST /api/v1/panel/cookie`, detrás de la sesión del panel.
- El servidor MCP llamaba a endpoints que no existen. Ahora usa rutas reales del backend.
- El runbook instalaba Node desde apt, que en Ubuntu 22.04 es demasiado viejo para Next.js 16.

### Seguridad

- Next.js 14 arrastraba avisos sin parche (incluida ejecución remota de código y SSRF). Con 16.4.2 la auditoría de dependencias de producción queda en 0 vulnerabilidades.
- nginx deja de anunciar WebSocket upgrade al backend en producción.
- `mcp` se declara con una versión mínima parcheada.

### Eliminado

- Herramientas MCP inventadas (comandos de antenas y sesiones de campo) que llamaban a endpoints inexistentes.

### Limitaciones conocidas

- `requirements.txt` usa rangos `>=`: la instalación toma las versiones nuevas al instalar, no versiones fijas.
- La cookie de Starlink y su clave de cifrado viven en el mismo directorio (`session_store.py`): quien lea una, lee la otra.
