"""Stop before first upload unless both datasets reached the gated closed session."""
import argparse
import datetime as dt
import json
from pathlib import Path


def verify(manifest, target):
    if dt.date.fromisoformat(target).isoformat() != target:
        raise ValueError("Target must be an ISO session date")
    if manifest.get("validation_status") != "ok" or manifest.get("validation_errors") != []:
        raise ValueError("Validation must pass before publication")
    coverage = manifest.get("latest_coverage")
    if isinstance(coverage, bool) or not isinstance(coverage, (int, float)) or not 0.95 <= coverage <= 1:
        raise ValueError("Latest indicator coverage must be at least 0.95")
    for key in ("latest_bar_date", "latest_indicator_date"):
        if manifest.get(key) != target:
            raise ValueError(f"{key} did not reach target session {target}; publication blocked")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--target", required=True)
    args = parser.parse_args()
    verify(json.loads(Path(args.manifest).read_text(encoding="utf-8")), args.target)
    print("Target session verified before publication")


if __name__ == "__main__":
    main()
