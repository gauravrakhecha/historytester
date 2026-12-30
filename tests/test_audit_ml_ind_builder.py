"""Regression & deep audit tests for ML Pattern Finder, Technical Indicators / Plotter,
and No-Code Strategy Builder.
"""
from __future__ import annotations

import tempfile
import warnings
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
import ta
from backtesting import Backtest
from scipy.stats import linregress
from streamlit.testing.v1 import AppTest

from quantdesk.backtest.metrics import enrich_trades
from quantdesk.ml.patterns import _sort_by_time_safe, mine_patterns
from quantdesk.strategy.codegen import build_strategy_code
from quantdesk.strategy.compiler import compile_strategy
from quantdesk.strategy.indicators import (
    INDICATOR_PARAM_SPECS,
    INDICATOR_TYPES,
    atr_safe,
    compute_custom_formula,
    lr_slope_vec,
    r2_vec,
    ratio_to_sma_vec,
    ret_n_vec,
    rolling_stat_vec,
    series_math_vec,
    shift_vec,
    zscore_vec,
)
from quantdesk.strategy.models import RiskManagement, StrategyConfig, output_columns_for, safe_name

warnings.filterwarnings("ignore")


def _sample_ohlcv(n: int = 120, seed: int = 42) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2026-01-01 09:15", periods=n, freq="5min")
    steps = rng.normal(0.05, 1.2, size=n) + 0.5 * np.sin(np.linspace(0, 10, n))
    close = np.maximum(20.0, 100.0 + np.cumsum(steps))
    open_ = np.r_[close[0], close[:-1]]
    high = np.maximum(open_, close) + rng.uniform(0.2, 1.0, size=n)
    low = np.maximum(1.0, np.minimum(open_, close) - rng.uniform(0.2, 1.0, size=n))
    vol = rng.integers(500, 10000, size=n).astype(float)
    return pd.DataFrame({"Open": open_, "High": high, "Low": low, "Close": close, "Volume": vol}, index=idx)


def _default_ind(ind_type: str, name: str = "IND") -> dict:
    params = {k: default for k, _kind, default, _extra in INDICATOR_PARAM_SPECS.get(ind_type, [])}
    ind = {"name": name, "type": ind_type, "source": "Close", "params": params}
    if ind_type == "Series Math":
        ind["rhs"] = "Open"
    elif ind_type == "Custom Formula":
        ind["formula"] = "(Close - Open) / atr(14)"
    elif ind_type == "Pine Script":
        from quantdesk.strategy.pine.engine import inspect_script, pine_output_columns
        from quantdesk.strategy.pine.examples import get_example

        sc = get_example("Dual EMA Cross")
        info = inspect_script(sc)
        ind["script"] = sc
        ind["params"] = {s["key"]: s["defval"] for s in info.inputs}
        ind["outputs"] = [o["title"] for o in info.outputs]
        ind["output_columns"] = pine_output_columns(name, ind["outputs"])
    return ind


def _run_indicator(ind: dict, df: pd.DataFrame):
    cfg = StrategyConfig(
        indicators=[ind],
        buy_rules=[{"logic": "IF", "var1": "Close", "operator": ">", "var2": "Open", "is_num": False}],
        sell_rules=[{"logic": "IF", "var1": "Close", "operator": "<", "var2": "Open", "is_num": False}],
    )
    cls = compile_strategy(build_strategy_code(cfg))
    return Backtest(df, cls, cash=1_000_000, finalize_trades=True).run()["_strategy"]


# ============================================================================
# 1. Technical Indicators — short-series safety, param bounds, causality, math
# ============================================================================


@pytest.mark.parametrize("ind_type", [t for t in INDICATOR_TYPES if t not in ("Hurst Exponent", "HMM Regime")])
def test_all_indicators_safe_on_short_datasets(ind_type: str):
    """No indicator should crash with IndexError/AttributeError when len(df) < period."""
    df_short = _sample_ohlcv(8)
    ind = _default_ind(ind_type)
    strat = _run_indicator(ind, df_short)
    for col in output_columns_for(ind):
        arr = np.asarray(getattr(strat, safe_name(col)), dtype="float64")
        assert len(arr) == len(df_short)
        assert not np.isinf(arr).any(), f"{ind_type} produced inf on short data"


