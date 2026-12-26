from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pandas as pd


SCHEMA_VERSION = 2
OPTIONS_FILE = "latest_webull_options_snapshot.csv"
FUTURES_FILE = "latest_webull_futures_snapshot.csv"


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def normalize_timestamp(value: Any) -> str | None:
    if value is None or pd.isna(value):
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        numeric = float(text)
    except ValueError:
        numeric = None
    if numeric is not None:
        unit = "ms" if abs(numeric) >= 100_000_000_000 else "s"
        parsed = pd.to_datetime(numeric, unit=unit, utc=True, errors="coerce")
    else:
        parsed = pd.to_datetime(text, utc=True, errors="coerce")
    if pd.isna(parsed):
        return text
    return parsed.isoformat().replace("+00:00", "Z")


def _options_snapshot(conn: sqlite3.Connection) -> pd.DataFrame:
    frame = pd.read_sql_query(
        """
        WITH ranked AS (
            SELECT m.*,ROW_NUMBER() OVER(PARTITION BY underlying_symbol ORDER BY as_of_date DESC,updated_at DESC) rn
            FROM webull_option_metrics m
        ), health AS (
            SELECT status AS provider_status,message AS provider_message FROM provider_health
            WHERE provider='WEBULL_OPENAPI'
        )
        SELECT r.symbol AS underlying_symbol,r.name,r.reference_type,r.canonical_sector,r.industry_group,
               m.as_of_date,m.quote_time,m.delayed_minutes,m.spot,m.expiration_count,m.contract_count,
               m.call_volume,m.put_volume,m.put_call_volume_ratio,m.call_open_interest,m.put_open_interest,
               m.put_call_oi_ratio,m.near_call_open_interest,m.near_put_open_interest,m.near_put_call_oi_ratio,
               m.atm_implied_volatility,m.max_call_oi_strike,m.max_put_oi_strike,m.gamma_exposure_proxy,
               m.source,COALESCE(m.data_status,'missing') AS data_status,
               COALESCE(m.notes,h.provider_message,'no snapshot available') AS notes,
               h.provider_status,h.provider_message
        FROM reference_instruments r
        LEFT JOIN ranked m ON m.underlying_symbol=r.symbol AND m.rn=1
        LEFT JOIN health h ON 1=1
        WHERE r.is_active=1 AND r.options_enabled=1
        ORDER BY r.symbol
        """,
        conn,
    )
    frame["quote_time"] = frame["quote_time"].map(normalize_timestamp)
    return frame


def _futures_snapshot(conn: sqlite3.Connection) -> pd.DataFrame:
    frame = pd.read_sql_query(
        """
        WITH health AS (
            SELECT status AS provider_status,message AS provider_message FROM provider_health
            WHERE provider='WEBULL_OPENAPI'
        )
        SELECT r.symbol,r.name,r.industry_group,f.quote_time,f.price,f.open,f.high,f.low,f.pre_close,
               f.change,f.change_ratio,f.volume,f.open_interest,f.delayed_minutes,f.source,
               COALESCE(f.data_status,'missing') AS data_status,
               CASE WHEN f.symbol IS NULL THEN COALESCE(h.provider_message,'no snapshot available') ELSE NULL END AS notes,
               h.provider_status,h.provider_message
        FROM reference_instruments r
        LEFT JOIN webull_futures_snapshots f ON f.symbol=r.symbol
        LEFT JOIN health h ON 1=1
        WHERE r.is_active=1 AND r.reference_type='FUTURES_REFERENCE'
        ORDER BY r.symbol
        """,
        conn,
    )
    frame["quote_time"] = frame["quote_time"].map(normalize_timestamp)
    return frame


def _metadata(path: Path, frame: pd.DataFrame, date_column: str) -> dict[str, Any]:
    latest = None
    if date_column in frame and frame[date_column].notna().any():
        latest = str(frame.loc[frame[date_column].notna(), date_column].max())
    return {
        "file": path.name,
        "schema_version": SCHEMA_VERSION,
        "rows": len(frame),
        "latest_date": latest,
        "size_bytes": path.stat().st_size,
        "sha256": sha256(path),
    }


def build_snapshots(db_path: Path, output_dir: Path) -> dict[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)) as conn:
        options = _options_snapshot(conn)
        futures = _futures_snapshot(conn)

    outputs = {
        OPTIONS_FILE: (options, "as_of_date"),
        FUTURES_FILE: (futures, "quote_time"),
    }
    for filename, (frame, _) in outputs.items():
        frame.to_csv(output_dir / filename, index=False, encoding="utf-8", lineterminator="\n")

    errors: list[str] = []
    if options["underlying_symbol"].duplicated().any():
        errors.append("options snapshot has duplicate underlyings")
    if futures["symbol"].duplicated().any():
        errors.append("futures snapshot has duplicate symbols")
    missing_option_notes = options.loc[options["data_status"].ne("ok"), "notes"].isna().sum()
    missing_futures_notes = futures.loc[futures["data_status"].ne("ok"), "notes"].isna().sum()
    if missing_option_notes:
        errors.append(f"{missing_option_notes} failed option rows lack a reason")
    if missing_futures_notes:
        errors.append(f"{missing_futures_notes} failed futures rows lack a reason")
    report = {
        "status": "ok" if not errors else "error",
        "generated_at": datetime.now(UTC).isoformat(),
        "schema_version": SCHEMA_VERSION,
        "errors": errors,
        "exports": [
            _metadata(output_dir / filename, frame, date_column)
            for filename, (frame, date_column) in outputs.items()
        ],
    }
    if errors:
        raise RuntimeError("; ".join(errors))
    return report


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Build directly queryable Webull context CSV snapshots from the market database."
    )
    parser.add_argument("--db", required=True)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--report", required=True)
    args = parser.parse_args()
    report = build_snapshots(Path(args.db), Path(args.out_dir))
    report_path = Path(args.report)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
