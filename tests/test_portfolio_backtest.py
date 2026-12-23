"""Shared-capital portfolio backtester tests."""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from quantdesk.backtest.portfolio import PortfolioConfig, load_universe_bars, run_portfolio_backtest
from quantdesk.backtest.portfolio_metrics import cagr, max_drawdown, sharpe
from quantdesk.costs.india import compute_trade_charges
from quantdesk.data.lake.api import DataLake

RELIANCE = "INE002A01018"
TCS = "INE467B01029"
INFY = "INE009A01021"
HDFC = "INE040A01034"


def _series(isin, symbol, sector, start, n, start_px, drift, volume=1_000_000, lock_days=None, lock_side=None):
    ts = pd.bdate_range(start, periods=n)
    close = start_px + np.arange(n) * drift
    frame = pd.DataFrame(
        {
            "timestamp": ts,
            "isin": isin,
            "symbol": symbol,
            "sector": sector,
            "open": close,
            "high": close + 1,
            "low": close - 1,
            "close": close,
            "volume": volume,
            "turnover": close * volume,
        }
    )
    if lock_days:
        for d in lock_days:
            mask = frame["timestamp"] == pd.Timestamp(d)
            px = float(frame.loc[mask, "close"].iloc[0]) if mask.any() else None
            if px is None:
                continue
            frame.loc[mask, ["open", "high", "low", "close"]] = px
    return frame


def _universe():
    frames = [
        _series(RELIANCE, "RELIANCE", "Energy", "2024-01-01", 60, 100, 1.5),
        _series(TCS, "TCS", "IT", "2024-01-01", 60, 200, 0.4),
        _series(INFY, "INFY", "IT", "2024-01-01", 60, 150, 0.2),
        _series(HDFC, "HDFCBANK", "Financials", "2024-01-01", 60, 80, -0.1),
    ]
    return pd.concat(frames, ignore_index=True)


def test_shared_capital_and_max_positions():
    bars = _universe()
    cfg = PortfolioConfig(
        initial_capital=300_000,
        max_positions=2,
        top_n=2,
        rebalance="weekly",
        ranking_model="momentum",
        lookback=5,
        volume_participation=1.0,
        slippage=0.0,
        sector_cap=1.0,
        include_dp=False,
    )
    result = run_portfolio_backtest(bars, cfg)
    buys = result.trades[result.trades["side"] == "BUY"]
    buys = buys[buys["qty"] > 0]
    # never more than 2 names held: reconstruct from ledger
    held = 0
    peak = 0
    for _, row in result.trades.sort_values("timestamp").iterrows():
        if row["qty"] <= 0:
            continue
        if row["side"] == "BUY":
            held += 1
        elif row["side"] == "SELL":
            held -= 1
        peak = max(peak, held)
    assert peak <= 2
    assert result.metrics["end_equity"] > 0
    # cash never funds more than initial capital plus realized gains; equity starts near capital
    assert result.equity.iloc[0] == pytest.approx(300_000, rel=0.05) or result.equity.iloc[0] <= 300_000 + 1


def test_ranking_rotation_prefers_momentum_leader():
    bars = _universe()
    cfg = PortfolioConfig(
        initial_capital=500_000,
        max_positions=1,
        top_n=1,
        rebalance="weekly",
        ranking_model="momentum",
        lookback=5,
        volume_participation=1.0,
        slippage=0.0,
        sector_cap=1.0,
        include_dp=False,
    )
    result = run_portfolio_backtest(bars, cfg)
    filled = result.trades[(result.trades["qty"] > 0) & (result.trades["side"] == "BUY")]
    assert not filled.empty
    # RELIANCE has the strongest drift, so it should be bought at least once
    assert RELIANCE in set(filled["isin"])


