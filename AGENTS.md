# AGENTS.md

Guía de trabajo para agentes en este repositorio. Las reglas están basadas en
lo que realmente existe en el código, en `pyproject.toml` y en los workflows de
CI (`.github/workflows/update_market_data.yml` y
`.github/workflows/validate_market_changes.yml`). No se inventan comandos ni
rutas.

## Comandos reales (CI)

La CI instala y prueba exactamente así:

```bash
python -m pip install -e ".[dev]"
python -m pip install -r requirements-automation.txt
python -m pytest -q
```

- Python en CI: **3.12** (`actions/setup-python` con `python-version: "3.12"`).
  `pyproject.toml` exige `requires-python = ">=3.11"`.
- Tests: `python -m pytest -q`. Configuración real en `pyproject.toml`:
  `pythonpath = ["src", "."]` y `testpaths = ["tests"]`.
- Lint: la CI **no** ejecuta ningún paso de lint ni de Ruff, y `pyproject.toml`
  **no** define reglas de Ruff. No inventes un comando de lint. Si algún día se
  introduce lint, debe añadirse explícitamente a los workflows y documentarse
  aquí.

## Qué NO versionar

Datos y artefactos generados. No se suben a git:

- `data/*.db` (y, en general, `*.db` y `*.db.zip`)
- `distribution/`
- `master_publish/`
- `snapshots/` (CSV generados)
- `reports/*.json` generados (por ejemplo `master_validation.json`,
  `distribution_build.json`, `distribution_validation.json`,
  `query_exports.json`, `master_manifest.json`, `webull_context.json`)
- `__pycache__/`
- `*.egg-info/`

También quedan fuera (ya cubierto por `.gitignore`): `tmp/`, `logs/`,
`backups/`, `sector_exports/`, `.env`, `service-account.json`,
`*.secret.json` y cualquier credencial. Nunca escribas secrets reales en el
repositorio.

## Gates intocables

No se pueden saltar ni relajar, y tampoco se pueden "arreglar" modificando el
gate para que pase:

- `scripts/market_schedule_gate.py` y `scripts/verify_publication_target.py`
  son intocables: sus comprobaciones forman parte del contrato de publicación.
- Umbral de cobertura: `scripts/verify_publication_target.py` exige
  `latest_coverage` (cobertura de **barras**: `latest_bar_assets / active_assets`)
  entre `0.95` y `1`. En la CI, `scripts/validate_market_db.py` se ejecuta con
  `--min-history-coverage 0.98 --min-latest-coverage 0.95`.
- Otros gates reales que ejecuta la CI y que tampoco se relajan:
  - `scripts/validate_market_db.py`: `--max-stale-days 7`, `PRAGMA
    integrity_check` igual a `ok`, tablas y columnas requeridas presentes,
    coberturas de historia 0.98 y de frescura 0.95 sobre barras, cero filas
    OHLCV malas, 11 ETF sectoriales, al menos 10 ETF industriales y Webull en
    modo `READ_ONLY`. `daily_indicators` ya no es una tabla requerida.
  - `scripts/build_query_snapshots.py`: publica solo los 2 snapshots Webull
    (`latest_webull_options_snapshot.csv` y
    `latest_webull_futures_snapshot.csv`, ambos `schema_version=2`); sin
    duplicados en opciones/futuros y filas fallidas con `notes`. El
    `latest_market_snapshot.csv` está discontinuado.
  - Orden de publicación: validar antes de construir la distribución, ejecutar
    `scripts/verify_publication_target.py` antes de cualquier subida y publicar
    `master_manifest.json` al final.
  - El `schedule` nunca usa `recover`; `force` y `recover` solo existen en
    `workflow_dispatch`.

## Cambios de contrato requieren aprobación humana

Cualquier cambio en estos puntos necesita revisión y aprobación de una persona;
no los hagas por tu cuenta:

- `SCHEMA_VERSION` (definido en `scripts/build_master_manifest.py` y en
  `scripts/build_query_snapshots.py`).
- Estructura y campos de `master_manifest.json`, incluida la sección
  `query_exports`.
- `query_exports`: nombres de archivo estables, `schema_version`, `rows`,
  `latest_date`, `size_bytes` y `sha256`.
- Esquema de los snapshots CSV estables (`latest_webull_options_snapshot.csv`
  y `latest_webull_futures_snapshot.csv`) y su `SCHEMA_VERSION`.
- Los consumidores validan checksums y usan los nombres estables; no rompas
  ese contrato.

