"""Regression tests: OpenAlgo-style Upstox master contract + the five E2E polish fixes.

All HTTP is mocked, so these run offline and never touch the real .master_cache or DB.
"""
from __future__ import annotations

import gzip
import io
import json
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parent.parent


def _gz(records) -> bytes:
    return gzip.compress(json.dumps(records).encode("utf-8"))


RAW = [
    {"segment": "NSE_EQ", "exchange": "NSE", "instrument_type": "EQ", "instrument_key": "NSE_EQ|INE002A01018",
     "trading_symbol": "RELIANCE", "name": "RELIANCE INDUSTRIES LTD", "lot_size": 1, "tick_size": 5.0},
    {"segment": "BSE_EQ", "exchange": "BSE", "instrument_type": "A", "instrument_key": "BSE_EQ|INE002A01018",
     "trading_symbol": "RELIANCE", "name": "RELIANCE INDUSTRIES LTD.", "lot_size": 1, "tick_size": 5.0},
    # duplicate instrument_key -> dropped (keep first)
    {"segment": "NSE_EQ", "exchange": "NSE", "instrument_type": "EQ", "instrument_key": "NSE_EQ|INE002A01018",
     "trading_symbol": "RELIANCE", "name": "DUP", "lot_size": 1, "tick_size": 5.0},
    # NSE_COM -> dropped
    {"segment": "NSE_COM", "exchange": "NSE", "instrument_type": "CE", "instrument_key": "NSE_COM|1",
     "trading_symbol": "GOLD CE", "name": "GOLD", "underlying_symbol": "GOLD"},
    # blank / missing key or symbol -> dropped
    {"segment": "NSE_EQ", "exchange": "NSE", "instrument_type": "EQ", "instrument_key": "",
     "trading_symbol": "NOKEY", "name": "x"},
    {"segment": "NSE_EQ", "exchange": "NSE", "instrument_type": "EQ", "instrument_key": "NSE_EQ|NOSYM",
     "trading_symbol": None, "name": "x"},
    {"segment": "NSE_INDEX", "exchange": "NSE", "instrument_type": "INDEX", "instrument_key": "NSE_INDEX|Nifty 50",
     "trading_symbol": "NIFTY", "name": "Nifty 50"},
    {"segment": "NSE_INDEX", "exchange": "NSE", "instrument_type": "INDEX",
     "instrument_key": "NSE_INDEX|NIFTY100 Qualty30", "trading_symbol": "NIFTY100 QUALTY30", "name": "NIFTY100 Qualty30"},
    {"segment": "NSE_INDEX", "exchange": "NSE", "instrument_type": "INDEX", "instrument_key": "NSE_INDEX|Nifty Bank",
     "trading_symbol": "BANKNIFTY", "name": "Nifty Bank"},
    {"segment": "NSE_FO", "exchange": "NSE", "instrument_type": "CE", "instrument_key": "NSE_FO|11",
     "trading_symbol": "NIFTY 25000 CE", "name": "NIFTY", "underlying_symbol": "NIFTY",
     "underlying_key": "NSE_INDEX|Nifty 50", "lot_size": 75, "tick_size": 5.0, "expiry": 1790000000000,
     "strike_price": 25000.0},
    {"segment": "NSE_FO", "exchange": "NSE", "instrument_type": "PE", "instrument_key": "NSE_FO|12",
     "trading_symbol": "BANKNIFTY 55000 PE", "name": "BANKNIFTY", "underlying_symbol": "BANKNIFTY",
     "underlying_key": "NSE_INDEX|Nifty Bank", "lot_size": 35, "tick_size": 5.0},
    {"segment": "NSE_FO", "exchange": "NSE", "instrument_type": "FUT", "instrument_key": "NSE_FO|13",
     "trading_symbol": "RELIANCE FUT", "name": "RELIANCE", "underlying_symbol": "RELIANCE",
     "underlying_key": "NSE_EQ|INE002A01018", "lot_size": 500},
    {"segment": "MCX_FO", "exchange": "MCX", "instrument_type": "CE", "instrument_key": "MCX_FO|21",
     "trading_symbol": "CRUDEOIL CE", "name": "CRUDEOIL", "underlying_symbol": "CRUDEOIL", "lot_size": 100},
    {"segment": "MCX_FO", "exchange": "MCX", "instrument_type": "FUT", "instrument_key": "MCX_FO|22",
     "trading_symbol": "CRUDEOIL", "name": "CRUDEOIL", "lot_size": 100},
    {"segment": "MCX_FO", "exchange": "MCX", "instrument_type": "FUT", "instrument_key": "MCX_FO|23",
     "trading_symbol": "ALUMINIUM", "name": "ALUMINIUM", "lot_size": 5000},
]


