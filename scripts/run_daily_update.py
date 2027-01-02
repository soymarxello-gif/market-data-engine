from __future__ import annotations

import argparse
import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

from market_data_engine.db import connect, init_db
from market_data_engine.pipeline import backfill_history, purge_unadjusted_overlaps
from market_data_engine.reference_instruments import seed_reference_assets


def run(cmd: list[str]) -> None:
    print("+ " + " ".join(cmd), flush=True)
    subprocess.run(cmd, check=True)


def has_table(db: Path, table: str) -> bool:
    if not db.exists():
        return False
    with closing(sqlite3.connect(db)) as conn:
        row = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
    return bool(row)


def reference_assets_needing_history(db: Path, minimum_rows: int = 300) -> list[str]:
    if not has_table(db, "reference_instruments"):
        return []
    with closing(sqlite3.connect(db)) as conn:
        rows = conn.execute(
            """
            SELECT r.symbol
            FROM reference_instruments r
            LEFT JOIN daily_bars b ON b.ticker=r.symbol
            WHERE r.is_active=1
              AND r.reference_type IN ('SECTOR_ETF','INDUSTRY_ETF','INDEX_ETF')
            GROUP BY r.symbol
            HAVING COUNT(DISTINCT b.date) < ?
            ORDER BY r.symbol
            """,
            (minimum_rows,),
        ).fetchall()
    return [str(row[0]) for row in rows]


def assets_needing_history(db: Path, minimum_rows: int = 300) -> list[str]:
    if not has_table(db, "daily_bars"):
        return []
    with closing(sqlite3.connect(db)) as conn:
        rows = conn.execute(
            """
            SELECT a.ticker
            FROM assets a
            LEFT JOIN daily_bars b ON b.ticker = a.ticker
            WHERE a.is_active = 1
            GROUP BY a.ticker
            HAVING COUNT(DISTINCT b.date) < ?
            ORDER BY a.ticker
            """,
            (minimum_rows,),
        ).fetchall()
    return [str(row[0]) for row in rows]


def summarize(db: Path) -> dict:
    with closing(sqlite3.connect(db)) as conn:
        return {
            "assets": conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0],
            "assets_with_history": conn.execute("SELECT COUNT(*) FROM assets WHERE data_status = 'ok'").fetchone()[0],
            "daily_bars": conn.execute("SELECT COUNT(*) FROM daily_bars").fetchone()[0],
            "integrity_check": conn.execute("PRAGMA integrity_check").fetchone()[0],
        }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True)
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--full-lookback-years", type=int, default=5)
    parser.add_argument(
        "--daily-lookback-days",
        type=int,
        default=30,
        help="Rolling refresh window for existing databases. Keeps overlap for vendor corrections.",
    )
    parser.add_argument(
        "--repair-full-reload",
        action="store_true",
        help="One-off repair (N2/N3): validated 5y reload that replaces each active ticker's series.",
    )
    args = parser.parse_args()

    db = Path(args.db)
    db.parent.mkdir(parents=True, exist_ok=True)
    py = sys.executable
    cli = ["-m", "market_data_engine.cli"]

    fresh_build = not has_table(db, "assets")
    init_db(db)
    if fresh_build:
        run([py, *cli, "fetch-universe", "--db", str(db), "--max-rows", "8000"])
        with connect(db) as conn:
            seed_reference_assets(conn)
        missing_reference_history = reference_assets_needing_history(db)
        if missing_reference_history:
            run(
                [
                    py, *cli, "backfill-history", "--db", str(db),
                    "--lookback-years", str(args.full_lookback_years),
                    "--tickers", ",".join(missing_reference_history),
                    "--workers", str(args.workers), "--include-existing",
                ]
            )
        run(
            [
                py,
                *cli,
                "backfill-history",
                "--db",
                str(db),
                "--lookback-years",
                str(args.full_lookback_years),
                "--workers",
                str(args.workers),
                "--progress-every",
                "50",
            ]
        )
    else:
        run([py, *cli, "fetch-universe", "--db", str(db), "--max-rows", "8000"])
        with connect(db) as conn:
            seed_reference_assets(conn)
        if args.repair_full_reload:
            # N2/N3 repair: validate first and swap the whole series per ticker.
            stats = backfill_history(
                db,
                lookback_years=args.full_lookback_years,
                workers=args.workers,
                progress_every=50,
                skip_existing=False,
                replace_series=True,
            )
            print(json.dumps({"repair_full_reload": stats}, indent=2, sort_keys=True))
        # N2: per-date overlap cleanup only; never removes history wholesale.
        purged = purge_unadjusted_overlaps(db)
        if purged:
            print(json.dumps({"purged_unadjusted_overlap_rows": purged}, indent=2))
        missing_reference_history = reference_assets_needing_history(db)
        if missing_reference_history:
            run(
                [
                    py, *cli, "backfill-history", "--db", str(db),
                    "--lookback-years", str(args.full_lookback_years),
                    "--tickers", ",".join(missing_reference_history),
                    "--workers", str(args.workers), "--include-existing",
                ]
            )
        run(
            [
                py,
                *cli,
                "backfill-history",
                "--db",
                str(db),
                "--lookback-days",
                str(args.daily_lookback_days),
                "--workers",
                str(args.workers),
                "--progress-every",
                "50",
                "--include-existing",
            ]
        )

    summary = summarize(db)
    print(json.dumps(summary, indent=2))
    if summary["integrity_check"] != "ok":
        raise SystemExit(f"SQLite integrity failed: {summary['integrity_check']}")


if __name__ == "__main__":
    main()
