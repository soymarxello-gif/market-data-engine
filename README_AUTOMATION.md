# Automatizacion Market Data Engine

## Estado actual en Drive

Carpeta raiz:

```text
GDRIVE_FOLDER_ID=1MpRkfmlGMKPv3kkPWhmbg4AL5CMA8_wC
```

Estructura validada:

```text
us_market_5y/
  engine/
  master/
  sectors/
  manifests/
  logs/
  backups/
```

Nota: `master/` esta vacia. La primera ejecucion reconstruira `us_market_5y.db`
desde cero usando TradingView Screener, Yahoo Chart y fallback Stooq.

## Archivos para copiar al repo GitHub

Copiar al repositorio privado:

```text
.github/workflows/update_market_data.yml
scripts/gdrive_sync.py
scripts/export_sector_dbs.py
scripts/run_daily_update.py
requirements-automation.txt
```

El repo debe contener tambien el motor Python:

```text
src/market_data_engine/
pyproject.toml
requirements.txt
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
```

`GDRIVE_FOLDER_ID`:

```text
1MpRkfmlGMKPv3kkPWhmbg4AL5CMA8_wC
```

`GDRIVE_SERVICE_ACCOUNT_JSON` debe ser el contenido completo del archivo JSON
descargado desde Google Cloud. No subir ese JSON al repo.

## Primera ejecucion

Ejecutar manualmente desde GitHub:

```text
Actions > Update market data > Run workflow
```

La primera ejecucion puede tardar bastante porque reconstruye 5 anios para todo
el universo. Las ejecuciones siguientes descargan la DB desde Drive, refrescan
el ultimo tramo historico, recalculan el solapamiento necesario de indicadores,
validan cobertura y frescura, exportan sectores y suben todo de nuevo a Drive.
Si aparece un split nuevo se fuerza el refresco historico y de indicadores.

La publicacion se detiene si falla integridad, calidad o cobertura. Antes de
reemplazar el master se sube un ZIP versionado a `backups/`.

## Horario

El workflow corre de lunes a viernes a:

```text
22:30 UTC
```

Esto equivale aproximadamente a tarde/noche en Chile y da margen posterior al
cierre regular de Estados Unidos. Si se requiere ajustar por horario de verano,
editar el cron en `.github/workflows/update_market_data.yml`.

## Limitaciones conocidas

- Las fuentes gratuitas pueden rate-limitar o cambiar formato.
- La primera reconstruccion completa podria acercarse al timeout de GitHub
  Actions si Yahoo/Stooq responden lento.
- No escribir SQLite directamente dentro de Google Drive Desktop; siempre usar
  descarga temporal, actualizacion local, verificacion y reemplazo.
