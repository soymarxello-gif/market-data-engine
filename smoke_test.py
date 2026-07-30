from __future__ import annotations

from pathlib import Path

from src.market_data_engine.db import init_db
from src.market_data_engine.pipeline import generate_sample, summarize


def main() -> None:
    db_path = Path(__file__).parent / "tmp" / "smoke_market_data.db"
    if db_path.exists():
        db_path.unlink()
    init_db(db_path)
    generated = generate_sample(db_path)
    summary = summarize(db_path)
    assert generated["assets"] == 2
    assert summary["assets"] == 2
    assert summary["daily_bars"] == 640
    assert summary["daily_indicators"] == 640
    print({"generated": generated, "summary": summary})


if __name__ == "__main__":
    main()

