from contextlib import closing
import importlib.util
import math
from pathlib import Path
import sqlite3
import numpy as np
import pandas as pd
import pytest
from market_data_engine.db import connect, init_db, SCHEMA_SQL
from market_data_engine.indicators import compute_indicators
from market_data_engine.pipeline import compute_and_store_indicators
K, D = 'stoch_k_14_3_3', 'stoch_d_14_3_3'
WORK = Path(__file__).resolve().parents[1]

def legacy_init(path):
    schema = SCHEMA_SQL.replace('    stoch_k_14_3_3 REAL,\n','').replace('    stoch_d_14_3_3 REAL,\n','')
    with closing(sqlite3.connect(path)) as connection:
        connection.executescript(schema)
        connection.commit()


def bars(length=80, symbol='AAA', split=False):
    index = np.arange(length, dtype=float)
    close = 40 + index * .05 + np.sin(index / 3)
    factor = np.where(index < length // 2, .5, 1.) if split else np.ones(length)
    return pd.DataFrame(dict(ticker=symbol, date=pd.bdate_range('2025-01-02', periods=length),
        open=(close-.2)/factor, high=(close+1)/factor, low=(close-.9)/factor,
        close=close/factor, adjusted_close=close, volume=1000+index))

def manual_slow(frame):
    factor = [adj/raw if adj > 0 and raw > 0 else 1.
              for adj, raw in zip(frame.adjusted_close, frame.close)]
    highs = [high*f for high, f in zip(frame.high, factor)]
    lows = [low*f for low, f in zip(frame.low, factor)]
    closes = [close*f for close, f in zip(frame.close, factor)]
    fast, slow, signal = [], [], []
    for i in range(len(frame)):
        window_high, window_low = highs[max(0, i-13):i+1], lows[max(0, i-13):i+1]
        if i < 13 or not all(math.isfinite(x) for x in window_high + window_low + [closes[i]]):
            fast.append(float('nan'))
        else:
            top, bottom = max(window_high), min(window_low)
            fast.append(100*(closes[i]-bottom)/(top-bottom) if top != bottom else float('nan'))
        triple = fast[max(0, i-2):i+1]
        slow.append(sum(triple)/3 if len(triple) == 3 and all(math.isfinite(x) for x in triple) else float('nan'))
        triple = slow[max(0, i-2):i+1]
        signal.append(sum(triple)/3 if len(triple) == 3 and all(math.isfinite(x) for x in triple) else float('nan'))
    return slow, signal

@pytest.mark.parametrize('split', [False, True])
def test_manual_formula_and_adjusted_split(split):
    frame = bars(split=split)
    output = compute_indicators(frame)
    expected_k, expected_d = manual_slow(frame)
    np.testing.assert_allclose(output[K], expected_k, rtol=1e-13, atol=1e-12, equal_nan=True)
    np.testing.assert_allclose(output[D], expected_d, rtol=1e-13, atol=1e-12, equal_nan=True)
    if split:
        reference = compute_indicators(bars(split=False))
        pd.testing.assert_frame_equal(output[[K, D]], reference[[K, D]], check_exact=True)

def test_warmup_has_no_fill_and_first_indices():
    output = compute_indicators(bars())
    assert output[K].first_valid_index() == 15
    assert output[D].first_valid_index() == 17
    assert output.loc[:14, K].isna().all()
    assert output.loc[:16, D].isna().all()

def test_flat_range_stays_nan_not_zero():
    frame = bars(40)
    frame[['open', 'high', 'low', 'close', 'adjusted_close']] = 50.
    output = compute_indicators(frame)
    assert output[[K, D]].isna().all().all()

def test_missing_high_propagates_without_fill():
    frame = bars()
    frame.loc[22, 'high'] = np.nan
    output = compute_indicators(frame)
    expected_k, expected_d = manual_slow(frame)
    np.testing.assert_allclose(output[K], expected_k, equal_nan=True)
    np.testing.assert_allclose(output[D], expected_d, equal_nan=True)

def test_multiple_tickers_and_shuffled_input_are_independent():
    first, second = bars(symbol='AAA'), bars(symbol='BBB', split=True)
    combined = pd.concat([first, second]).sample(frac=1, random_state=4)
    output = compute_indicators(combined)
    for frame in [first, second]:
        symbol = frame.ticker.iloc[0]
        expected = compute_indicators(frame).reset_index(drop=True)
        actual = output.loc[output.ticker.eq(symbol)].reset_index(drop=True)
        pd.testing.assert_frame_equal(actual, expected, check_exact=True)

def test_no_lookahead_prefix_invariance():
    frame = bars(100, split=True)
    prefix = compute_indicators(frame.iloc[:45])
    full = compute_indicators(frame).iloc[:45].reset_index(drop=True)
    pd.testing.assert_frame_equal(prefix, full, check_exact=True)

def fill_database(path, frame):
    with connect(path) as connection:
        for symbol in frame.ticker.unique():
            connection.execute("INSERT INTO assets(ticker,name,asset_type,historical_source) VALUES (?,?,?,?)",
                               (symbol, symbol, 'STOCK', 'fixture'))
        values = []
        for row in frame.itertuples(index=False):
            values.append((row.ticker, row.date.strftime('%Y-%m-%d'), row.open, row.high,
                row.low, row.close, row.adjusted_close, row.volume, 'fixture'))
        connection.executemany('''INSERT INTO daily_bars
            (ticker,date,open,high,low,close,adjusted_close,volume,source)
            VALUES (?,?,?,?,?,?,?,?,?)''', values)

def indicator_rows(path):
    with closing(sqlite3.connect(path)) as connection:
        columns = [row[1] for row in connection.execute('PRAGMA table_info(daily_indicators)')]
        # Native upserts intentionally refresh computed_at; compare every numerical/source field.
        columns.remove('computed_at')
        return columns, connection.execute('SELECT '+','.join(columns)+
            ' FROM daily_indicators ORDER BY ticker,date').fetchall()

def test_fresh_schema_persistence_nulls_and_upsert_idempotence(tmp_path):
    path = tmp_path / 'fresh.db'
    init_db(path)
    frame = pd.concat([bars(50), bars(50, symbol='BBB', split=True)])
    fill_database(path, frame)
    assert compute_and_store_indicators(path) == 100
    columns, first = indicator_rows(path)
    assert {K, D} <= set(columns)
    expected = compute_indicators(frame)
    k_index, d_index = columns.index(K), columns.index(D)
    for row, (want_k, want_d) in zip(first, expected[[K, D]].itertuples(index=False, name=None)):
        assert row[k_index] is None if pd.isna(want_k) else row[k_index] == want_k
        assert row[d_index] is None if pd.isna(want_d) else row[d_index] == want_d
    init_db(path)
    assert compute_and_store_indicators(path) == 100
    assert indicator_rows(path) == (columns, first)

def test_legacy_migration_additive_idempotent_and_null_backfill(tmp_path):
    path = tmp_path / 'legacy.db'
    legacy_init(path)
    fill_database(path, bars(40))
    with connect(path) as connection:
        connection.execute("INSERT INTO daily_indicators(ticker,date,close) VALUES ('AAA','2025-01-02',40)")
    old_columns, before = indicator_rows(path)
    assert K not in old_columns and D not in old_columns
    init_db(path)
    init_db(path)
    columns, after = indicator_rows(path)
    assert len(columns) == len(old_columns)+2
    assert tuple(after[0][columns.index(column)] for column in old_columns) == before[0]
    assert after[0][columns.index(K)] is None and after[0][columns.index(D)] is None
    assert compute_and_store_indicators(path) == 40
    columns, persisted = indicator_rows(path)
    assert persisted[15][columns.index(K)] is not None
    assert persisted[15][columns.index(D)] is None
    assert persisted[17][columns.index(D)] is not None

def test_flat_range_persists_sql_null(tmp_path):
    path = tmp_path / 'flat.db'
    init_db(path)
    frame = bars(40)
    frame[['open', 'high', 'low', 'close', 'adjusted_close']] = 50.
    fill_database(path, frame)
    compute_and_store_indicators(path)
    columns, rows = indicator_rows(path)
    assert len(rows) == 40
    assert all(row[columns.index(K)] is None and row[columns.index(D)] is None for row in rows)

def load_script(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

def test_targeted_backfill_preserves_every_old_field_even_revised_input(tmp_path):
    path = tmp_path / 'targeted.db'
    legacy_init(path)
    frame = bars(50)
    fill_database(path, frame)
    with connect(path) as connection:
        # A deliberate preexisting value demonstrates that backfill never recalculates old fields.
        connection.execute("INSERT INTO daily_indicators(ticker,date,close,obv,computed_at) "
                           "SELECT ticker,date,close,-123,'archived-marker' FROM daily_bars")
        connection.execute("INSERT INTO daily_bars(ticker,date,open,high,low,close,adjusted_close,volume,source) "
                           "SELECT ticker,date,open,high*100,low/100,close,adjusted_close,volume,'OTHER' FROM daily_bars")
        connection.execute("UPDATE assets SET historical_source='fixture'")
    old_columns, before = indicator_rows(path)
    with closing(sqlite3.connect(path)) as connection:
        unrelated = {name: connection.execute('SELECT * FROM '+name+' ORDER BY rowid').fetchall()
                     for (name,) in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
                     if name != 'daily_indicators'}
    backfill = load_script(WORK/'scripts/backfill_stochastic.py', 'backfill')
    assert backfill.backfill(path) == 50
    columns, after = indicator_rows(path)
    assert [tuple(row[columns.index(column)] for column in old_columns) for row in after] == before
    expected = compute_indicators(frame)
    for row, (want_k, want_d) in zip(after, expected[[K, D]].itertuples(index=False, name=None)):
        assert row[columns.index(K)] is None if pd.isna(want_k) else row[columns.index(K)] == want_k
        assert row[columns.index(D)] is None if pd.isna(want_d) else row[columns.index(D)] == want_d
    with connect(path) as connection:
        assert connection.execute("SELECT DISTINCT computed_at FROM daily_indicators").fetchall()[0][0] == 'archived-marker'
    assert backfill.backfill(path) == 50
    assert indicator_rows(path) == (columns, after)
    with closing(sqlite3.connect(path)) as connection:
        assert unrelated == {name: connection.execute('SELECT * FROM '+name+' ORDER BY rowid').fetchall()
                             for name in unrelated}