from __future__ import annotations

from pathlib import Path


def test_workflow_publishes_manifest_only_after_validated_snapshot() -> None:
    workflow = Path(".github/workflows/update_market_data.yml").read_text(encoding="utf-8")

    validation = workflow.index("Validate updated market database")
    master_upload = workflow.index("Upload master DB")
    manifest_upload = workflow.index("Publish master manifest last")
    final_prune = workflow.index("Keep only the active master revision")

    assert validation < master_upload < manifest_upload < final_prune
    assert "Run unit tests" in workflow
    assert "validate_market_db.py" in workflow
    assert "--remote-subfolder backups" not in workflow
    assert "sector_exports/*.db.zip" not in workflow
    assert workflow.count("prune-revisions") == 2
    assert "Build master manifest" in workflow
    assert "master_manifest.json" in workflow
    assert "set -o pipefail" in workflow
