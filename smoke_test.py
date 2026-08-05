from __future__ import annotations

from tempfile import TemporaryDirectory
from pathlib import Path

from src.market_data_engine.db import init_db
from src.market_data_engine.pipeline import generate_sample, summarize


def main() -> None:
    with TemporaryDirectory(prefix="market-data-engine-smoke-") as tmp_dir:
        db_path = Path(tmp_dir) / "smoke_market_data.db"
        init_db(db_path)
        generated = generate_sample(db_path)
        summary = summarize(db_path)
        assert generated["assets"] == 2
        assert summary["assets"] == 2
        assert summary["assets_with_history"] == 2
        assert summary["daily_bars"] == 640
        assert summary["daily_indicators"] == 640
        print({"generated": generated, "summary": summary})


if __name__ == "__main__":
    main()

