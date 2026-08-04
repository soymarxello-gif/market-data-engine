from __future__ import annotations

import sqlite3

from market_data_engine.db import init_db
from scripts.query_market_db import candidates, connect


def test_overextended_candidate_is_kept_as_reset_but_ranked_after_clean_setup(tmp_path) -> None:
    db = tmp_path / "market.db"
    init_db(db)
    with sqlite3.connect(db) as conn:
        conn.executemany(
            """
            INSERT INTO assets (ticker, name, asset_type, sector, industry, is_active, data_status)
            VALUES (?, ?, 'stock', 'Technology', 'Software', 1, 'ok')
            """,
            [("CLEAN", "Clean Corp"), ("EXT", "Extended Corp")],
        )
        for ticker, closes, ema20, returns in [
            ("CLEAN", [99.0, 100.0, 102.0], 99.0, (0.03, 0.08, 0.15)),
            ("EXT", [140.0, 145.0, 150.0], 125.0, (0.20, 0.50, 1.20)),
        ]:
            for offset, (bar_date, close) in enumerate(
                zip(["2026-07-31", "2026-08-03", "2026-08-04"], closes, strict=True)
            ):
                macd_hist = 0.10 + offset * 0.10
                conn.execute(
                    """
                    INSERT INTO daily_indicators (
                        ticker, date, close, adjusted_close, dollar_volume,
                        return_5d, return_21d, return_63d,
                        sma_20, sma_50, sma_200, ema_20, rsi_14,
                        macd_line, macd_signal, macd_hist,
                        atr_pct_14, rel_volume_20, adjustment_factor, price_basis
                    ) VALUES (?, ?, ?, ?, 100000000, ?, ?, ?, ?, ?, ?, ?, 55,
                              1.0, 0.5, ?, 0.03, 1.0, 1.0, 'adjusted_close')
                    """,
                    (
                        ticker,
                        bar_date,
                        close,
                        close,
                        returns[0],
                        returns[1],
                        returns[2],
                        close * 0.98,
                        close * 0.95,
                        close * 0.90,
                        ema20,
                        macd_hist,
                    ),
                )

    with connect(db) as conn:
        rows = candidates(
            conn,
            limit=10,
            sectors=[],
            tickers=[],
            min_dollar_volume=20_000_000,
            min_price=10,
            rsi_min=25,
            rsi_max=65,
            require_positive_macd_hist=True,
        )

    assert [row["ticker"] for row in rows] == ["CLEAN", "EXT"]
    assert rows[0]["opportunity_lane"] == "MOMENTUM_RESEARCH"
    assert rows[1]["opportunity_lane"] == "RESET_REQUIRED"
