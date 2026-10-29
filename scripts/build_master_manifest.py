from __future__ import annotations

import argparse
import hashlib
import json
import os
import glob
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path


SCHEMA_VERSION = 5


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build_manifest(
    db_path: Path,
    validation_path: Path | None = None,
    archive_path: Path | None = None,
    archive_parts: list[Path] | None = None,
    indicator_retention_days: int | None = None,
    query_exports_report: Path | None = None,
) -> dict:
    validation: dict = {}
    if validation_path and validation_path.exists():
        validation = json.loads(validation_path.read_text(encoding="utf-8"))

    with closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)) as conn:
        scalar = lambda sql: conn.execute(sql).fetchone()[0]
        latest_bar = scalar("SELECT MAX(date) FROM daily_bars")
        latest_indicator = scalar("SELECT MAX(date) FROM daily_indicators")
        active_assets = scalar("SELECT COUNT(*) FROM assets WHERE is_active=1")
        latest_assets = scalar(
            """SELECT COUNT(DISTINCT i.ticker)
               FROM daily_indicators i
               JOIN assets a ON a.ticker=i.ticker
               WHERE a.is_active=1
                 AND i.date=(SELECT MAX(date) FROM daily_indicators)"""
        )
        payload = {
            "schema_version": SCHEMA_VERSION if query_exports_report is not None else 4,
            "generated_at": datetime.now(UTC).isoformat(),
            "source_commit": os.environ.get("GITHUB_SHA", "LOCAL"),
            "database_file": db_path.name,
            "database_size_bytes": db_path.stat().st_size,
            "database_sha256": sha256(db_path),
            "latest_bar_date": latest_bar,
            "latest_indicator_date": latest_indicator,
            "assets": scalar("SELECT COUNT(*) FROM assets"),
            "active_assets": active_assets,
            "assets_with_history": scalar(
                """
                SELECT COUNT(*)
                FROM assets a
                WHERE a.is_active=1
                  AND EXISTS (SELECT 1 FROM daily_bars b WHERE b.ticker=a.ticker)
                """
            ),
            "latest_indicator_assets": latest_assets,
            "latest_coverage": round(latest_assets / active_assets, 6) if active_assets else 1.0,
            "daily_bars": scalar("SELECT COUNT(*) FROM daily_bars"),
            "daily_indicators": scalar("SELECT COUNT(*) FROM daily_indicators"),
            "earliest_indicator_date": scalar("SELECT MIN(date) FROM daily_indicators"),
            "sectors": scalar("SELECT COUNT(DISTINCT sector) FROM assets WHERE sector IS NOT NULL"),
            "validation_status": validation.get("status", "unknown"),
            "validation_errors": validation.get("errors", []),
            "validation_warnings": validation.get("warnings", []),
        }
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "reference_instruments" in tables:
            payload["reference_instruments"] = scalar("SELECT COUNT(*) FROM reference_instruments WHERE is_active=1")
            payload["sector_reference_etfs"] = scalar(
                "SELECT COUNT(*) FROM reference_instruments WHERE is_active=1 AND reference_type='SECTOR_ETF'"
            )
            payload["industry_reference_etfs"] = scalar(
                "SELECT COUNT(*) FROM reference_instruments WHERE is_active=1 AND reference_type='INDUSTRY_ETF'"
            )
        if "webull_option_metrics" in tables:
            payload["webull_option_metric_rows"] = scalar("SELECT COUNT(*) FROM webull_option_metrics")
            payload["webull_option_latest_date"] = scalar("SELECT MAX(as_of_date) FROM webull_option_metrics")
        if "webull_futures_snapshots" in tables:
            payload["webull_futures_snapshots"] = scalar("SELECT COUNT(*) FROM webull_futures_snapshots")
        if "provider_health" in tables:
            health = conn.execute(
                "SELECT checked_at,status,mode,environment,successful_symbols,failed_symbols,message "
                "FROM provider_health WHERE provider='WEBULL_OPENAPI'"
            ).fetchone()
            payload["webull_provider_health"] = dict(zip(
                ("checked_at","status","mode","environment","successful_symbols","failed_symbols","message"),
                health,
            )) if health else None
        if archive_path:
            payload.update(
                archive_file=archive_path.name,
                archive_size_bytes=archive_path.stat().st_size,
                archive_sha256=sha256(archive_path),
                archive_format="ZIP_DEFLATED",
            )
        if archive_parts:
            payload["archive_parts"] = [
                {
                    "file": part.name,
                    "size_bytes": part.stat().st_size,
                    "sha256": sha256(part),
                }
                for part in sorted(archive_parts)
            ]
        if indicator_retention_days is not None:
            payload.update(
                distribution_profile="ANALISTA_READ_ONLY_V1",
                indicator_retention_days=indicator_retention_days,
                historical_indicators_recomputable=True,
            )
        if query_exports_report:
            report = json.loads(query_exports_report.read_text(encoding="utf-8"))
            if report.get("status") != "ok":
                raise RuntimeError("query export validation did not pass")
            payload["query_exports"] = report.get("exports", [])
    return payload


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True)
    parser.add_argument("--validation-json")
    parser.add_argument("--archive")
    parser.add_argument("--archive-parts-glob")
    parser.add_argument("--indicator-retention-days", type=int)
    parser.add_argument("--query-exports-report")
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    output = Path(args.out)
    output.parent.mkdir(parents=True, exist_ok=True)
    payload = build_manifest(
        Path(args.db),
        Path(args.validation_json) if args.validation_json else None,
        Path(args.archive) if args.archive else None,
        [Path(path) for path in glob.glob(args.archive_parts_glob)]
        if args.archive_parts_glob
        else None,
        args.indicator_retention_days,
        Path(args.query_exports_report) if args.query_exports_report else None,
    )
    output.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(json.dumps(payload, indent=2))


if __name__ == "__main__":
    main()
