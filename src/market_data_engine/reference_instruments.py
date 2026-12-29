from __future__ import annotations

import sqlite3


# Bounded universe: Yahoo remains primary for OHLCV; Webull adds context only.
REFERENCE_INSTRUMENTS = (
    ("SPY", "SPDR S&P 500 ETF Trust", "SECTOR_ETF", "Miscellaneous", None, 1),
    ("QQQ", "Invesco QQQ Trust", "INDEX_ETF", None, "US Equity Index ETF", 1),
    ("IWM", "iShares Russell 2000 ETF", "INDEX_ETF", None, "US Equity Index ETF", 1),
    ("XHS", "SPDR S&P Health Care Services ETF", "INDUSTRY_ETF", "Health Services", "Health Care Services", 1),
    ("XLB", "Materials Select Sector SPDR", "SECTOR_ETF", "Process Industries", None, 1),
    ("XLC", "Communication Services Select Sector SPDR", "SECTOR_ETF", "Communications", None, 1),
    ("XLE", "Energy Select Sector SPDR", "SECTOR_ETF", "Energy Minerals", None, 1),
    ("XLF", "Financial Select Sector SPDR", "SECTOR_ETF", "Finance", None, 1),
    ("XLI", "Industrial Select Sector SPDR", "SECTOR_ETF", "Producer Manufacturing", None, 1),
    ("XLK", "Technology Select Sector SPDR", "SECTOR_ETF", "Technology Services", None, 1),
    ("XLP", "Consumer Staples Select Sector SPDR", "SECTOR_ETF", "Consumer Non-Durables", None, 1),
    ("XLU", "Utilities Select Sector SPDR", "SECTOR_ETF", "Utilities", None, 1),
    ("XLV", "Health Care Select Sector SPDR", "SECTOR_ETF", "Health Technology", None, 1),
    ("XLY", "Consumer Discretionary Select Sector SPDR", "SECTOR_ETF", "Consumer Services", None, 1),
    ("KBE", "SPDR S&P Bank ETF", "INDUSTRY_ETF", "Finance", "Banks", 1),
    ("KRE", "SPDR S&P Regional Banking ETF", "INDUSTRY_ETF", "Finance", "Regional Banks", 1),
    ("IGV", "iShares Expanded Tech-Software Sector ETF", "INDUSTRY_ETF", "Technology Services", "Software", 1),
    ("SOXX", "iShares Semiconductor ETF", "INDUSTRY_ETF", "Electronic Technology", "Semiconductors", 1),
    ("IBB", "iShares Biotechnology ETF", "INDUSTRY_ETF", "Health Technology", "Biotechnology", 1),
    ("IHI", "iShares U.S. Medical Devices ETF", "INDUSTRY_ETF", "Health Technology", "Medical Devices", 1),
    ("ITA", "iShares U.S. Aerospace & Defense ETF", "INDUSTRY_ETF", "Producer Manufacturing", "Aerospace & Defense", 1),
    ("IYT", "iShares Transportation Average ETF", "INDUSTRY_ETF", "Transportation", "Transportation", 1),
    ("XHB", "SPDR S&P Homebuilders ETF", "INDUSTRY_ETF", "Consumer Durables", "Homebuilders", 1),
    ("XRT", "SPDR S&P Retail ETF", "INDUSTRY_ETF", "Retail Trade", "Retail", 1),
    ("XOP", "SPDR S&P Oil & Gas Exploration & Production ETF", "INDUSTRY_ETF", "Energy Minerals", "Oil & Gas E&P", 1),
    ("OIH", "VanEck Oil Services ETF", "INDUSTRY_ETF", "Industrial Services", "Oil Services", 1),
    ("GDX", "VanEck Gold Miners ETF", "INDUSTRY_ETF", "Non-Energy Minerals", "Gold Miners", 1),
    ("TAN", "Invesco Solar ETF", "INDUSTRY_ETF", "Electronic Technology", "Solar", 1),
    ("MESmain", "Micro E-mini S&P 500 Main Contract", "FUTURES_REFERENCE", None, "US Equity Index Futures", 0),
)


def seed_reference_instruments(conn: sqlite3.Connection) -> int:
    conn.executemany(
        """
        INSERT INTO reference_instruments(
            symbol,name,reference_type,canonical_sector,industry_group,provider,options_enabled,is_active,updated_at
        ) VALUES(?,?,?,?,?,'YAHOO',?,1,CURRENT_TIMESTAMP)
        ON CONFLICT(symbol) DO UPDATE SET
            name=excluded.name,
            reference_type=excluded.reference_type,
            canonical_sector=excluded.canonical_sector,
            industry_group=excluded.industry_group,
            options_enabled=excluded.options_enabled,
            is_active=1,
            updated_at=CURRENT_TIMESTAMP
        """,
        REFERENCE_INSTRUMENTS,
    )
    conn.execute(
        "UPDATE reference_instruments SET provider='WEBULL_OPENAPI' WHERE reference_type='FUTURES_REFERENCE'"
    )
    return len(REFERENCE_INSTRUMENTS)


def seed_reference_assets(conn: sqlite3.Connection) -> int:
        etfs = [row for row in REFERENCE_INSTRUMENTS if row[2] in {"SECTOR_ETF", "INDUSTRY_ETF", "INDEX_ETF"}]
    conn.executemany(
        """
        INSERT INTO assets(
            ticker,name,asset_type,exchange,sector,industry,country,currency,is_active,
            data_status,universe_source,updated_at
        ) VALUES(?,?,'ETF','ARCA',?,?, 'USA','USD',1,'unknown','reference_etf',CURRENT_TIMESTAMP)
        ON CONFLICT(ticker) DO UPDATE SET
            name=excluded.name,asset_type='ETF',sector=excluded.sector,industry=excluded.industry,
            is_active=1,universe_source='reference_etf',updated_at=CURRENT_TIMESTAMP
        """,
        [(symbol, name, sector, industry) for symbol, name, _, sector, industry, _ in etfs],
    )
    return len(etfs)
