from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import shutil
import sqlite3
import zipfile
from pathlib import Path


TABLES = [
    "assets",
    "daily_bars",
    "daily_indicators",
    "fundamentals_snapshot",
    "corporate_actions",
    "universe_runs",
    "universe_snapshots",
    "quality_events",
]


def slugify(value: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9]+", "_", value.strip()).strip("_")
    return slug or "Unknown"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def schema_for(conn: sqlite3.Connection, table: str) -> str:
    row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
    if not row or not row[0]:
        raise RuntimeError(f"missing table schema: {table}")
    return row[0]


def create_indexes(src: sqlite3.Connection, dst: sqlite3.Connection) -> None:
    rows = src.execute(
        "SELECT sql FROM sqlite_master WHERE type='index' AND sql IS NOT NULL ORDER BY name"
    ).fetchall()
    for (sql,) in rows:
        dst.execute(sql)


def copy_rows(src: sqlite3.Connection, dst: sqlite3.Connection, table: str, tickers: list[str]) -> int:
    cols = [row[1] for row in src.execute(f"PRAGMA table_info({quote_ident(table)})")]
    col_sql = ",".join(quote_ident(c) for c in cols)
    placeholders = ",".join("?" for _ in cols)
    ticker_placeholders = ",".join("?" for _ in tickers)

    if table in {"assets", "fundamentals_snapshot", "corporate_actions", "universe_snapshots"}:
        where = f"ticker IN ({ticker_placeholders})"
        params = tickers
    elif table in {"daily_bars", "daily_indicators", "quality_events"}:
        where = f"ticker IN ({ticker_placeholders})"
        params = tickers
    elif table == "universe_runs":
        where = (
            "run_id IN (SELECT DISTINCT run_id FROM universe_snapshots "
            f"WHERE ticker IN ({ticker_placeholders}))"
        )
        params = tickers
    else:
        where = "1 = 0"
        params = []

    rows = src.execute(f"SELECT {col_sql} FROM {quote_ident(table)} WHERE {where}", params).fetchall()
    if rows:
        dst.executemany(f"INSERT INTO {quote_ident(table)} ({col_sql}) VALUES ({placeholders})", rows)
    return len(rows)


def export_sector(src_db: Path, out_dir: Path, sector: str) -> dict:
    slug = slugify(sector)
    db_path = out_dir / f"us_market_5y_sector_{slug}.db"
    zip_path = out_dir / f"{db_path.name}.zip"
    if db_path.exists():
        db_path.unlink()
    if zip_path.exists():
        zip_path.unlink()

    src = sqlite3.connect(src_db)
    tickers = [r[0] for r in src.execute("SELECT ticker FROM assets WHERE sector = ? ORDER BY ticker", (sector,))]
    if not tickers:
        raise RuntimeError(f"sector has no assets: {sector}")

    dst = sqlite3.connect(db_path)
    try:
        for table in TABLES:
            dst.execute(schema_for(src, table))
        counts = {table: copy_rows(src, dst, table, tickers) for table in TABLES}
        create_indexes(src, dst)
        integrity = dst.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise RuntimeError(f"{sector} integrity_check={integrity}")
        dst.commit()
    finally:
        dst.close()
        src.close()

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        zf.write(db_path, db_path.name)

    first_last = sqlite3.connect(db_path)
    try:
        first_date, last_date = first_last.execute("SELECT MIN(date), MAX(date) FROM daily_bars").fetchone()
    finally:
        first_last.close()

    return {
        "sector": sector,
        "slug": slug,
        "assets": counts["assets"],
        "daily_bars": counts["daily_bars"],
        "daily_indicators": counts["daily_indicators"],
        "fundamentals_snapshot": counts["fundamentals_snapshot"],
        "quality_events": counts["quality_events"],
        "corporate_actions": counts["corporate_actions"],
        "universe_snapshots": counts["universe_snapshots"],
        "first_date": first_date,
        "last_date": last_date,
        "db_size_bytes": db_path.stat().st_size,
        "zip_size_bytes": zip_path.stat().st_size,
        "sha256_zip": sha256(zip_path),
        "zip_file": str(zip_path),
    }


def write_manifests(out_dir: Path, rows: list[dict]) -> None:
    rows = sorted(rows, key=lambda r: r["zip_size_bytes"], reverse=True)
    csv_path = out_dir / "sector_manifest.csv"
    json_path = out_dir / "sector_manifest.json"
    md_path = out_dir / "sector_manifest.md"

    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
    json_path.write_text(json.dumps(rows, indent=2), encoding="utf-8")

    lines = [
        "# US Market 5Y Sector Split",
        "",
        "| Sector | Assets | Bars | Indicators | Range | ZIP MB | SHA256 |",
        "|---|---:|---:|---:|---|---:|---|",
    ]
    for row in rows:
        mb = row["zip_size_bytes"] / 1024 / 1024
        digest = row["sha256_zip"][:12] + "..."
        lines.append(
            f"| {row['sector']} | {row['assets']} | {row['daily_bars']} | "
            f"{row['daily_indicators']} | {row['first_date']} to {row['last_date']} | "
            f"{mb:.1f} | `{digest}` |"
        )
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()

    src_db = Path(args.db)
    out_dir = Path(args.out)
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True)

    conn = sqlite3.connect(src_db)
    try:
        sectors = [r[0] for r in conn.execute("SELECT DISTINCT sector FROM assets WHERE sector IS NOT NULL ORDER BY sector")]
    finally:
        conn.close()
    rows = [export_sector(src_db, out_dir, sector) for sector in sectors]
    write_manifests(out_dir, rows)
    print(json.dumps({"sectors": len(rows), "out": str(out_dir)}, indent=2))


if __name__ == "__main__":
    main()
