# Automatizacion Market Data Engine

## Estado actual en Drive

Carpeta raiz:

```text
GDRIVE_FOLDER_ID=1MpRkfmlGMKPv3kkPWhmbg4AL5CMA8_wC
```

Estructura operativa mÃ­nima:

```text
us_market_5y/
  master/us_market_5y.db.zip.partNNN
  snapshots/
    latest_market_snapshot.csv
    latest_webull_options_snapshot.csv
    latest_webull_futures_snapshot.csv
  manifests/
    master_manifest.json
  logs/
```

El cÃ³digo vive exclusivamente en GitHub. Drive no almacena copias del motor,
bases sectoriales ni respaldos histÃ³ricos; estos Ãºltimos se conservan localmente.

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
validan cobertura y frescura y publican el master compacto de forma atÃ³mica.
Si aparece un split nuevo se fuerza el refresco historico y de indicadores.

La publicacion se detiene si falla integridad, calidad, cobertura o cualquiera
de los snapshots consultables. El manifiesto se publica al final. Los CSV usan
nombres estables: durante la subida puede existir una diferencia temporal entre
bytes y hashes del manifiesto anterior. El consumidor debe rechazar esa mezcla
y reintentar; no se garantiza disponibilidad continua de la generacion anterior.

## Horario

El workflow usa el calendario oficial XNYS y corre una hora despuÃ©s del cierre:

```text
17:00 America/New_York en sesiones regulares
```

Sondeos horarios cubren EST, EDT y cierres anticipados. Solo la comprobaciÃ³n que
cae dentro de la ventana vÃ¡lida continÃºa; feriados y el resto terminan sin
descargar ni publicar la base. `workflow_dispatch` continÃºa disponible.

## Limitaciones conocidas

- Las fuentes gratuitas pueden rate-limitar o cambiar formato.
- La primera reconstruccion completa podria acercarse al timeout de GitHub
  Actions si Yahoo/Stooq responden lento.
- No escribir SQLite directamente dentro de Google Drive Desktop; siempre usar
  descarga temporal, actualizacion local, verificacion y reemplazo.