def test_indicator_param_bounds_and_zero_guards():
    for k, _kind, _default, extra in INDICATOR_PARAM_SPECS["MACD"]:
        assert extra.get("min", 0) >= 1, f"MACD.{k} must enforce min >= 1"
    for ind_type in ("Linear Regression Slope", "R-Squared"):
        assert INDICATOR_PARAM_SPECS[ind_type][0][3]["min"] >= 2
    s = pd.Series([0.0, 10.0, 20.0, 0.0, 5.0])
    assert not np.isinf(ret_n_vec(s, 1)).any()
    assert np.isnan(lr_slope_vec(s, 1)).all()
    assert np.isnan(r2_vec(s, 1)).all()
    assert np.isnan(atr_safe(s + 1, s, s, 14)).all()


@pytest.mark.parametrize("period", [1, 2, 7, 14])
def test_atr_safe_matches_ta_when_len_equals_period(period: int):
    """ta ATR is valid at len == period; the short-data guard must be len < period, not <=."""
    n = period
    close = np.linspace(100.0, 100.0 + n, n)
    high = close + 1.0
    low = close - 1.0
    expected = ta.volatility.average_true_range(
        pd.Series(high, dtype="float64"),
        pd.Series(low, dtype="float64"),
        pd.Series(close, dtype="float64"),
        period,
    ).to_numpy(dtype="float64")
    got = atr_safe(high, low, close, period)
    np.testing.assert_allclose(got, expected, equal_nan=True)
    assert np.isfinite(got[-1])

    short_n = period - 1
    if short_n == 0:
        short_high = short_low = short_close = np.array([], dtype="float64")
    else:
        short_close = np.linspace(100.0, 100.0 + short_n, short_n)
        short_high = short_close + 1.0
        short_low = short_close - 1.0
    short = atr_safe(short_high, short_low, short_close, period)
    assert len(short) == short_n
    assert np.isnan(short).all()


def test_custom_formula_single_arg_min_max_is_causal():
    """1-arg min(Close)/max(Close) must use expanding window, not full-series lookahead."""
    env1 = {"Close": np.array([10.0, 12.0, 11.0, 15.0, 100.0])}
    env2 = {"Close": np.array([10.0, 12.0, 11.0, 15.0, 1.0])}
    max1 = compute_custom_formula("max(Close)", env1)
    max2 = compute_custom_formula("max(Close)", env2)
    min1 = compute_custom_formula("min(Close)", env1)
    min2 = compute_custom_formula("min(Close)", env2)
    np.testing.assert_allclose(max1[:4], max2[:4])
    np.testing.assert_allclose(min1[:4], min2[:4])
    np.testing.assert_allclose(max1, [10.0, 12.0, 12.0, 15.0, 100.0])
    np.testing.assert_allclose(min2, [10.0, 10.0, 10.0, 10.0, 1.0])


def test_indicators_match_independent_reference_math():
    df = _sample_ohlcv(120)
    c = df["Close"].reset_index(drop=True)
    h = df["High"].reset_index(drop=True)
    l_ = df["Low"].reset_index(drop=True)
    o = df["Open"].reset_index(drop=True)

    np.testing.assert_allclose(_run_indicator(_default_ind("SMA"), df).IND, c.rolling(14).mean(), equal_nan=True)
    np.testing.assert_allclose(_run_indicator(_default_ind("EMA"), df).IND, ta.trend.ema_indicator(c, 14), equal_nan=True)
    np.testing.assert_allclose(_run_indicator(_default_ind("RSI"), df).IND, ta.momentum.rsi(c, 14), equal_nan=True)

    ref_slope = c.rolling(14).apply(lambda x: linregress(np.arange(len(x)), x).slope, raw=True)
    ref_r2 = c.rolling(14).apply(lambda x: linregress(np.arange(len(x)), x).rvalue ** 2, raw=True)
    np.testing.assert_allclose(lr_slope_vec(c, 14), ref_slope, atol=1e-10, equal_nan=True)
    np.testing.assert_allclose(r2_vec(c, 14), ref_r2, atol=1e-10, equal_nan=True)

    don = _run_indicator(_default_ind("Donchian Channels"), df)
    np.testing.assert_allclose(don.IND_upper, h.rolling(20).max(), equal_nan=True)
    np.testing.assert_allclose(don.IND_lower, l_.rolling(20).min(), equal_nan=True)
    np.testing.assert_allclose(ratio_to_sma_vec(c, 20), c / c.rolling(20).mean(), equal_nan=True)
    np.testing.assert_allclose(zscore_vec(c, 50), (c - c.rolling(50).mean()) / c.rolling(50).std(ddof=0), equal_nan=True)
    np.testing.assert_allclose(shift_vec(c, 3), c.shift(3), equal_nan=True)
    np.testing.assert_allclose(series_math_vec(c, o, "pct_diff"), (c - o) / o * 100.0, equal_nan=True)
    np.testing.assert_allclose(rolling_stat_vec(c, 20, "std"), c.rolling(20).std(ddof=0), equal_nan=True)


