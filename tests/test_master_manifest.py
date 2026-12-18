from __future__ import annotations

import json
import sqlite3
import zipfile

import pytest

from market_data_engine.db import init_db
from scripts.build_master_manifest import build_manifest


def test_master_manifest_contains_contract_and_checksum(tmp_path) -> None:
    db = tmp_path / "market.db"
    init_db(db)
    with sqlite3.connect(db) as conn:
        conn.execute(
            "INSERT INTO assets(ticker,name,asset_type,is_active,data_status,sector) VALUES('AAA','AAA','stock',1,'ok','Technology')"
        )
        conn.execute(
            "INSERT INTO daily_bars(ticker,date,open,high,low,close,adjusted_close,volume,source) VALUES('AAA','2026-08-03',10,11,9,10.5,10.5,1000,'fixture')"
        )
        conn.execute(
            "INSERT INTO daily_indicators(ticker,date,close,adjusted_close,price_basis) VALUES('AAA','2026-08-03',10.5,10.5,'adjusted_close')"
        )

    archive = tmp_path / "market.db.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as output:
        output.write(db, arcname="us_market_5y.db")
    part_a = tmp_path / "market.db.zip.part000"
    part_b = tmp_path / "market.db.zip.part001"
    content = archive.read_bytes()
    midpoint = len(content) // 2
    part_a.write_bytes(content[:midpoint])
    part_b.write_bytes(content[midpoint:])
    manifest = build_manifest(
        db,
        archive_path=archive,
        archive_parts=[part_a, part_b],
        indicator_retention_days=180,
    )

    assert manifest["schema_version"] == 5
    assert manifest["query_exports"] == []
    assert manifest["sector_reference_etfs"] == 11
    assert manifest["industry_reference_etfs"] >= 10
    assert manifest["latest_bar_date"] == "2026-08-03"
    assert manifest["latest_coverage"] == 1.0
    assert len(manifest["database_sha256"]) == 64
    assert manifest["archive_file"] == "market.db.zip"
    assert manifest["archive_size_bytes"] == archive.stat().st_size
    assert len(manifest["archive_sha256"]) == 64
    assert [item["file"] for item in manifest["archive_parts"]] == [
        "market.db.zip.part000",
        "market.db.zip.part001",
    ]
    assert manifest["distribution_profile"] == "ANALISTA_READ_ONLY_V1"
    assert manifest["indicator_retention_days"] == 180
    assert manifest["historical_indicators_recomputable"] is True


def test_master_manifest_includes_query_exports_from_report(tmp_path) -> None:
    db = tmp_path / "market.db"
    init_db(db)
    with sqlite3.connect(db) as conn:
        conn.execute("INSERT INTO assets(ticker,name,asset_type,is_active) VALUES('AAA','AAA','stock',1)")

    snapshot = tmp_path / "latest_market_snapshot.csv"
    snapshot.write_text("ticker,as_of_date\nAAA,2026-08-03\n", encoding="utf-8")
    query_report = tmp_path / "query_exports.json"
    query_report.write_text(
        json.dumps(
            {
                "status": "ok",
                "exports": [
                    {
                        "file": snapshot.name,
                        "schema_version": 1,
                        "rows": 1,
                        "latest_date": "2026-08-03",
                        "size_bytes": snapshot.stat().st_size,
                        "sha256": "a" * 64,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    manifest = build_manifest(db, query_exports_report=query_report)

    assert manifest["schema_version"] == 5
    assert manifest["query_exports"] == [
        {
            "file": "latest_market_snapshot.csv",
            "schema_version": 1,
            "rows": 1,
            "latest_date": "2026-08-03",
            "size_bytes": snapshot.stat().st_size,
            "sha256": "a" * 64,
        }
    ]


def test_master_manifest_rejects_failed_query_exports(tmp_path) -> None:
    db = tmp_path / "market.db"
    init_db(db)
    query_report = tmp_path / "query_exports.json"
    query_report.write_text(json.dumps({"status": "error", "errors": ["boom"]}), encoding="utf-8")

    with pytest.raises(RuntimeError, match="query export validation did not pass"):
        build_manifest(db, query_exports_report=query_report)
