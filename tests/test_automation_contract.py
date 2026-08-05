from __future__ import annotations

from pathlib import Path


def test_workflow_publishes_manifest_only_after_validated_snapshot() -> None:
    workflow = Path(".github/workflows/update_market_data.yml").read_text(encoding="utf-8")

    validation = workflow.index("Validate updated market database")
    backup_upload = workflow.index("Upload versioned backup")
    master_upload = workflow.index("Upload master DB")
    sector_upload = workflow.index("Upload sector ZIPs and manifests")
    manifest_upload = workflow.index("Publish master manifest last")

    assert validation < master_upload < sector_upload < backup_upload < manifest_upload
    assert "Run unit tests" in workflow
    assert "validate_market_db.py" in workflow
    assert "--remote-subfolder backups" in workflow
    assert "Build master manifest" in workflow
    assert "master_manifest.json" in workflow
    assert "set -o pipefail" in workflow