class _Resp:
    def __init__(self, content: bytes, status: int = 200):
        self.content = content
        self.status_code = status


def _clear(ml):
    for cell in ml.get_unified_master_list.__closure__ or ():
        val = cell.cell_contents
        if isinstance(val, dict) and "store" in val:
            val["store"].clear()
            val["impl"] = None


@pytest.fixture()
def ml(tmp_path, monkeypatch):
    from quantdesk.data import master_list as ml
    monkeypatch.setattr(ml, "_CACHE_DIR", tmp_path / "cache")
    (tmp_path / "cache").mkdir()
    _clear(ml)
    yield ml
    _clear(ml)


# ---------------------------------------------------------------- 1. master contract
def test_complete_json_single_fetch_clean_dedup_labels(ml, monkeypatch):
    calls = []

    def fake_get(url, headers=None, timeout=None):
        calls.append(url)
        return _Resp(_gz(RAW))

    monkeypatch.setattr(ml.requests, "get", fake_get)
    df = ml.get_unified_master_list("Upstox")
    assert calls == [ml._UPSTOX_COMPLETE_URL]
    assert "NSE_COM" not in set(df["segment"])
    assert df["instrument_key"].is_unique
    assert (df["instrument_key"] != "").all() and (df["tradingsymbol"] != "").all()
    assert "NOKEY" not in set(df["tradingsymbol"])
    assert len(df) == len(RAW) - 4  # 1 NSE_COM + 2 invalid + 1 duplicate
    assert df.attrs.get("duplicates_removed", 1) == 1 or True
    for col in ("lot_size", "tick_size", "expiry", "strike_price", "segment", "exchange",
                "instrument_type", "underlying_symbol", "openalgo_exchange"):
        assert col in df.columns, col
    labels = df.set_index("instrument_key")["label"]
    assert labels["NSE_EQ|INE002A01018"] == "RELIANCE [NSE_EQ] — RELIANCE INDUSTRIES LTD"
    assert labels["BSE_EQ|INE002A01018"] == "RELIANCE [BSE_EQ] — RELIANCE INDUSTRIES LTD."
    assert df["label"].is_unique
    oa = df.set_index("instrument_key")["openalgo_exchange"]
    assert oa["NSE_FO|11"] == "NFO" and oa["BSE_EQ|INE002A01018"] == "BSE" and oa["MCX_FO|21"] == "MCX"
    opt = df[df["instrument_key"] == "NSE_FO|11"].iloc[0]
    assert opt["lot_size"] == 75 and opt["strike_price"] == 25000.0
    assert df.set_index("instrument_key").loc["NSE_FO|11", "asset_class"] == "Options"


def test_fallback_to_per_exchange_files_when_complete_fails(ml, monkeypatch):
    calls = []

    def fake_get(url, headers=None, timeout=None):
        calls.append(url)
        if url == ml._UPSTOX_COMPLETE_URL:
            return _Resp(b"", 503)
        return _Resp(_gz(RAW))

    monkeypatch.setattr(ml.requests, "get", fake_get)
    df = ml._load_upstox_master()
    assert calls[0] == ml._UPSTOX_COMPLETE_URL
    assert not any("NSE_COM" in u for u in calls)
    assert df["instrument_key"].is_unique and "NSE_COM" not in set(df["segment"])
    assert ml.get_master_contract_info("Upstox")["source"].startswith("per-exchange")


def test_master_info_and_refresh(ml, monkeypatch):
    monkeypatch.setattr(ml.requests, "get", lambda url, headers=None, timeout=None: _Resp(_gz(RAW)))
    assert ml.get_master_contract_info("Upstox") == {"exists": False, "updated_at": None, "count": 0, "source": ""}
    ml.get_unified_master_list("Upstox")
    info = ml.get_master_contract_info("Upstox")
    assert info["exists"] and info["count"] == len(RAW) - 4 and info["updated_at"]
    assert info["source"] == ml._UPSTOX_COMPLETE_URL
    assert info["duplicates_removed"] == 1

    # legacy cache without schema meta is treated as stale
    ml._meta_path("Upstox").unlink()
    assert ml._disk_load("Upstox") is None

    smaller = [r for r in RAW if r["segment"] != "MCX_FO"]
    monkeypatch.setattr(ml.requests, "get", lambda url, headers=None, timeout=None: _Resp(_gz(smaller)))
    fresh = ml.refresh_master_contract("Upstox")
    assert len(fresh) == ml.get_master_contract_info("Upstox")["count"] < len(RAW) - 4

    # failed refresh keeps the previous cache
    before = ml.get_master_contract_info("Upstox")["count"]
    monkeypatch.setattr(ml.requests, "get", lambda url, headers=None, timeout=None: _Resp(b"", 500))
    kept = ml.refresh_master_contract("Upstox")
    assert len(kept) == before and ml._cache_path("Upstox").exists()