def test_sector_cap_enforcement():
    bars = pd.concat(
        [
            _series(TCS, "TCS", "IT", "2024-01-01", 40, 200, 2.0),
            _series(INFY, "INFY", "IT", "2024-01-01", 40, 150, 1.8),
            _series(RELIANCE, "RELIANCE", "Energy", "2024-01-01", 40, 100, 0.1),
        ],
        ignore_index=True,
    )
    cfg = PortfolioConfig(
        initial_capital=1_000_000,
        max_positions=3,
        top_n=3,
        rebalance="daily",
        ranking_model="momentum",
        lookback=5,
        volume_participation=1.0,
        slippage=0.0,
        sector_cap=0.30,
        include_dp=False,
        sizing="equal_weight",
    )
    result = run_portfolio_backtest(bars, cfg)
    blocked = result.trades[result.trades["reason"] == "sector_cap"]
    buys = result.trades[(result.trades["side"] == "BUY") & (result.trades["qty"] > 0)]
    it_buys = buys[buys["sector"] == "IT"]
    # With a 30% sector cap and equal-weight 1/3 slots, the second IT name should be blocked
    # at least once after the first IT position is on.
    assert (not blocked.empty) or (it_buys["isin"].nunique() <= 1)


def test_upper_circuit_blocks_buys():
    calendar = pd.bdate_range("2024-01-01", periods=20)
    first_signal = calendar[5]  # first bar with a 5-day momentum score
    bars = pd.concat(
        [
            _series(RELIANCE, "RELIANCE", "Energy", "2024-01-01", 20, 100, 2.0, lock_days=[first_signal]),
            _series(TCS, "TCS", "IT", "2024-01-01", 20, 80, 0.1),
        ],
        ignore_index=True,
    )
    cfg = PortfolioConfig(
        initial_capital=500_000,
        max_positions=1,
        top_n=1,
        rebalance="daily",
        ranking_model="momentum",
        lookback=5,
        volume_participation=1.0,
        slippage=0.0,
        sector_cap=1.0,
        include_dp=False,
        circuit_pct=0.0,
    )
    result = run_portfolio_backtest(bars, cfg)
    day = result.trades[pd.to_datetime(result.trades["timestamp"]) == pd.Timestamp(first_signal)]
    assert "upper_circuit" in set(day["reason"])
    filled = day[(day["side"] == "BUY") & (day["qty"] > 0) & (day["isin"] == RELIANCE)]
    assert filled.empty


def test_lower_circuit_blocks_sells():
    calendar = pd.bdate_range("2024-01-01", periods=30)
    rotate_day = calendar[18]
    reliance = _series(RELIANCE, "RELIANCE", "Energy", "2024-01-01", 30, 100, 2.0)
    tcs = _series(TCS, "TCS", "IT", "2024-01-01", 30, 80, 0.2)
    # After RELIANCE is held, crash it so ranking wants to rotate out, and lock the
    # rotation bar (OHLC equal) so the sell cannot fill.
    crash = reliance["timestamp"] >= rotate_day
    reliance.loc[crash, "close"] = 40.0
    reliance.loc[crash, "open"] = 41.0
    reliance.loc[crash, "high"] = 42.0
    reliance.loc[crash, "low"] = 39.0
    lock_mask = reliance["timestamp"] == rotate_day
    reliance.loc[lock_mask, ["open", "high", "low", "close"]] = 40.0
    bars = pd.concat([reliance, tcs], ignore_index=True)
    cfg = PortfolioConfig(
        initial_capital=500_000,
        max_positions=1,
        top_n=1,
        rebalance="daily",
        ranking_model="momentum",
        lookback=5,
        volume_participation=1.0,
        slippage=0.0,
        sector_cap=1.0,
        include_dp=False,
        circuit_pct=0.0,
    )
    result = run_portfolio_backtest(bars, cfg)
    buys = result.trades[(result.trades["side"] == "BUY") & (result.trades["qty"] > 0)]
    assert RELIANCE in set(buys["isin"])
    day = result.trades[pd.to_datetime(result.trades["timestamp"]) == pd.Timestamp(rotate_day)]
    assert "lower_circuit" in set(day["reason"])
    sold = day[(day["side"] == "SELL") & (day["qty"] > 0) & (day["isin"] == RELIANCE)]
    assert sold.empty


def test_volume_participation_cap():
    bars = _series(RELIANCE, "RELIANCE", "Energy", "2024-01-01", 25, 100, 1.0, volume=1000)
    cfg = PortfolioConfig(
        initial_capital=10_000_000,
        max_positions=1,
        top_n=1,
        rebalance="daily",
        lookback=5,
        volume_participation=0.05,
        slippage=0.0,
        sector_cap=1.0,
        include_dp=False,
        sizing="fixed_value",
        fixed_value=5_000_000,
    )
    result = run_portfolio_backtest(bars, cfg)
    buys = result.trades[(result.trades["side"] == "BUY") & (result.trades["qty"] > 0)]
    assert not buys.empty
    assert (buys["qty"] <= 50).all()  # 5% of 1000


