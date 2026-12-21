"""Backfill only the additive stochastic columns (stoch_k_14_3_3, stoch_d_14_3_3) on existing indicator rows."""
import argparse
from pathlib import Path
import sys

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from market_data_engine.db import connect, _ensure_column
from market_data_engine.indicators import compute_indicators


def backfill(db_path):
    if not Path(db_path).is_file():
        raise FileNotFoundError(db_path)
    # Avoid init_db here: its native reference seeding updates unrelated timestamps.
    with connect(db_path) as connection:
        _ensure_column(connection, 'daily_indicators', 'stoch_k_14_3_3', 'REAL')
        _ensure_column(connection, 'daily_indicators', 'stoch_d_14_3_3', 'REAL')
    # Identical source precedence to native compute_and_store_indicators:
    # declared historical source first, then updated_at descending and source.
    # No inserts, no changes to existing indicator fields or computed_at.
    with connect(db_path) as connection:
        before = connection.total_changes
        symbols = [row[0] for row in connection.execute('''SELECT ticker FROM assets a
            WHERE is_active=1 AND EXISTS (SELECT 1 FROM daily_indicators i WHERE i.ticker=a.ticker)
            ORDER BY ticker''')]
        for symbol in symbols:
            # Hold one ticker's history, not the whole market, in memory.
            bars = pd.read_sql_query('''WITH ranked AS (
                SELECT b.*, ROW_NUMBER() OVER (PARTITION BY b.ticker,b.date
                    ORDER BY CASE WHEN b.source=a.historical_source THEN 0 ELSE 1 END,
                    b.updated_at DESC,b.source) AS source_rank
                FROM daily_bars b JOIN assets a ON a.ticker=b.ticker
                WHERE a.is_active=1 AND b.ticker=?)
                SELECT ticker,date,open,high,low,close,adjusted_close,volume
                FROM ranked WHERE source_rank=1 ORDER BY ticker,date''', connection, params=(symbol,))
            if bars.empty:
                continue
            existing_dates = {row[0] for row in connection.execute(
                'SELECT date FROM daily_indicators WHERE ticker=?', (symbol,))}
            indicators = compute_indicators(bars)
            values = [(None if pd.isna(row.stoch_k_14_3_3) else row.stoch_k_14_3_3,
                       None if pd.isna(row.stoch_d_14_3_3) else row.stoch_d_14_3_3,
                       row.ticker, row.date) for row in indicators.itertuples(index=False)
                      if row.date in existing_dates]
            connection.executemany('''UPDATE daily_indicators
                SET stoch_k_14_3_3=?,stoch_d_14_3_3=? WHERE ticker=? AND date=?''', values)
        return connection.total_changes - before


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, required=True)
    args = parser.parse_args()
    print(backfill(args.db))
