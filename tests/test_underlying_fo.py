"""Underlying-driven index options and futures backtests on real contract candles."""
from __future__ import annotations

from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from quantdesk.backtest.options_premium import select_strike
from quantdesk.backtest.underlying_fo import (
    ModelledPremiumError,
    UnderlyingFoConfig,
    reject_modelled_source,
    run_underlying_fo_backtest,
)
from quantdesk.costs.india import compute_trade_charges
from quantdesk.costs.instruments import charge_segment_for
from quantdesk.costs.reference import lot_size, strike_step
from quantdesk.data.option_premiums import PremiumStore


DAY = "2025-06-04"
EXPIRY = date(2025, 6, 5)


def _minutes(start="09:20", count=40, price_fn=None):
    idx = pd.date_range(pd.Timestamp(f"{DAY} {start}"), periods=count, freq="min")
    rows = []
    for i, ts in enumerate(idx):
        o, h, l, c = price_fn(i, ts) if price_fn else (22100.0, 22102.0, 22098.0, 22100.0)
        rows.append((o, h, l, c))
    frame = pd.DataFrame(rows, index=idx, columns=["open", "high", "low", "close"])
    frame["volume"] = 1.0
    return frame


def _write_option(store, strike, right, frame):
    out = frame.reset_index().rename(columns={"index": "time"})
    if "time" not in out.columns:
        out = frame.reset_index()
        out = out.rename(columns={out.columns[0]: "time"})
    store.write_contract("NIFTY", EXPIRY, strike, right, out)


def _option_path(under, premium=120.0, drift=0.0):
    close = premium + np.arange(len(under)) * drift
    frame = pd.DataFrame(
        {
            "open": close,
            "high": close + 1.0,
            "low": close - 1.0,
            "close": close,
            "volume": 10.0,
        },
        index=under.index,
    )
    return frame


def test_reject_modelled_and_black_scholes_sources():
    class BlackScholesPremiums:
        modelled = True

    with pytest.raises(ModelledPremiumError):
        reject_modelled_source(BlackScholesPremiums())
    with pytest.raises(ModelledPremiumError):
        reject_modelled_source(None, use_modelled=True)
    src = Path(__file__).resolve().parent.parent / "quantdesk" / "backtest" / "underlying_fo.py"
    text = src.read_text(encoding="utf-8").lower()
    assert "def black_scholes" not in text
    assert "norm.cdf" not in text


def test_underlying_stop_exits_on_real_option_candles(tmp_path):
    def under_px(i, _ts):
        # Drift down so a 20-point underlying SL is hit after entry.
        px = 22100.0 - i * 3.0
        return (px, px + 1.0, px - 1.0, px)

    under = _minutes(price_fn=under_px)
    store = PremiumStore(tmp_path / "prem")
    store.write_expiries("NIFTY", [EXPIRY])
    step = strike_step("NIFTY", date(2025, 6, 4))
    # Signal at first bar, fill on next bar. Spot ~ 22097.
    fill_spot = float(under["open"].iloc[1])
    strike = select_strike(fill_spot, 1, "ATM", step)
    option = _option_path(under, premium=150.0, drift=-0.4)
    _write_option(store, strike, "CE", option)

    signals = pd.DataFrame({"time": [under.index[0]], "direction": [1]})
    cfg = UnderlyingFoConfig(
        symbol="NIFTY",
        instrument="options",
        strike="ATM",
        min_days=0,
        sl_mode="points",
        sl_value=20.0,
        tgt_value=0.0,
        trail_value=0.0,
        slippage=0.0,
        entry_on_next_bar=True,
        use_signal_exit=False,
    )
    result = run_underlying_fo_backtest(under, signals, config=cfg, premium_store=store)
    assert result.metrics["n"] == 1
    trade = result.trades.iloc[0]
    assert trade["exit_reason"] == "underlying_sl"
    assert trade["underlying_entry"] == pytest.approx(float(under["open"].iloc[1]))
    assert trade["underlying_exit"] <= trade["underlying_entry"] - 20.0 + 1e-6
    # Fill prices come from the real option path, not a model.
    entry_ts = pd.Timestamp(trade["entry_time"])
    exit_ts = pd.Timestamp(trade["exit_time"])
    assert trade["derivative_entry"] == pytest.approx(float(option.loc[entry_ts, "open"]))
    assert trade["derivative_exit"] == pytest.approx(float(option.loc[exit_ts, "close"])) or trade[
        "derivative_exit"
    ] == pytest.approx(float(option.loc[exit_ts, "open"]))
    lots = lot_size("NIFTY", date(2025, 6, 4), expiry=EXPIRY)
    assert int(trade["lot"]) == int(lots)
    buy = float(trade["derivative_entry"]) * lots
    sell = float(trade["derivative_exit"]) * lots
    expected = compute_trade_charges(
        charge_segment_for("NIFTY", date(2025, 6, 4), derivative="options"),
        buy, sell, trade_date=date(2025, 6, 4),
    )["total"]
    assert trade["charges"] == pytest.approx(expected)
    assert trade["pnl"] == pytest.approx(trade["gross"] - trade["charges"])