# ============================================================================
# 2. No-Code Strategy Builder — signals, range zones, lot sizing, ATR stop
# ============================================================================


def test_range_zone_tighten_trailing_stop_actually_tightens():
    """Tighten Trailing Stop must take min(base_trail, zone_tight_sl), not max()."""
    idx = pd.date_range("2026-01-01 09:15", periods=10, freq="5min")
    c = np.array([100.0, 100.0, 101.0, 102.0, 105.0, 103.5, 103.0, 102.0, 101.5, 101.0])
    df = pd.DataFrame({"Open": c, "High": c, "Low": c, "Close": c, "Volume": np.full(10, 1000.0)}, index=idx)
    cfg = StrategyConfig(
        buy_rules=[{"logic": "IF", "var1": "Close", "operator": ">", "var2": 100.5, "is_num": True}],
        sell_rules=[],
        range_zones=[
            {"indicator": "Close", "min_val": 90.0, "max_val": 200.0, "label": "Tight", "action": "Tighten Trailing Stop", "tight_pct": 1.0}
        ],
        risk_management=RiskManagement(mode="Trailing Stop Loss (%)", trail_pct=5.0),
    )
    stats = Backtest(df, compile_strategy(build_strategy_code(cfg)), cash=100_000, finalize_trades=True).run()
    # Peak at bar 4 (105), bar 5 drops to 103.5 (-1.43% > 1.0% tight stop) -> closes on bar 6.
    assert int(stats["_trades"].iloc[0]["ExitBar"]) == 6


def test_risk_pct_sizing_respects_lot_size_when_equity_capped():
    """Equity cap in Risk % of Equity per Trade must round down to a multiple of lot_size."""
    idx = pd.date_range("2026-01-01 09:15", periods=10, freq="5min")
    c = np.array([100.0, 100.0, 101.0, 102.0, 105.0, 106.0, 107.0, 108.0, 109.0, 110.0])
    df = pd.DataFrame({"Open": c, "High": c, "Low": c, "Close": c, "Volume": np.full(10, 1000.0)}, index=idx)
    cfg = StrategyConfig(
        buy_rules=[{"logic": "IF", "var1": "Close", "operator": ">", "var2": 100.5, "is_num": True}],
        sell_rules=[],
        risk_management=RiskManagement(mode="Static % Stop Loss / Take Profit", sl_pct=0.5, tp_pct=5.0, risk_pct=10.0),
        pos_size_type="Risk % of Equity per Trade",
        lot_size=50,
    )
    stats = Backtest(df, compile_strategy(build_strategy_code(cfg)), cash=12_345, finalize_trades=True).run()
    sizes = list(stats["_trades"]["Size"])
    assert sizes and all(s % 50 == 0 for s in sizes), f"Expected multiples of 50, got {sizes}"


def test_atr_stop_loss_does_not_crash_on_short_dataset():
    df_short = _sample_ohlcv(8)
    cfg = StrategyConfig(
        buy_rules=[{"logic": "IF", "var1": "Close", "operator": ">", "var2": "Open", "is_num": False}],
        sell_rules=[],
        risk_management=RiskManagement(mode="ATR Stop Loss (Volatility)", atr_period=14, atr_stop_mult=2.0),
    )
    stats = Backtest(df_short, compile_strategy(build_strategy_code(cfg)), cash=100_000, finalize_trades=True).run()
    assert stats is not None


# ============================================================================
# 3. ML Pattern Finder — lookahead bias, train/test leakage, inf, mixed tz
# ============================================================================