Contrato vigente (aprobado): `master_manifest.json` usa `schema_version = 6`
y ya no incluye campos de indicadores (`latest_indicator_date`,
`daily_indicators`, `latest_indicator_assets`, `indicator_retention_days`,
`historical_indicators_recomputable`). `query_exports` declara exactamente 2
archivos (`latest_webull_options_snapshot.csv` y
`latest_webull_futures_snapshot.csv`), ambos con `schema_version = 2`; el
`latest_market_snapshot.csv` fue discontinuado. La cobertura de frescura
(`latest_coverage`) se calcula sobre barras (`latest_bar_assets / active_assets`)
y debe ser >= 0.95; la cobertura de historia >= 0.98. Los indicadores técnicos
son responsabilidad de Analista, no de MDE.

Nota resuelta (con aprobación humana): `scripts/market_schedule_gate.py`
acepta `schema_version` 4 (transición), 5 y 6. Para `schema_version=5` valida
`query_exports` (3 snapshots estables con `schema_version=1`, `sha256`,
`size_bytes` y `rows`); para `schema_version=6` valida 2 snapshots
(`latest_webull_options_snapshot.csv`, `latest_webull_futures_snapshot.csv`)
con `schema_version=2`, sin relajar el resto de comprobaciones del gate.

## Workflows y `.github`

- Edita `.github/workflows` (o `.github`) **solo en una rama** y ábrelo con un
  **PR**; nunca desde `main`/`master` directamente.
- No toques secrets, permisos de la cuenta ni configuración sensible.
- Un cambio de workflow se valida con la CI del PR antes de considerar la
  fusión.

## Estilo de código

Basado en lo que realmente existe:

- `pyproject.toml`: `requires-python = ">=3.11"`; la CI usa Python 3.12.
- Layout `src/`, paquete `market-data-engine`, entry point
  `market-data-engine = "market_data_engine.cli:main"`.
- Dependencias runtime: `pandas>=2.2`, `numpy>=2.0`; dev: `pytest>=8.0`.
- pytest: `pythonpath = ["src", "."]`, `testpaths = ["tests"]`.
- No hay reglas de Ruff configuradas en `pyproject.toml` ni lint en CI; sigue
  el estilo existente del repo (UTF-8, `snake_case`, type hints y
  `from __future__ import annotations` en los scripts).

## Tests

- Todo cambio de código debe venir con tests en `tests/`.
- Ejecuta `python -m pytest -q` y asegúrate de que la CI del PR quede en
  verde.
- No ajustes ni borres tests para poner la CI en verde sin justificarlo
  explícitamente en el PR. Si un test falla por un cambio de contrato, requiere
  aprobación humana.

## Documentación y flujo de trabajo del agente

- Documentación en UTF-8 correcto, sin mojibake (acentos y caracteres bien
  formados).
- Ramas: `agent/<slug>`.
- PR en borrador y CI en verde antes de pedir revisión o fusión.
- No fusiones a `main`/`master` con CI roja.

## Contexto del pipeline diario

El workflow `Update market data`
(`.github/workflows/update_market_data.yml`) publica la base maestra y los
snapshots consultables después del cierre de XNYS.

Pasos críticos:

1. `schedule_gate`: lee el manifiesto publicado en Drive y evalúa la ventana
   XNYS con `scripts/market_schedule_gate.py` (calendario XNYS, 45–360 minutos
   tras el cierre y backlog acotado). Solo continúa si `should_run=true`.
2. `update`: instala dependencias y ejecuta `python -m pytest -q`.
3. Descarga y valida el master comprimido; conserva un rollback con
   `scripts/prepare_rollback_snapshot.py`.
4. Actualiza la base (`scripts/run_daily_update.py`) y el contexto Webull
   (`scripts/update_webull_context.py`). Los indicadores ya no se calculan en
   MDE.
5. Valida la base actualizada (`scripts/validate_market_db.py`) con coberturas
   0.98/0.95 sobre barras y `--max-stale-days 7`.
6. Construye la base de distribución (`scripts/build_distribution_db.py`), que
   elimina cualquier tabla `daily_indicators` y aplica `--retention-days 180`
   solo al contexto Webull, y la vuelve a validar.
7. Genera y valida los 2 snapshots CSV Webull (`scripts/build_query_snapshots.py`).
8. Prepara el master comprimido (zip + `split -b 90M`), genera
   `master_manifest.json` (`scripts/build_master_manifest.py`) y verifica el
   target con `scripts/verify_publication_target.py`.
9. Sube el log, las partes del master y los snapshots; publica
   `master_manifest.json` al final y poda revisiones antiguas en Drive.

Los gates de los pasos 1, 5, 7 y 8 son los que no se pueden relajar ni saltar;
`force`/`recover` solo existen como dispatch manual y conservan las
comprobaciones de estado de publicación y backlog.
