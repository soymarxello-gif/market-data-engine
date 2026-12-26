from __future__ import annotations

from pathlib import Path


def test_workflow_publishes_manifest_only_after_validated_snapshot() -> None:
    workflow = Path(".github/workflows/update_market_data.yml").read_text(encoding="utf-8")

    validation = workflow.index("Validate updated market database")
    master_upload = workflow.index("Upload compressed master parts")
    manifest_upload = workflow.index("Publish master manifest last")

    assert validation < master_upload < manifest_upload
    assert "Run unit tests" in workflow
    assert "validate_market_db.py" in workflow
    assert "--remote-subfolder backups" not in workflow
    assert "sector_exports/*.db.zip" not in workflow
    assert "download-prefix" in workflow
    assert "us_market_5y.db.zip.part" in workflow
    assert "split -b 90M" in workflow
    assert "Build compact distribution database" in workflow
    assert "--retention-days 180" in workflow
    assert "Backfill only additive stochastic columns" not in workflow
    assert "--db distribution/us_market_5y.db" in workflow
    assert "--archive master_publish/us_market_5y.db.zip" in workflow
    assert "--archive-parts-glob" in workflow
    assert "Build master manifest" in workflow
    assert "master_manifest.json" in workflow
    assert "set -o pipefail" in workflow
    assert "Prune superseded Drive revisions" in workflow
    assert "Prune superseded manifest revisions" in workflow
    assert workflow.count("prune-revisions") >= 3
    assert workflow.count("--keep 2") >= 3
    assert workflow.count("continue-on-error: true") >= 2