def test_missing_option_contract_is_skipped_with_warning(tmp_path):
    under = _minutes()
    store = PremiumStore(tmp_path / "prem")
    store.write_expiries("NIFTY", [EXPIRY])
    signals = pd.DataFrame({"time": [under.index[0]], "direction": [1]})
    cfg = UnderlyingFoConfig(symbol="NIFTY", min_days=0, sl_value=10.0, entry_on_next_bar=True)
    result = run_underlying_fo_backtest(under, signals, config=cfg, premium_store=store)
    assert result.metrics["n"] == 0
    assert result.skipped
    assert any("missing" in (w.lower()) or "skipped" in w.lower() for w in result.warnings + [s["message"] for s in result.skipped])


def test_modelled_flag_is_rejected(tmp_path):
    under = _minutes()
    store = PremiumStore(tmp_path / "prem")
    signals = pd.DataFrame({"time": [under.index[0]], "direction": [1]})
    with pytest.raises(ModelledPremiumError):
        run_underlying_fo_backtest(
            under, signals, config=UnderlyingFoConfig(), premium_store=store, use_modelled=True
        )


def test_futures_fill_uses_real_futures_candles_and_lot_charges():
    def under_px(i, _ts):
        px = 22100.0 + i * 4.0
        return (px, px + 1.0, px - 1.0, px)

    under = _minutes(price_fn=under_px)
    fut = under.copy()
    fut["open"] = fut["open"] + 25.0
    fut["high"] = fut["high"] + 25.0
    fut["low"] = fut["low"] + 25.0
    fut["close"] = fut["close"] + 25.0
    signals = pd.DataFrame({"time": [under.index[0]], "direction": [1]})
    cfg = UnderlyingFoConfig(
        symbol="NIFTY",
        instrument="futures",
        sl_mode="points",
        sl_value=0.0,
        tgt_mode="points",
        tgt_value=20.0,
        entry_on_next_bar=True,
        use_signal_exit=False,
        slippage=0.5,
    )
    result = run_underlying_fo_backtest(
        under, signals, config=cfg, futures_candles=fut, futures_expiry=EXPIRY
    )
    assert result.metrics["n"] == 1
    trade = result.trades.iloc[0]
    assert trade["exit_reason"] == "underlying_tgt"
    entry_ts = pd.Timestamp(trade["entry_time"])
    assert trade["derivative_entry"] == pytest.approx(float(fut.loc[entry_ts, "open"]))
    lots = lot_size("NIFTY", date(2025, 6, 4), expiry=EXPIRY)
    assert int(trade["lot"]) == int(lots)
    buy = (float(trade["derivative_entry"]) + 0.5) * lots
    sell = (float(trade["derivative_exit"]) - 0.5) * lots
    expected = compute_trade_charges(
        charge_segment_for("NIFTY", date(2025, 6, 4), derivative="futures"),
        buy, sell, trade_date=date(2025, 6, 4),
    )["total"]
    assert trade["charges"] == pytest.approx(expected)


def test_dual_mode_derivative_hard_stop(tmp_path):
    under = _minutes()  # flat underlying so underlying SL does not fire
    store = PremiumStore(tmp_path / "prem")
    store.write_expiries("NIFTY", [EXPIRY])
    fill_spot = float(under["open"].iloc[1])
    strike = select_strike(fill_spot, 1, "ATM", strike_step("NIFTY", date(2025, 6, 4)))
    option = _option_path(under, premium=100.0, drift=-3.0)
    _write_option(store, strike, "CE", option)
    signals = pd.DataFrame({"time": [under.index[0]], "direction": [1]})
    cfg = UnderlyingFoConfig(
        symbol="NIFTY",
        min_days=0,
        sl_value=0.0,
        tgt_value=0.0,
        dual_mode=True,
        derivative_stop_pct=0.10,
        entry_on_next_bar=True,
        use_signal_exit=False,
    )
    result = run_underlying_fo_backtest(under, signals, config=cfg, premium_store=store)
    assert result.metrics["n"] == 1
    assert result.trades.iloc[0]["exit_reason"] == "derivative_stop"


def test_trailing_stop_on_underlying_points(tmp_path):
    def under_px(i, _ts):
        # Rally then give back 30 points.
        if i < 10:
            px = 22100.0 + i * 5.0
        else:
            px = 22100.0 + 9 * 5.0 - (i - 9) * 8.0
        return (px, px + 1.0, px - 1.0, px)

    under = _minutes(count=30, price_fn=under_px)
    store = PremiumStore(tmp_path / "prem")
    store.write_expiries("NIFTY", [EXPIRY])
    fill_spot = float(under["open"].iloc[1])
    strike = select_strike(fill_spot, 1, "ATM", strike_step("NIFTY", date(2025, 6, 4)))
    _write_option(store, strike, "CE", _option_path(under, premium=130.0, drift=0.2))
    signals = pd.DataFrame({"time": [under.index[0]], "direction": [1]})
    cfg = UnderlyingFoConfig(
        symbol="NIFTY",
        min_days=0,
        sl_value=0.0,
        tgt_value=0.0,
        trail_mode="points",
        trail_value=20.0,
        entry_on_next_bar=True,
        use_signal_exit=False,
    )
    result = run_underlying_fo_backtest(under, signals, config=cfg, premium_store=store)
    assert result.metrics["n"] == 1
    assert result.trades.iloc[0]["exit_reason"] == "underlying_trail"


def test_options_require_real_store():
    under = _minutes()
    signals = pd.DataFrame({"time": [under.index[0]], "direction": [1]})
    with pytest.raises(ModelledPremiumError):
        run_underlying_fo_backtest(under, signals, config=UnderlyingFoConfig(instrument="options"))