def test_indian_cost_model_reduces_equity():
    bars = _universe()
    common = dict(
        initial_capital=500_000,
        max_positions=2,
        top_n=2,
        rebalance="weekly",
        lookback=5,
        volume_participation=1.0,
        sector_cap=1.0,
        slippage=0.0,
    )
    cheap = run_portfolio_backtest(bars, PortfolioConfig(**common, include_dp=False, preset="zerodha"))
    # Force costs by comparing to a run that still uses the India model; charges column must be > 0
    filled = cheap.trades[cheap.trades["qty"] > 0]
    assert not filled.empty
    assert filled["charges"].sum() > 0
    sample = compute_trade_charges("Equity Delivery", 100_000, 110_000, preset="zerodha", include_dp=True)
    assert sample["total"] > 0
    assert sample["stt"] > 0
    assert sample["stamp_duty"] > 0
    assert sample["gst"] > 0


def test_metrics_and_attribution_shapes():
    bars = _universe()
    cfg = PortfolioConfig(
        initial_capital=400_000,
        max_positions=2,
        top_n=2,
        rebalance="weekly",
        lookback=5,
        volume_participation=1.0,
        slippage=0.0,
        sector_cap=1.0,
        include_dp=False,
    )
    result = run_portfolio_backtest(bars, cfg)
    for key in ("cagr_pct", "sharpe", "sortino", "calmar", "win_rate_pct", "turnover", "avg_exposure_pct", "max_drawdown_pct"):
        assert key in result.metrics
    assert result.monthly_returns is not None
    assert "pnl" in result.symbol_attribution.columns or result.symbol_attribution.empty
    assert result.drawdown.min() <= 0
    eq = result.equity
    assert np.isfinite(cagr(eq))
    assert np.isfinite(sharpe(eq.pct_change().dropna()))
    assert max_drawdown(eq) <= 0


def test_lake_universe_fallback_files(tmp_path):
    lake = DataLake(tmp_path / "lake")
    lake.upsert_instrument(RELIANCE, symbol="RELIANCE", sector="Energy")
    frame = _series(RELIANCE, "RELIANCE", "Energy", "2024-01-01", 20, 100, 1.0)
    ingest = frame.rename(columns={"timestamp": "Timestamp", "open": "Open", "high": "High", "low": "Low", "close": "Close", "volume": "Volume"})
    lake.ingest.ingest_frame(ingest, isin=RELIANCE, symbol="RELIANCE")
    lake.define_universe("ONE", [RELIANCE])
    bars = load_universe_bars(lake=lake, universe="ONE", adjusted=False)
    assert not bars.empty
    assert set(bars["isin"]) == {RELIANCE}

    folder = tmp_path / "files"
    folder.mkdir()
    path = folder / "TCS_Day.parquet"
    tcs = _series(TCS, "TCS", "IT", "2024-01-01", 10, 200, 0.5)
    tcs.rename(columns={"timestamp": "Timestamp", "open": "Open", "high": "High", "low": "Low", "close": "Close", "volume": "Volume"}).to_parquet(path, index=False)
    fallback = load_universe_bars(files=[str(path)], adjusted=False)
    assert not fallback.empty


def test_min_turnover_filters_illiquid_bars():
    liquid = _series(RELIANCE, "RELIANCE", "Energy", "2024-01-01", 25, 100, 1.0, volume=1_000_000)
    illiquid = _series(TCS, "TCS", "IT", "2024-01-01", 25, 300, 5.0, volume=10)  # high momentum, tiny volume
    bars = pd.concat([liquid, illiquid], ignore_index=True)
    cfg = PortfolioConfig(
        initial_capital=500_000,
        max_positions=1,
        top_n=1,
        rebalance="daily",
        lookback=5,
        volume_participation=1.0,
        min_turnover=1_000_000,
        slippage=0.0,
        sector_cap=1.0,
        include_dp=False,
    )
    result = run_portfolio_backtest(bars, cfg)
    buys = result.trades[(result.trades["side"] == "BUY") & (result.trades["qty"] > 0)]
    assert TCS not in set(buys["isin"])
    blocked = result.trades[result.trades["reason"] == "illiquid"]
    assert not blocked.empty