def test_enrich_trades_has_no_1bar_lookahead_bias():
    """enrich_trades must sample signal bar (EntryBar - 1) under default trade_on_close=False."""
    idx = pd.date_range("2026-01-01 09:15", periods=12, freq="5min")
    close = np.array([98, 99, 100, 102, 150, 103, 101, 100, 98, 97, 99, 101], dtype=float)
    df = pd.DataFrame({"Open": np.r_[close[0], close[:-1]], "High": close + 1, "Low": close - 1, "Close": close, "Volume": np.full(12, 1000.0)}, index=idx)
    cfg = StrategyConfig(
        buy_rules=[{"logic": "IF", "var1": "Close", "operator": "Crosses Above", "var2": 100.0, "is_num": True}],
        sell_rules=[{"logic": "IF", "var1": "Close", "operator": "Crosses Below", "var2": 100.0, "is_num": True}],
    )
    stats = Backtest(df, compile_strategy(build_strategy_code(cfg)), cash=100_000, finalize_trades=True).run()
    enriched = enrich_trades(stats["_trades"].copy(), stats["_strategy"], ["Close"])
    # Signal fires on bar 3 (Close=102), fills on bar 4 (Close=150). Entry_Close must be 102.0, not 150.0.
    assert int(enriched.iloc[0]["EntryBar"]) == 4
    assert float(enriched.iloc[0]["Entry_Close"]) == 102.0


def test_mine_patterns_zscore_has_no_train_test_leakage():
    """Altering ONLY future OOS test rows must not change the Decision Tree mined on train."""
    rng = np.random.default_rng(7)
    n = 120
    t_idx = pd.date_range("2026-01-01", periods=n, freq="h")
    train_vals = rng.normal(100, 2, 84)
    rets = rng.choice([-0.01, 0.02], size=n)
    df_a = pd.DataFrame({"EntryTime": t_idx, "ReturnPct": rets, "Entry_Close": np.r_[train_vals, rng.normal(5000, 10, 36)], "Source": "REL"})
    df_b = pd.DataFrame({"EntryTime": t_idx, "ReturnPct": rets, "Entry_Close": np.r_[train_vals, rng.normal(100, 2, 36)], "Source": "REL"})
    out_a = mine_patterns(df_a, ["Close"], "Win (Return > 0)", min_trades=20, raw_features=["Close"])
    out_b = mine_patterns(df_b, ["Close"], "Win (Return > 0)", min_trades=20, raw_features=["Close"])
    assert out_a["error"] is None and out_b["error"] is None
    assert out_a["tree_text"] == out_b["tree_text"]


def test_mine_patterns_handles_inf_and_mixed_tz_entry_times():
    rng = np.random.default_rng(9)
    n = 80
    t1 = pd.date_range("2026-01-01", periods=40, freq="h", tz="Asia/Kolkata")
    t2 = pd.date_range("2026-01-03", periods=40, freq="h")  # tz-naive
    vals = rng.normal(0, 1, n)
    vals[3] = np.inf
    vals[17] = -np.inf
    df = pd.concat([
        pd.DataFrame({"EntryTime": t1, "ReturnPct": rng.choice([-0.01, 0.02], 40), "Entry_z": vals[:40], "Source": "A"}),
        pd.DataFrame({"EntryTime": t2, "ReturnPct": rng.choice([-0.01, 0.02], 40), "Entry_z": vals[40:], "Source": "B"}),
    ], ignore_index=True)
    out = mine_patterns(df, ["z"], "Win (Return > 0)", min_trades=20)
    assert out["error"] is None


def test_sort_by_time_safe_treats_naive_timestamps_as_ist():
    """Naive IST 09:15 must sort before aware 10:00 IST; treating naive as UTC would reverse that."""
    df = pd.DataFrame(
        {
            "EntryTime": [
                pd.Timestamp("2024-01-02 10:00:00", tz="Asia/Kolkata"),
                pd.Timestamp("2024-01-02 09:15:00"),  # naive exchange-local IST
            ],
            "label": ["aware_later", "naive_earlier"],
        }
    )
    out = _sort_by_time_safe(df, "EntryTime")
    assert list(out["label"]) == ["naive_earlier", "aware_later"]


# ============================================================================
# 4. UI AppTest regressions — Plotter & ML Pattern Finder
# ============================================================================


