"""ISIN-keyed DuckDB + Parquet data lake tests."""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from quantdesk.data.lake.adjust import apply_adjustment, cumulative_factors, split_bonus_multiplier
from quantdesk.data.lake.api import DataLake
from quantdesk.data.lake.ingest import parse_bhavcopy
from quantdesk.data.lake.isin import canonical_isin, is_valid_isin, placeholder_isin

RELIANCE = "INE002A01018"
TCS = "INE467B01029"
INFY = "INE009A01021"
ZOMATO = "INE758T01015"


def _bars(isin, symbol, start, n, price=100.0, exchange="NSE", volume=10_000):
    ts = pd.bdate_range(start, periods=n)
    close = [price + i for i in range(n)]
    return pd.DataFrame(
        {
            "Timestamp": ts,
            "Open": close,
            "High": [c + 1 for c in close],
            "Low": [c - 1 for c in close],
            "Close": close,
            "Volume": [volume] * n,
            "isin": isin,
            "symbol": symbol,
            "exchange": exchange,
        }
    )


@pytest.fixture()
def lake(tmp_path):
    return DataLake(tmp_path / "datalake")


def test_isin_canonicalization_and_placeholder():
    assert is_valid_isin("ine002a01018")
    assert canonical_isin(" ine002a01018 ") == RELIANCE
    assert canonical_isin(None, symbol="RELIANCE", exchange="NSE") == placeholder_isin("RELIANCE", "NSE")
    with pytest.raises(ValueError):
        canonical_isin("NOT-AN-ISIN", allow_placeholder=False)


def test_symbol_rename_continuity(lake):
    lake.upsert_instrument(ZOMATO, name="Zomato", sector="Consumer", symbol="ZOMATO", listing_date="2021-07-23")
    lake.add_alias(ZOMATO, "ZOMATO", exchange="NSE", valid_from="2021-07-23", valid_to="2025-03-19", reason="listing")
    lake.add_alias(ZOMATO, "ETERNAL", exchange="NSE", valid_from="2025-03-20", reason="rename")
    lake.ingest.ingest_frame(_bars(ZOMATO, "ZOMATO", "2024-01-01", 10), symbol="ZOMATO", isin=ZOMATO)
    lake.ingest.ingest_frame(_bars(ZOMATO, "ETERNAL", "2025-03-20", 10, price=200), symbol="ETERNAL", isin=ZOMATO)

    assert lake.resolve_isin("ZOMATO", as_of="2024-06-01") == ZOMATO
    assert lake.resolve_isin("ETERNAL", as_of="2025-04-01") == ZOMATO
    bars = lake.load_bars(symbols=["ETERNAL"])
    assert set(bars["isin"].unique()) == {ZOMATO}
    assert len(bars) == 20


def test_dual_listing_maps_to_one_isin(lake):
    lake.upsert_instrument(RELIANCE, name="Reliance", sector="Energy", symbol="RELIANCE", exchange="NSE")
    lake.add_alias(RELIANCE, "RELIANCE", exchange="BSE", valid_from="1995-01-01", reason="dual_list")
    assert lake.resolve_isin("RELIANCE", exchange="NSE") == RELIANCE
    assert lake.resolve_isin("RELIANCE", exchange="BSE") == RELIANCE


def test_delisted_stock_preserved(lake):
    lake.upsert_instrument(INFY, name="Infosys", sector="IT", symbol="INFY", listing_date="1993-01-01")
    lake.ingest.ingest_frame(_bars(INFY, "INFY", "2020-01-01", 15), isin=INFY, symbol="INFY")
    lake.mark_delisted(INFY, "2020-01-20")
    kept = lake.load_bars(isins=[INFY], include_delisted=True)
    assert len(kept) == 15
    live = lake.instruments(include_delisted=False)
    assert INFY not in set(live["isin"]) if not live.empty else True
    inst = lake.instruments(include_delisted=True)
    row = inst[inst["isin"] == INFY].iloc[0]
    assert pd.notna(row["delisting_date"])
    summary = lake.summary()
    assert summary["delisted"] >= 1
    assert summary["bars"] == 15