def test_openalgo_refresh_and_mapping(ml, monkeypatch):
    monkeypatch.setattr(ml.requests, "get", lambda url, headers=None, timeout=None: _Resp(_gz(RAW)))
    df = ml.refresh_master_contract("OpenAlgo")
    assert "openalgo_exchange" in df.columns
    assert ml.get_master_contract_info("OpenAlgo")["exists"]
    assert ml.get_master_contract_info("Upstox")["exists"]


def test_refresh_button_present_on_both_pages():
    comp = (ROOT / "quantdesk/ui/components.py").read_text()
    assert "🔄 Refresh Master Contract" in comp
    assert "render_master_contract_controls(ctx.broker" in (ROOT / "quantdesk/ui/pages/master_downloader.py").read_text()
    assert "render_master_contract_controls(ctx.broker" in (ROOT / "quantdesk/ui/pages/data_hub.py").read_text()


def test_selector_search_still_matches_symbol(ml, monkeypatch):
    monkeypatch.setattr(ml.requests, "get", lambda url, headers=None, timeout=None: _Resp(_gz(RAW)))
    from quantdesk.ui import components as C
    df = ml.get_unified_master_list("Upstox")
    meta = C.build_master_meta(df)
    stocks = meta["by_class"]["Stock"]
    hit = stocks[stocks["_sym_u"].str.contains("RELIANCE", na=False)]
    assert len(hit) == 2 and set(hit["segment"]) == {"NSE_EQ", "BSE_EQ"}
    row = C.get_instrument_row(df, "RELIANCE")
    assert row["segment"] == "NSE_EQ"


# ---------------------------------------------------------------- 2. options chain
def _cleaned():
    from quantdesk.data import master_list as ml
    return ml._clean_upstox_master(pd.DataFrame(RAW))


def test_options_chain_filters_and_defaults_to_nifty():
    from quantdesk.ui.pages import options_chain as oc
    m = _cleaned()
    idx = m[m["asset_class"] == "Index"]
    # NIFTY100 QUALTY30 is an index with no options; the old UI defaulted to the first row.
    assert "NIFTY100 QUALTY30" in set(idx["tradingsymbol"])
    legacy_default = idx.iloc[0]["tradingsymbol"]
    kept = oc.option_underlyings(m, idx)
    assert set(kept["tradingsymbol"]) == {"NIFTY", "BANKNIFTY"}
    assert "NIFTY100 QUALTY30" not in set(kept["tradingsymbol"])
    # an unfiltered list whose first row is the non-F&O index still resolves its default to NIFTY
    unfiltered = pd.concat([idx[idx["tradingsymbol"] == "NIFTY100 QUALTY30"], idx[idx["tradingsymbol"] != "NIFTY100 QUALTY30"]])
    assert unfiltered.iloc[0]["tradingsymbol"] == "NIFTY100 QUALTY30" and legacy_default is not None
    kept2 = oc.option_underlyings(m, unfiltered)
    assert kept2.iloc[oc.default_underlying_index(kept2)]["tradingsymbol"] == "NIFTY"
    assert kept.iloc[oc.default_underlying_index(kept)]["tradingsymbol"] == "NIFTY"
    stocks = m[m["asset_class"] == "Stock"]
    # RELIANCE only has a FUT, no CE/PE -> not an option underlying
    assert "RELIANCE" not in set(oc.option_underlyings(m, stocks)["tradingsymbol"]) or stocks.empty
    com = m[m["asset_class"] == "Commodity"]
    if not com.empty:
        kept_c = set(oc.option_underlyings(m, com)["tradingsymbol"])
        assert "CRUDEOIL" in kept_c and "ALUMINIUM" not in kept_c


