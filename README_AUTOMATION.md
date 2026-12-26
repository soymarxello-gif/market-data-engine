# Automatización Market Data Engine

## Estado actual en Drive

Carpeta raíz:

```text
GDRIVE_FOLDER_ID=<GDRIVE_FOLDER_ID>
```

Nota: `GDRIVE_FOLDER_ID` se configura como secret en GitHub y no debe
escribirse su valor real en el repositorio.

Estructura operativa mínima:

```text
us_market_5y/
  master/us_market_5y.db.zip.partNNN
  snapshots/
    latest_webull_options_snapshot.csv
    latest_webull_futures_snapshot.csv
  manifests/
    master_manifest.json
  logs/
```

El código vive exclusivamente en GitHub. Drive no almacena copias del motor,
bases sectoriales ni respaldos históricos; estos últimos se conservan localmente.

## Archivos para copiar al repo GitHub

Copiar al repositorio privado:

```text
.github/workflows/update_market_data.yml
scripts/gdrive_sync.py
scripts/run_daily_update.py
scripts/build_query_snapshots.py
requirements-automation.txt
```

El repo debe contener también el motor Python:

```text
src/market_data_engine/
pyproject.toml
```

## Secrets en GitHub

En el repo:

```text
Settings > Secrets and variables > Actions > New repository secret
```

Crear:

```text
GDRIVE_FOLDER_ID
GDRIVE_SERVICE_ACCOUNT_JSON
GOOGLE_OAUTH_CLIENT_ID
GOOGLE_OAUTH_CLIENT_SECRET
GOOGLE_OAUTH_REFRESH_TOKEN
```

`GDRIVE_FOLDER_ID`:

```text
<GDRIVE_FOLDER_ID>
```

`GDRIVE_SERVICE_ACCOUNT_JSON` debe ser el contenido completo del archivo JSON
descargado desde Google Cloud. No subir ese JSON al repo. La cuenta de servicio
se usa únicamente para lecturas (el gate de horario y la descarga del master).

Los secrets `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET` y
`GOOGLE_OAUTH_REFRESH_TOKEN` corresponden al cliente OAuth 2.0 de un usuario con
permiso de escritura sobre la carpeta raíz. Se usan para toda escritura/borrado
en Drive (subir log, partes del master, snapshots, manifiesto y podar
revisiones). La cuenta de servicio puede actualizar archivos existentes pero no
crear archivos nuevos en "Mi unidad" cuando se alcanza la cuota
(`storageQuotaExceeded`); por eso las escrituras van por OAuth de usuario.

## Obtener el refresh token de OAuth

El cliente OAuth debe estar configurado como aplicación de escritorio/web con
ámbito `https://www.googleapis.com/auth/drive` y tener habilitado publicar como
"External" (o confiar el cliente si es interno). Para generar el refresh token
una sola vez:

1. Crear un OAuth 2.0 Client ID en Google Cloud (tipo Desktop/Web).
2. Obtener `client_id` y `client_secret`.
3. Usar el flujo de autorización estándar (p. ej. `google_auth_oauthlib`) con
   `access_type=offline` y `prompt=consent` para obtener `refresh_token`.
4. Guardar los tres valores como secrets en GitHub.

## Primera ejecución

Ejecutar manualmente desde GitHub:

```text
Actions > Update market data > Run workflow
```

La primera ejecución puede tardar bastante porque reconstruye 5 años para todo
el universo. Las ejecuciones siguientes descargan la DB desde Drive, refrescan
el último tramo histórico, validan cobertura y frescura de barras y publican el
master compacto de forma atómica. Si aparece un split nuevo se fuerza el
refresco histórico.

MDE no calcula indicadores: los indicadores técnicos (RSI, SMA, EMA, MACD
diario y semanal, etc.) los calcula Analista a partir de las barras publicadas.

