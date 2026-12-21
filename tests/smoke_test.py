from __future__ import annotations

from market_data_engine.db import init_db
from market_data_engine.pipeline import generate_sample, summarize


def test_engine_smoke(tmp_path) -> None:
    db_path = tmp_path / "smoke_market_data.db"
    init_db(db_path)
    generated = generate_sample(db_path)
    summary = summarize(db_path)

    assert generated["assets"] == 2
    assert summary["assets"] == 2
    assert summary["assets_with_history"] == 2
    assert summary["daily_bars"] == 640
    assert summary["daily_indicators"] == 640