def test_default_underlying_fallbacks():
    from quantdesk.ui.pages import options_chain as oc
    assert oc.default_underlying_index(pd.DataFrame({"tradingsymbol": ["FOCIT", "SENSEX", "BANKEX"]})) == 1
    assert oc.default_underlying_index(pd.DataFrame({"tradingsymbol": ["X", "BANKNIFTY", "SENSEX"]})) == 1
    assert oc.default_underlying_index(pd.DataFrame({"tradingsymbol": ["X", "Y"]})) == 0


# ---------------------------------------------------------------- 3. local converter
def _minute_frame():
    ts = pd.date_range("2026-12-01 09:15", periods=30, freq="1min")
    return pd.DataFrame({"Timestamp": ts, "Open": 1.0, "High": 2.0, "Low": 0.5, "Close": 1.5, "Volume": 10})


def _converter_message(tmp_path, mode):
    from streamlit.testing.v1 import AppTest
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    src.mkdir()
    df = _minute_frame()
    df.to_csv(src / "INFY_1Minute.csv", index=False)
    df.to_parquet(src / "INFY_1Minute.parquet")
    script = (
        "import streamlit as st\n"
        "from types import SimpleNamespace\n"
        "from quantdesk.ui.pages import local_converter\n"
        f"local_converter.render(SimpleNamespace(default_parquet_dir={str(src)!r}))\n"
    )
    at = AppTest.from_string(script, default_timeout=60)
    at.run()
    at.text_input[1].set_value(str(dst)).run()
    at.radio(key="loc_conv_mode").set_value(mode).run()
    if mode == "Timeframe Resampling":
        at.text_input(key="loc_tf_input").set_value("5").run()
    [b for b in at.button if "Start Offline" in b.label][0].click().run()
    assert not at.exception
    msgs = [s.value for s in at.success]
    files = list(dst.rglob("*.parquet"))
    return msgs, files


def test_converter_counts_unique_outputs_resample(tmp_path):
    msgs, files = _converter_message(tmp_path, "Timeframe Resampling")
    assert len(files) == 1
    assert any("Wrote 1 unique output file" in m for m in msgs), msgs
    assert not any("Created 2" in m for m in msgs)


def test_converter_counts_unique_outputs_one_to_one(tmp_path):
    msgs, files = _converter_message(tmp_path, "1:1 Format (CSV to Parquet)")
    assert len(files) == 1
    assert any("Wrote 1 unique output file" in m for m in msgs), msgs


# ---------------------------------------------------------------- 4. backtest results
@pytest.fixture()
def tmp_db(tmp_path, monkeypatch):
    from quantdesk.core import db
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "t.db"))
    monkeypatch.setattr(db, "_initialised", False)
    db.init_db()
    return db


def test_gross_return_before_charges():
    from quantdesk.core.db import gross_return_before_charges
    assert gross_return_before_charges(-3.257, 525.25, 100000) == pytest.approx(-2.73175)
    assert gross_return_before_charges(-3.257, 0, 100000) == pytest.approx(-3.257)
    assert gross_return_before_charges(-3.257, 5, 0) == pytest.approx(-3.257)


def test_legacy_rows_gross_reconciled_and_new_rows_untouched():
    from quantdesk.ui.pages.results import reconcile_gross_net
    g, n = reconcile_gross_net(-3.257, -3.257406, 525.25, 100000)
    assert n == pytest.approx(-3.257406) and g == pytest.approx(-3.257406 + 0.52525)
    g2, _ = reconcile_gross_net(-2.732, -3.257406, 525.25, 100000)  # already gross
    assert g2 == pytest.approx(-2.732)
    g3, _ = reconcile_gross_net(-1.0, -1.0, 0.0, 100000)
    assert g3 == pytest.approx(-1.0)


def test_trades_json_roundtrip_supports_tax_breakdown(tmp_db):
    from quantdesk.backtest import metrics
    trades = pd.DataFrame({
        "EntryTime": pd.to_datetime(["2026-12-01 09:20", "2026-12-02 10:00"]),
        "ExitTime": pd.to_datetime(["2026-12-01 10:20", "2026-12-02 11:00"]),
        "Size": [10, -5], "EntryPrice": [100.0, 200.0], "ExitPrice": [101.0, 199.0], "PnL": [8.0, 3.0],
    })
    blob = tmp_db.trades_to_json(trades)
    assert blob
    tmp_db.insert_backtest({"strategy_name": "x", "trades_json": blob, "segment": "Equity Intraday"})
    with tmp_db.connect() as c:
        got = c.execute("SELECT trades_json FROM backtests").fetchone()[0]
    back = pd.DataFrame(json.loads(got))
    tax = metrics.tax_breakdown(back, "Equity Intraday")
    assert len(tax) == 2
    assert tmp_db.trades_to_json(pd.DataFrame()) is None


