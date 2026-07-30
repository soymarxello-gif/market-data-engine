# US Market Data Engine

Base local para construir y actualizar diariamente un universo de acciones comunes y ADRs US-listed con market cap mayor a USD 2.8B, usando 5 años de barras diarias y features tecnicos para swing trading long.

## Objetivo

Este modulo separa la base historica cruda de las vistas operativas:

- `assets`: universo limpio de acciones y ADRs.
- `fundamentals_snapshot`: market cap, sector, industria y fecha/fuente.
- `daily_bars`: OHLCV diario ajustable a 5 años.
- `daily_indicators`: RSI, MACD, OBV, ATR, MOM, medias, volumen relativo y retornos.
- `etl_runs` / `quality_events`: control de ejecuciones y calidad de datos.

La ventana recomendada es 5 años. Para calculos diarios, 3 años alcanza para MACD/RSI/ATR, pero 5 años mejora:

- ranking de fuerza relativa 1M/3M/6M/12M;
- medias largas y regimen de tendencia;
- backtests y validacion de setups;
- deteccion de cambios de ciclo por sector/industria.

## Uso rapido

```bash
PYTHONPATH=src python -m market_data_engine.cli init-db --db ./market_data.db
PYTHONPATH=src python -m market_data_engine.cli run-sample --db ./market_data.db
PYTHONPATH=src python -m market_data_engine.cli summarize --db ./market_data.db
```

## Poblar base historica sin API key

Crear la base principal, poblar universo desde TradingView Screener y descargar
5 anios de barras diarias desde Yahoo Chart con fallback Stooq:

```bash
PYTHONPATH=src python -m market_data_engine.cli init-db --db ./data/us_market_5y.db
PYTHONPATH=src python -m market_data_engine.cli fetch-universe --db ./data/us_market_5y.db --max-rows 8000
PYTHONPATH=src python -m market_data_engine.cli backfill-history \
  --db ./data/us_market_5y.db \
  --lookback-years 5 \
  --workers 6 \
  --progress-every 50
PYTHONPATH=src python -m market_data_engine.cli compute-indicators --db ./data/us_market_5y.db
PYTHONPATH=src python -m market_data_engine.cli summarize --db ./data/us_market_5y.db
```

El backfill es reanudable: por defecto salta activos con `data_status = 'ok'`.
Para refrescar tambien los activos ya cargados, agrega `--include-existing`.

## Validar una descarga local

Despues de descargar `us_market_5y.db` desde Drive, valida que la base abra bien,
que tenga las tablas esperadas, barras, indicadores, sectores e integridad SQLite:

```bash
python scripts/validate_market_db.py --db ./data/us_market_5y.db
```

Para validar una base sectorial descomprimida:

```bash
python scripts/validate_market_db.py --db ./data/sectors/us_market_5y_sector_Technology.db
```

La salida termina con `"status": "ok"` cuando no hay errores bloqueantes.

## Consultar rotacion y candidatos

Una vez validada la base local, puedes consultar el resumen operativo:

```bash
python scripts/query_market_db.py --db ./data/us_market_5y.db --mode summary
```

Ranking de rotacion sectorial:

```bash
python scripts/query_market_db.py --db ./data/us_market_5y.db --mode sectors --limit 20
```

Primer filtro de candidatos swing long:

```bash
python scripts/query_market_db.py --db ./data/us_market_5y.db --mode candidates --limit 50
```

Exportar candidatos a CSV:

```bash
python scripts/query_market_db.py --db ./data/us_market_5y.db --mode candidates --limit 100 --csv-out ./data/candidates.csv
```

Filtros utiles:

- `--sectors Technology,Healthcare`
- `--tickers AAPL,MSFT,NVDA`
- `--min-dollar-volume 50000000`
- `--rsi-min 25 --rsi-max 65`
- `--allow-negative-macd-hist`

## Uso en Windows con Google Drive

Desde PowerShell, ejecuta Git y los scripts en la carpeta del repo, no en la carpeta de la DB:

```powershell
cd "G:\Mi unidad\MarketData\market-data-engine"
git pull origin main
```

Define la ruta de la base en la misma sesion de PowerShell:

```powershell
$db = "G:\Mi unidad\MarketData\us_market_5y\master\us_market_5y.db"
Test-Path $db
```

`Test-Path` debe devolver `True`. Si devuelve `False`, revisa la ruta o espera a que Google Drive sincronice la base.

Consulta resumen, rotacion y candidatos:

```powershell
python scripts\query_market_db.py --db $db --mode summary
python scripts\query_market_db.py --db $db --mode sectors --limit 20
python scripts\query_market_db.py --db $db --mode candidates --limit 50
```

Exporta candidatos a CSV:

```powershell
New-Item -ItemType Directory -Force .\tmp
python scripts\query_market_db.py --db $db --mode candidates --limit 100 --csv-out .\tmp\candidates.csv
python scripts\query_market_db.py --db $db --mode candidates --limit 100 --allow-negative-macd-hist --csv-out .\tmp\candidates_flexible.csv
```

Abre el CSV desde PowerShell:

```powershell
Invoke-Item .\tmp\candidates.csv
```

Si PowerShell muestra `argument --db: expected one argument`, la variable `$db` no esta definida en esa sesion. Vuelve a ejecutar la asignacion de `$db` o usa la ruta completa despues de `--db`.

Para usar CSV reales:

```bash
PYTHONPATH=src python -m market_data_engine.cli init-db --db ./market_data.db
PYTHONPATH=src python -m market_data_engine.cli load-assets --db ./market_data.db --csv assets.csv
PYTHONPATH=src python -m market_data_engine.cli load-bars --db ./market_data.db --csv daily_bars.csv
PYTHONPATH=src python -m market_data_engine.cli compute-indicators --db ./market_data.db
```

## Formatos CSV esperados

`assets.csv`:

```csv
ticker,name,asset_type,exchange,sector,industry,market_cap,country,currency,is_active
AAPL,Apple Inc,stock,NASDAQ,Technology,Consumer Electronics,3500000000000,US,USD,true
```

`daily_bars.csv`:

```csv
ticker,date,open,high,low,close,adjusted_close,volume,vwap
AAPL,2026-07-23,214.2,216.1,213.5,215.6,215.6,52100000,215.1
```

## Fuentes recomendadas

- Barras diarias: Alpaca, Polygon, Tiingo, EODHD o Nasdaq Data Link.
- Metadata/fundamentales: FMP, Polygon, Tiingo, EODHD, SEC/CIK mapping.
- Macro complementaria: FRED para tasas/liquidez; CBOE para VIX/opciones si se integra despues.

Fuentes publicas sin API key implementadas:

- TradingView Screener: universo, market cap, sector e industria.
- Yahoo Chart: OHLCV diario y `adjusted_close`.
- Stooq CSV: fallback de OHLCV diario.

Yahoo/TradingView/Stooq pueden servir para investigacion y prototipo, pero no
los pondria como fuente unica de produccion.

## Integracion con la app

La app no deberia leer millones de filas directamente. El motor debe generar tablas/vistas resumen:

- top candidatos por score tecnico;
- rotacion sectorial/industrial;
- activos con MACD diario y semanal ascendentes;
- activos cerca de breakout o pullback sano;
- alertas de calidad de datos.
