# US Market Data Engine

Base local para construir y actualizar diariamente un universo de acciones comunes y ADRs US-listed con market cap mayor o igual a USD 2.5B, usando 5 aÃ±os de barras diarias y features tecnicos para swing trading long. La moneda informada se conserva como metadata y no bloquea la descarga.

## Objetivo

Este modulo separa la base historica cruda de las vistas operativas:

- `assets`: universo limpio de acciones y ADRs.
- `fundamentals_snapshot`: market cap, sector, industria y fecha/fuente.
- `daily_bars`: OHLCV diario ajustable a 5 aÃ±os.
- `daily_indicators`: RSI, MACD, OBV, ATR, MOM, medias, volumen relativo y retornos.
- `etl_runs` / `quality_events`: control de ejecuciones y calidad de datos.
- `universe_runs` / `universe_snapshots`: universo reproducible por fecha.
- `corporate_actions`: splits y dividendos observados en Yahoo.

Los indicadores de precio se calculan con OHLC ajustado cuando Yahoo entrega
`adjusted_close`. El precio bruto se conserva para volumen monetario. Si una
fuente no ofrece ajuste verificable, la fila queda marcada como
`raw_close_fallback` y la validacion lo declara.

Los errores OHLCV bloqueantes se registran, pero el lote no se persiste.

La ventana recomendada es 5 aÃ±os. Para calculos diarios, 3 aÃ±os alcanza para MACD/RSI/ATR, pero 5 aÃ±os mejora:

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

La salida termina con `"status": "ok"` cuando no hay errores bloqueantes. La
validacion exige por defecto 98% de cobertura historica y 95% de cobertura
fresca entre los activos activos; una base parcial ya no puede aprobar.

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

Este ranking es un prefiltro de investigacion. No reemplaza un motor de setups,
MACD semanal, earnings, riesgo, niveles ni calidad de ejecucion, y no debe
interpretarse como recomendacion operativa.

## Uso en Windows con Google Drive

La publicacion diaria conserva en Drive solo la base maestra comprimida activa, su
manifiesto y el log operativo. Las revisiones antiguas del archivo SQLite se
limitan por el ciclo normal de Drive; al publicar el master como ZIP cada
revision ocupa menos de la mitad que el SQLite sin comprimir. Los ZIP sectoriales
se generan solo cuando se necesitan para distribucion y los respaldos historicos
se conservan localmente, no en Drive. El ZIP se divide en partes de 90 MiB para
mantener cada objeto dentro de limites de transferencia previsibles; el
manifiesto publica checksum y tamano de cada parte y del archivo reconstruido.

La copia distribuida conserva toda la historia OHLCV y 180 dias de indicadores
persistidos. Ese horizonte cubre la actualizacion incremental y la auditoria
reciente; los indicadores mas antiguos se regeneran deterministicamente desde
las barras cuando se requieren. Antes de compactar, la base completa se valida,
y los respaldos historicos completos permanecen en el equipo local.

La base maestra ya contiene los 20 sectores canonicos, por lo que los 20 ZIP
sectoriales no son necesarios para Analista ni para consultas normales.

Desde PowerShell, ejecuta Git y los scripts en la carpeta del repo, no en la carpeta de la DB:

```powershell
cd "C:\Users\El otro Yo\Projects\ChatGPT\market-data-engine"
git pull origin main
```

Define la ruta de la base en la misma sesion de PowerShell:

```powershell
$manifest = "G:\Mi unidad\MarketData\us_market_5y\manifests\master_manifest.json"
Test-Path $manifest
```

`Test-Path` debe devolver `True`. Analista reconstruye y valida una copia SQLite
local desde las partes comprimidas; no consulta el archivo remoto directamente.

Consulta resumen, rotacion y candidatos:

```powershell
python scripts\query_market_db.py --db $db --mode summary
python scripts\query_market_db.py --db $db --mode sectors --limit 20
python scripts\query_market_db.py --db $db --mode candidates --limit 50
python scripts\query_market_db.py --db $db --mode references --limit 50
python scripts\query_market_db.py --db $db --mode webull-options --tickers XLK,SOXX,XLI
python scripts\query_market_db.py --db $db --mode webull-futures
```

## Contexto Webull compartido

La distribuciÃ³n incluye un universo acotado de 11 ETF sectoriales, 14 ETF
industriales y `MESmain` como referencia de futuros. Yahoo continÃºa siendo la
fuente primaria de precios diarios. Webull OpenAPI aporta Ãºnicamente contexto de
opciones y futuros, en modo de solo lectura y con trazabilidad de retraso/estado.

Tablas pÃºblicas para otras aplicaciones:

- `reference_instruments`: catÃ¡logo estable de referencias.
- `webull_option_metrics`: agregados diarios, con retenciÃ³n mÃ¡xima de 180 dÃ­as.
- `webull_futures_snapshots`: Ãºltimo snapshot disponible.
- `provider_health`: frescura, entorno y fallos de la fuente.

No se almacenan claves, cadenas completas histÃ³ricas ni funciones de envÃ­o de
Ã³rdenes. Las credenciales se inyectan mediante `WEBULL_APP_KEY` y
`WEBULL_APP_SECRET`; en GitHub deben existir sÃ³lo como Secrets.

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

## Snapshots consultables desde Drive

Cada publicacion validada deja tres CSV UTF-8 en `snapshots/`. Estos archivos
permiten consultas recurrentes sin reconstruir el ZIP ni abrir SQLite:

- `latest_market_snapshot.csv`: una fila por activo vigente, incluida aunque no
  tenga barra o indicadores recientes. Contiene identidad, sector/industria,
  OHLCV, todos los indicadores diarios, MACD semanal y campos de calidad.
- `latest_webull_options_snapshot.csv`: una fila por ETF con opciones habilitadas.
  Si Webull no entrega datos, la fila permanece con `data_status=missing` y el
  motivo disponible.
- `latest_webull_futures_snapshot.csv`: la ultima observacion de cada referencia
  de futuros, actualmente `MESmain`, o una fila explicita de ausencia.

El MACD semanal usa EMA 12/26 y seÃ±al 9 sobre cierres ajustados. Solo incorpora
semanas XNYS completas; una semana con viernes feriado se considera completa al
terminar su ultima sesion real. `stale_days` son dias calendario frente a la
fecha maxima de la base, `is_latest_market_session` indica coincidencia con esa
fecha y `quality_status` puede ser `OK`, `MISSING_BAR`, `MISSING_INDICATORS` o
`STALE` o `INVALID_OHLCV`. Una barra incoherente conserva sus valores raw y
bloquea la publicacion; no se corrige por aproximacion. Los campos numericos vacios se publican como CSV vacio, no como cero.
Los `quote_time` de Webull se normalizan a timestamp ISO-8601 UTC aunque la API
los entregue como epoch en segundos o milisegundos.

El manifiesto schema v5 conserva el contrato anterior y agrega `query_exports`.
Cada elemento declara `file`, `schema_version`, `rows`, `latest_date`,
`size_bytes` y `sha256`. Un consumidor debe leer el manifiesto al final y validar
el hash del CSV antes de usarlo.

Ejemplo con Python:

```python
import pandas as pd

snapshot = pd.read_csv("latest_market_snapshot.csv", parse_dates=["as_of_date"])
rotation = snapshot.query("quality_status == 'OK'").groupby("sector")["return_21d"].mean()
```

En Google Sheets o Excel se puede importar `latest_market_snapshot.csv` y filtrar
por `sector`, `industry`, `rsi_14`, `macd_hist`, `weekly_macd_hist`, `atr_pct_14`
o `rel_volume_20`. Para Drive API, descargar el archivo indicado en
`query_exports` y comparar su SHA-256; no se necesita descargar la base historica.