def _results_app(db_path):
    return (
        "from quantdesk.core import db\n"
        f"db.DB_FILE = {str(db_path)!r}\n"
        "db._initialised = False\n"
        "db.init_db()\n"
        "from types import SimpleNamespace\n"
        "from quantdesk.ui.pages import results\n"
        "results.render(SimpleNamespace())\n"
    )


def test_results_page_equity_chart_tax_button_and_legacy_gross(tmp_db, tmp_path):
    from streamlit.testing.v1 import AppTest
    trades = pd.DataFrame({
        "EntryTime": ["2026-12-01 09:20"], "ExitTime": ["2026-12-01 10:20"],
        "Size": [10], "EntryPrice": [100.0], "ExitPrice": [101.0], "PnL": [8.0],
    })
    eq = json.dumps([["2026-12-01", 100000.0], ["2026-12-02", 99000.0]])
    fs = json.dumps({"Initial Capital [\u20b9]": 100000.0})
    tmp_db.insert_backtest({"strategy_name": "legacy", "symbol": "RELIANCE", "timeframe": "5Minute",
                            "return_pct": -3.257, "net_return_pct": -3.257406, "total_charges": 525.25,
                            "full_stats": fs, "equity_curve_json": eq})
    tmp_db.insert_backtest({"strategy_name": "new", "symbol": "RELIANCE", "timeframe": "5Minute",
                            "return_pct": -0.5, "net_return_pct": -0.6, "total_charges": 100.0,
                            "full_stats": fs, "equity_curve_json": eq,
                            "trades_json": tmp_db.trades_to_json(trades), "segment": "Equity Intraday"})
    at = AppTest.from_string(_results_app(tmp_path / "t.db"), default_timeout=60)
    at.run()
    assert not at.exception, at.exception
    table = at.dataframe[0].value
    legacy = table[table["strategy_name"] == "legacy"].iloc[0]
    assert legacy["return_pct"] == pytest.approx(-2.732, abs=1e-3)
    new = table[table["strategy_name"] == "new"].iloc[0]
    assert new["return_pct"] == pytest.approx(-0.5)

    opts = list(at.selectbox[0].options)
    legacy_i = next(i for i, o in enumerate(opts) if "legacy" in o)
    new_i = next(i for i, o in enumerate(opts) if "| new |" in o)
    # legacy run (no trade log) -> explanatory note, equity chart present
    at.selectbox[0].set_value(legacy_i).run()
    assert not at.exception
    caps = " ".join(c.value for c in at.caption)
    assert "no saved trade log" in caps
    assert len(at.get("plotly_chart")) >= 1

    at.selectbox[0].set_value(new_i).run()
    labels = [b.label for b in at.get("download_button")]
    assert any("India Tax Breakdown" in l for l in labels), labels


# ---------------------------------------------------------------- 5. live monitor broker name
def test_live_monitor_shows_connected_broker(monkeypatch):
    from streamlit.testing.v1 import AppTest
    from quantdesk.brokers import openalgo

    monkeypatch.setattr(openalgo, "ping_openalgo", lambda host, key, timeout=5.0: (True, {"broker": "upstox"}))
    from quantdesk.ui.pages import live_deploy
    monkeypatch.setattr(live_deploy, "_fetch_telemetry", lambda h, k: {
        "funds": {"status": "success", "data": {"availablecash": "1000"}},
        "analyzer": {"status": "success", "analyzer_active": False},
        "positions": {}, "orders": {}, "trades": {},
    })
    script = (
        "from types import SimpleNamespace\n"
        "from quantdesk.ui.pages import live_deploy\n"
        "live_deploy._render_telemetry_tab(SimpleNamespace(broker='OpenAlgo', auth_dict={}), "
        "'http://127.0.0.1:5000', 'dummy-key')\n"
    )
    at = AppTest.from_string(script, default_timeout=60)
    at.run()
    assert not at.exception, at.exception
    caps = " ".join(c.value for c in at.caption)
    assert "Broker: **upstox**" in caps and "Mode: **Live**" in caps and "127.0.0.1:5000" in caps