def test_split_bonus_dividend_backward_adjustment():
    ts = pd.to_datetime([f"2023-01-{d:02d}" for d in range(2, 12)])
    bars = pd.DataFrame(
        {
            "timestamp": ts,
            "close": [100.0] * 10,
            "open": [100.0] * 10,
            "high": [100.0] * 10,
            "low": [100.0] * 10,
            "volume": [1000.0] * 10,
        }
    )
    assert split_bonus_multiplier("SPLIT", "2:1") == 2.0
    assert split_bonus_multiplier("BONUS", "1:1") == 2.0
    actions = pd.DataFrame(
        [
            {"isin": RELIANCE, "ex_date": "2023-01-06", "action_type": "SPLIT", "ratio": "2:1", "amount": None},
            {"isin": RELIANCE, "ex_date": "2023-01-09", "action_type": "DIVIDEND", "ratio": None, "amount": 10.0},
        ]
    )
    factors = cumulative_factors(bars["timestamp"], bars["close"], actions, adjust_dividends=False)
    pre = bars["timestamp"].dt.date < pd.Timestamp("2023-01-06").date()
    assert (factors.loc[pre, "price_factor"] == 0.5).all()
    assert (factors.loc[~pre, "price_factor"] == 1.0).all()
    adj = apply_adjustment(bars, actions, adjust_dividends=False)
    assert adj.loc[pre, "close"].eq(50.0).all()
    assert adj.loc[~pre, "close"].eq(100.0).all()
    assert adj.loc[pre, "volume"].eq(2000.0).all()

    div_factors = cumulative_factors(bars["timestamp"], bars["close"], actions, adjust_dividends=True)
    # After the split, dividend of 10 on a 100 close => 0.9, and the earlier split still halves.
    pre_div = bars["timestamp"].dt.date < pd.Timestamp("2023-01-09").date()
    assert div_factors.loc[pre_div, "price_factor"].iloc[-1] == pytest.approx(0.9)
    assert div_factors["price_factor"].iloc[-1] == pytest.approx(1.0)


def test_idempotent_incremental_upsert(lake):
    first = _bars(RELIANCE, "RELIANCE", "2024-01-01", 5, price=100)
    lake.ingest.ingest_frame(first, isin=RELIANCE, symbol="RELIANCE")
    lake.ingest.ingest_frame(first, isin=RELIANCE, symbol="RELIANCE")
    bars = lake.load_bars(isins=[RELIANCE])
    assert len(bars) == 5
    extra = _bars(RELIANCE, "RELIANCE", "2024-01-08", 3, price=200)
    lake.ingest.ingest_frame(extra, isin=RELIANCE, symbol="RELIANCE")
    bars = lake.load_bars(isins=[RELIANCE])
    assert len(bars) == 8
    # overlapping last-write-wins
    overlap = first.copy()
    overlap["Close"] = 999.0
    lake.ingest.ingest_frame(overlap, isin=RELIANCE, symbol="RELIANCE")
    bars = lake.load_bars(isins=[RELIANCE])
    assert len(bars) == 8
    assert (bars["close"].iloc[:5] == 999.0).all()


