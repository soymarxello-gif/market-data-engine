from __future__ import annotations

import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path


def build_distribution_database(
    source: Path,
    output: Path,
    *,
    indicator_retention_days: int = 180,
) -> dict:
    if indicator_retention_days < 60:
        raise ValueError("indicator_retention_days must be at least 60")
    if not source.is_file():
        raise FileNotFoundError(source)

    output.parent.mkdir(parents=True, exist_ok=True)
    partial = output.with_suffix(output.suffix + ".partial")
    partial.unlink(missing_ok=True)
    with closing(sqlite3.connect(f"file:{source}?mode=ro", uri=True)) as source_conn:
        with closing(sqlite3.connect(partial)) as target_conn:
            source_conn.backup(target_conn)

    try:
        with closing(sqlite3.connect(partial)) as conn:
            latest = conn.execute("SELECT MAX(date) FROM daily_indicators").fetchone()[0]
            if not latest:
                raise RuntimeError("daily_indicators is empty")
            before = int(conn.execute("SELECT COUNT(*) FROM daily_indicators").fetchone()[0])
            conn.execute(
                "DELETE FROM daily_indicators WHERE date < date(?, ?)",
                (latest, f"-{indicator_retention_days} days"),
            )
            webull_removed = 0
            has_webull = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='webull_option_metrics'"
            ).fetchone()
            if has_webull:
                cursor = conn.execute(
                    "DELETE FROM webull_option_metrics WHERE as_of_date < date(?, ?)",
                    (latest, f"-{indicator_retention_days} days"),
                )
                webull_removed = max(cursor.rowcount, 0)
            conn.commit()
            after = int(conn.execute("SELECT COUNT(*) FROM daily_indicators").fetchone()[0])
            earliest = conn.execute("SELECT MIN(date) FROM daily_indicators").fetchone()[0]
            integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
            if integrity != "ok":
                raise RuntimeError(f"SQLite integrity failed before vacuum: {integrity}")
            conn.execute("VACUUM")
            conn.commit()
            integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
            if integrity != "ok":
                raise RuntimeError(f"SQLite integrity failed after vacuum: {integrity}")
        partial.replace(output)
    except Exception:
        partial.unlink(missing_ok=True)
        raise

    return {
        "status": "PASS",
        "source": str(source),
        "output": str(output),
        "indicator_retention_days": indicator_retention_days,
        "latest_indicator_date": latest,
        "earliest_indicator_date": earliest,
        "indicator_rows_before": before,
        "indicator_rows_after": after,
        "indicator_rows_removed": before - after,
        "webull_option_rows_removed": webull_removed,
        "database_size_bytes": output.stat().st_size,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Build the compact, validated database distributed through Drive."
    )
    parser.add_argument("--source", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--indicator-retention-days", type=int, default=180)
    parser.add_argument("--report")
    args = parser.parse_args()

    result = build_distribution_database(
        Path(args.source),
        Path(args.out),
        indicator_retention_days=args.indicator_retention_days,
    )
    if args.report:
        report = Path(args.report)
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