La publicación se detiene si falla integridad, calidad, cobertura o cualquiera
de los snapshots consultables. El manifiesto (`schema_version = 6`) se publica
al final e incluye la sección `query_exports` con nombre, checksum y tamaño de
cada CSV. Los CSV usan nombres estables; durante la subida puede existir una
diferencia temporal entre los bytes y los hashes del manifiesto anterior. El
consumidor debe rechazar esa mezcla y reintentar; no se garantiza
disponibilidad continua de la generación anterior.

## Probar el OAuth de escritura localmente

Con las variables de entorno definidas en la sesión:

```bash
export GOOGLE_OAUTH_CLIENT_ID='...'
export GOOGLE_OAUTH_CLIENT_SECRET='...'
export GOOGLE_OAUTH_REFRESH_TOKEN='...'
```

Subir un archivo de prueba a la carpeta `logs`:

```bash
echo "oauth write test $(date -u +%FT%TZ)" > /tmp/oauth_write_test.txt
python scripts/gdrive_sync.py --oauth \
  --folder-id "$GDRIVE_FOLDER_ID" \
  upload \
  --remote-subfolder logs \
  --path /tmp/oauth_write_test.txt \
  --name oauth_write_test.txt
```

Y podar revisiones de un archivo existente (no toca el contenido):

```bash
python scripts/gdrive_sync.py --oauth \
  --folder-id "$GDRIVE_FOLDER_ID" \
  prune-revisions \
  --remote-subfolder logs \
  --name update.log \
  --keep 2 \
  --optional
```

La cuenta de servicio sigue usándose para leer:

```bash
python scripts/gdrive_sync.py \
  --credentials service-account.json \
  --folder-id "$GDRIVE_FOLDER_ID" \
  download \
  --remote-subfolder logs \
  --name update.log \
  --dest /tmp/update.log \
  --optional
```

## Recuperación manual tras una publicación parcial

Si una ejecución falla después de subir las partes del master (o los snapshots)
pero antes de publicar el manifiesto, Drive queda con archivos nuevos y un
manifiesto viejo. La siguiente ejecución normal aborta en
`Verify and stage original publication rollback` con:

```text
ValueError("Restored database does not match the original manifest")
```

Para re-publicar un estado consistente, lanza manualmente el workflow con los
dos inputs activados:

```text
Actions > Update market data > Run workflow
  force = true
  recover = true
```

`force` salta la ventana horaria, los días no bursátiles y la guarda de "ya
publicado". `recover` permite continuar con la base descargada aunque no
coincida con el manifiesto publicado: registra un warning, conserva un snapshot
de recuperación y sigue con la base descargada para volver a publicar las
partes, los snapshots y el manifiesto.

El `schedule` nunca puede usar `recover`: el bypass solo se habilita en
`workflow_dispatch`. Con `recover` desactivado, el comportamiento sigue siendo
estricto y aborta ante cualquier incoherencia entre la base descargada y el
manifiesto publicado.

## Snapshots consultables

Además del master comprimido se publican dos CSV con nombres estables en la
subcarpeta `snapshots/`:

```text
latest_webull_options_snapshot.csv
latest_webull_futures_snapshot.csv
```

Se generan con `scripts/build_query_snapshots.py` (`schema_version = 2`) desde
la base de distribución validada y el manifiesto publica sus checksums en
`query_exports`. El antiguo `latest_market_snapshot.csv` (que contenía
indicadores) está discontinuado: los indicadores los calcula Analista.

## Horario

El workflow usa el calendario oficial XNYS y corre una hora después del cierre:

```text
17:00 America/New_York en sesiones regulares
```

Sondeos horarios cubren EST, EDT y cierres anticipados. Solo la comprobación que
cae dentro de la ventana válida continúa; feriados y el resto terminan sin
descargar ni publicar la base. `workflow_dispatch` continúa disponible.

## Limitaciones conocidas

- Las fuentes gratuitas pueden rate-limitar o cambiar formato.
- La primera reconstrucción completa podría acercarse al timeout de GitHub
  Actions si Yahoo/Stooq responden lento.
- No escribir SQLite directamente dentro de Google Drive Desktop; siempre usar
  descarga temporal, actualización local, verificación y reemplazo.