def test_bhavcopy_and_parquet_ingestion(lake, tmp_path):
    nse = pd.DataFrame(
        {
            "SYMBOL": ["RELIANCE", "TCS"],
            "SERIES": ["EQ", "EQ"],
            "OPEN": [100.0, 200.0],
            "HIGH": [110.0, 210.0],
            "LOW": [90.0, 190.0],
            "CLOSE": [105.0, 205.0],
            "LAST": [105.0, 205.0],
            "PREVCLOSE": [99.0, 199.0],
            "TOTTRDQTY": [1000, 2000],
            "TOTTRDVAL": [105000, 410000],
            "TIMESTAMP": ["02-JAN-2024", "02-JAN-2024"],
            "TOTALTRADES": [10, 20],
            "ISIN": [RELIANCE, TCS],
        }
    )
    parsed = parse_bhavcopy(nse, exchange="NSE")
    assert set(parsed["isin"]) == {RELIANCE, TCS}
    bhav_path = tmp_path / "nse_bhav.csv"
    nse.to_csv(bhav_path, index=False)
    res = lake.ingest.ingest_bhavcopy(bhav_path, exchange="NSE")
    assert res["rows_upserted"] == 2

    pq = tmp_path / "INFY_Day_2024-01-01_to_2024-01-10.parquet"
    _bars(INFY, "INFY", "2024-01-01", 6).drop(columns=["isin", "symbol", "exchange"]).to_parquet(pq, index=False)
    lake.upsert_instrument(INFY, symbol="INFY", name="Infosys")
    lake.ingest.ingest_file(pq, symbol="INFY", isin=INFY, timeframe="1d")
    bars = lake.load_bars(isins=[INFY])
    assert len(bars) == 6

    folder = tmp_path / "dump"
    folder.mkdir()
    _bars(TCS, "TCS", "2024-02-01", 4).to_parquet(folder / "TCS_Day.parquet", index=False)
    out = lake.ingest.ingest_folder(folder, exchange="NSE")
    assert out["files"] == 1
    assert out["rows_upserted"] == 4


def test_duckdb_cross_sectional_query(lake):
    lake.upsert_instrument(RELIANCE, symbol="RELIANCE", sector="Energy")
    lake.upsert_instrument(TCS, symbol="TCS", sector="IT")
    lake.ingest.ingest_frame(_bars(RELIANCE, "RELIANCE", "2024-01-01", 5, price=100), isin=RELIANCE, symbol="RELIANCE")
    lake.ingest.ingest_frame(_bars(TCS, "TCS", "2024-01-01", 5, price=300), isin=TCS, symbol="TCS")
    snap = lake.cross_section("2024-01-05")
    assert len(snap) == 2
    scanned = lake.query("SELECT isin, max(close) AS mx FROM bars GROUP BY 1 ORDER BY mx DESC")
    assert list(scanned["isin"]) == [TCS, RELIANCE]
    cov = lake.coverage()
    assert set(cov["isin"]) == {RELIANCE, TCS}


def test_universe_from_isin_keeps_ticker_symbol(lake):
    lake.upsert_instrument(RELIANCE, symbol="RELIANCE", name="Reliance")
    lake.define_universe("FROM_ISIN", [RELIANCE])
    members = lake.universe_members("FROM_ISIN")
    assert members.iloc[0]["isin"] == RELIANCE
    assert members.iloc[0]["symbol"] == "RELIANCE"


def test_universe_point_in_time(lake):
    lake.upsert_instrument(RELIANCE, symbol="RELIANCE")
    lake.upsert_instrument(TCS, symbol="TCS")
    lake.define_universe(
        "PIT",
        [
            {"isin": RELIANCE, "symbol": "RELIANCE", "effective_from": "2020-01-01", "effective_to": "2023-12-31"},
            {"isin": TCS, "symbol": "TCS", "effective_from": "2022-01-01", "effective_to": None},
        ],
    )
    early = lake.universe_members("PIT", as_of="2021-06-01")
    assert set(early["isin"]) == {RELIANCE}
    later = lake.universe_members("PIT", as_of="2024-01-01")
    assert set(later["isin"]) == {TCS}


def test_backend_modules_do_not_import_streamlit():
    import quantdesk.backtest.portfolio as portfolio
    import quantdesk.data.lake.api as lake_api

    assert "streamlit" not in portfolio.__dict__
    assert "streamlit" not in lake_api.__dict__
    src_p = Path(portfolio.__file__).read_text(encoding="utf-8")
    src_l = Path(lake_api.__file__).read_text(encoding="utf-8")
    assert "import streamlit" not in src_p
    assert "import streamlit" not in src_l
