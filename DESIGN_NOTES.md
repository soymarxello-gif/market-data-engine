# Design Notes: Best Ideas Extracted From Public Repos

Estas son las piezas que conviene tomar como referencia, sin copiar proyectos completos.

| Repo | Idea aprovechable | Como se incorpora aqui |
| --- | --- | --- |
| xang1234/stock-screener | Daily update, market breadth, group rankings, relative strength por horizontes y scans tecnicos/fundamentales. | Mantener `daily_indicators` y crear despues vistas de ranking por sector/industria, RS 1M/3M/6M/12M y breadth. |
| sysder/financial-data-pipeline | Pipeline reproducible, almacenamiento columnar, orquestacion y validaciones. | Separar ETL, storage, quality checks e indicadores. SQLite es fallback local; DuckDB/Parquet es upgrade natural. |
| ronyka77/Stockpredictor_with_ml | Feature engineering masivo desde OHLCV y fundamentals. | Calcular features tecnicos en lote por ticker y persistirlos para scoring/backtest. |
| alpha-search/alpha-search | Multiples proveedores, cache local, framework quant extensible. | Interfaz de fuentes plug-in: barras, universo, fundamentals y macro deben ser reemplazables. |
| wshobson/maverick-mcp | Analisis tecnico local, soporte/resistencia y screening. | Dejar indicadores limpios y agregar luego niveles, estructuras y scoring operacional. |
| FinanceDatabase / FinanceToolkit | Universo amplio de simbolos y metadata financiera. | Usar como referencia para universo/metadatos, pero filtrar a acciones comunes y ADRs con market cap > USD 2.8B. |

## Decisiones para este motor

1. Ventana historica base: 5 anios diarios.
2. Universo: acciones comunes y ADRs US-listed, market cap >= 2.5B y activas. La moneda se conserva, pero no actua como bloqueo de descarga.
3. Excluir: ETFs, fondos, preferreds, units, warrants, derechos, SPACs puros y OTC no deseado.
4. Guardar OHLCV y `adjusted_close`; calcular indicadores sobre base ajustada y forzar refresco historico ante splits nuevos.
5. Guardar indicadores diarios por ticker, no solo calcularlos en memoria.
6. Exportar a UI solo resumen y candidatos, no la base cruda completa.
7. Versionar el universo diario para evitar sesgo de supervivencia.
8. Rechazar lotes OHLCV con errores bloqueantes antes de persistirlos.

## Upgrade recomendado

Para produccion:

- DuckDB + Parquet para historicos grandes.
- PostgreSQL si la app necesita concurrencia/API transaccional.
- Dagster/Prefect o cron simple para post-market.
- FMP/Polygon/Tiingo/EODHD para market cap, sector e industria.
- Alpaca/Polygon/Tiingo/EODHD para daily bars.