def test_plotter_chart_engine_toggle_and_short_signals(tmp_path, monkeypatch):
    csv_path = tmp_path / "sample.csv"
    df = _sample_ohlcv(120)
    df.reset_index().rename(columns={"index": "Timestamp"}).to_csv(csv_path, index=False)

    cfg = StrategyConfig(
        buy_rules=[{"logic": "IF", "var1": "Close", "operator": "<", "var2": "Open", "is_num": False}],
        sell_rules=[{"logic": "IF", "var1": "Close", "operator": ">", "var2": "Open", "is_num": False}],
        risk_management=RiskManagement(strat_dir="Short Only"),
    )
    code = build_strategy_code(cfg)

    app_code = f"""
import pandas as pd, streamlit as st
from types import SimpleNamespace
from quantdesk.ui.pages import plotter

plotter.get_download_history = lambda: pd.DataFrame([{{
    "symbol": "TEST", "interval": "5m", "start_date": "2026-01-01",
    "end_date": "2026-01-02", "file_path": {str(csv_path)!r},
}}])
if "custom_strategy_code" not in st.session_state:
    st.session_state["custom_strategy_code"] = {code!r}
    st.session_state["indicators"] = []
plotter.render(SimpleNamespace(default_parquet_dir={str(tmp_path)!r}))
"""
    at = AppTest.from_string(app_code, default_timeout=30).run()
    assert not at.exception
    [b for b in at.button if "Generate Signal Sheet" in b.label][0].click().run()
    assert not at.exception
    sheet = at.session_state["plotter_sheet"]
    trades = sheet["trades"]
    out_df = sheet["out_df"]
    assert not trades.empty and (trades["Size"] < 0).all()
    # Short entry bar must be marked as Sell_Signal, not Buy_Signal
    first_eb = int(trades.iloc[0]["EntryBar"])
    assert int(out_df.iloc[first_eb]["Sell_Signal"]) == 1

    # Toggling Chart Engine to Plotly must switch rendered subheader immediately
    at.radio(key="plotter_chart_engine").set_value("Plotly").run()
    assert any("Plotly" in sh.value for sh in at.subheader)

    # Updating compiled strategy code invalidates stale sheet
    at.session_state["custom_strategy_code"] = code + "\n# v2"
    at.run()
    assert not at.success


def test_ml_finder_ui_empty_folder_and_empty_features(tmp_path):
    csv_path = tmp_path / "sample.csv"
    df = _sample_ohlcv(120)
    df.reset_index().rename(columns={"index": "Timestamp"}).to_csv(csv_path, index=False)
    empty_dir = tmp_path / "empty_sub"
    empty_dir.mkdir()

    cfg = StrategyConfig(
        buy_rules=[{"logic": "IF", "var1": "Close", "operator": ">", "var2": "Open", "is_num": False}],
        sell_rules=[{"logic": "IF", "var1": "Close", "operator": "<", "var2": "Open", "is_num": False}],
    )
    code = build_strategy_code(cfg)

    app_code = f"""
import pandas as pd, streamlit as st
from types import SimpleNamespace
from quantdesk.ui.pages import ml_finder

ml_finder.get_download_history = lambda: pd.DataFrame([{{
    "symbol": "TEST", "interval": "5m", "start_date": "2026-01-01",
    "end_date": "2026-01-02", "file_path": {str(csv_path)!r},
}}])
if "custom_strategy_code" not in st.session_state:
    st.session_state["custom_strategy_code"] = {code!r}
    st.session_state["indicators"] = []
ml_finder.render(SimpleNamespace(default_parquet_dir={str(empty_dir)!r}))
"""
    at = AppTest.from_string(app_code, default_timeout=30).run()
    assert not at.exception

    # Bulk mode with existing empty folder must show a clear warning
    at.radio[0].set_value("Bulk Folder Aggregation").run()
    assert any("No Parquet/CSV datasets found" in w.value for w in at.warning)

    # Single mode with empty feature selection must error clearly without running backtests
    at.radio[0].set_value("Single Dataset").run()
    at.multiselect[0].set_value([]).run()
    [b for b in at.button if "Mine Strategy" in b.label][0].click().run()
    assert any("Select at least one indicator/feature" in e.value for e in at.error)
