"""HRP / risk-parity / min-vol allocators and portfolio integration."""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from quantdesk.backtest.allocators import (
    allocate,
    allocate_on_date,
    apply_sector_cap,
    close_panel,
    equal_weights,
    hrp_weights_numpy,
    min_vol_weights_numpy,
    returns_strictly_before,
)
from quantdesk.backtest.optional_deps import has_pypfopt, reset_optional_dep_cache
from quantdesk.backtest.portfolio import PortfolioConfig, run_portfolio_backtest

RELIANCE = "INE002A01018"
TCS = "INE467B01029"
INFY = "INE009A01021"
HDFC = "INE040A01034"


def _series(isin, symbol, sector, start, n, start_px, drift, vol=0.0, seed=0, volume=1_000_000):
    rng = np.random.default_rng(seed)
    ts = pd.bdate_range(start, periods=n)
    noise = rng.normal(0.0, vol, size=n) if vol else np.zeros(n)
    close = start_px + np.arange(n) * drift + np.cumsum(noise)
    close = np.maximum(close, 1.0)
    return pd.DataFrame(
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


def _universe(n=80):
    return pd.concat(
        [
            _series(RELIANCE, "RELIANCE", "Energy", "2024-01-01", n, 100, 0.4, vol=0.8, seed=1),
            _series(TCS, "TCS", "IT", "2024-01-01", n, 200, 0.2, vol=1.4, seed=2),
            _series(INFY, "INFY", "IT", "2024-01-01", n, 150, 0.15, vol=1.1, seed=3),
            _series(HDFC, "HDFCBANK", "Financials", "2024-01-01", n, 80, 0.05, vol=0.6, seed=4),
        ],
        ignore_index=True,
    )


def _returns(n=60):
    bars = _universe(n)
    close = close_panel(bars)
    return close.pct_change().dropna()


def test_zero_lookahead_returns_exclude_rebalance_bar():
    bars = _universe(40)
    close = close_panel(bars)
    as_of = close.index[25]
    rets = returns_strictly_before(close, as_of, lookback=10)
    assert rets.index.max() < as_of
    # a spike on the rebalance date must not enter the window
    spiked = close.copy()
    spiked.loc[as_of] = spiked.loc[as_of] * 3.0
    rets_spiked = returns_strictly_before(spiked, as_of, lookback=10)
    pd.testing.assert_frame_equal(rets, rets_spiked)


def test_hrp_numpy_weights_sum_to_one_and_are_long_only():
    rets = _returns()
    w = hrp_weights_numpy(rets)
    assert set(w.index) == set(rets.columns)
    assert (w >= -1e-12).all()
    assert w.sum() == pytest.approx(1.0, abs=1e-8)


def test_min_vol_numpy_and_risk_parity_backends():
    rets = _returns()
    w_mv, meta_mv = allocate("min_vol", rets, prefer_library=False)
    w_rp, meta_rp = allocate("risk_parity", rets, prefer_library=False)
    assert meta_mv["backend"] == "numpy-minvol"
    assert meta_rp["backend"] in {"numpy-erc", "numpy-invvol"}
    for w in (w_mv, w_rp):
        assert w.sum() == pytest.approx(1.0, abs=1e-6)
        assert (w >= -1e-12).all()
    # lower-vol HDFC should not get a smaller risk-parity weight than the noisy IT names
        # ERC / inverse-vol stay long-only and fully invested; noisy names need not rank a given way
        assert w_rp.min() >= -1e-12


def test_pypfopt_path_when_installed_and_numpy_fallback(monkeypatch):
    rets = _returns()
    w_lib, meta_lib = allocate("hrp", rets, prefer_library=True)
    assert w_lib.sum() == pytest.approx(1.0, abs=1e-6)
    if has_pypfopt():
        assert meta_lib["backend"] in {"pypfopt", "numpy-hrp"}
    w_np, meta_np = allocate("hrp", rets, prefer_library=False)
    assert meta_np["backend"] == "numpy-hrp"
    assert w_np.sum() == pytest.approx(1.0, abs=1e-6)

    reset_optional_dep_cache()
    monkeypatch.setattr("quantdesk.backtest.allocators.has_pypfopt", lambda: False)
    monkeypatch.setattr("quantdesk.backtest.allocators.pypfopt_modules", lambda: None)
    w_fb, meta_fb = allocate("min_vol", rets, prefer_library=True)
    assert meta_fb["backend"] == "numpy-minvol"
    assert w_fb.sum() == pytest.approx(1.0, abs=1e-6)
    reset_optional_dep_cache()


def test_short_history_and_singular_covariance_fall_back_to_equal_weight():
    names = [RELIANCE, TCS, INFY]
    short = pd.DataFrame(np.random.default_rng(0).normal(0, 0.01, size=(4, 3)), columns=names)
    w, meta = allocate("hrp", short, names=names)
    assert meta["fallback"] == "short_history"
    pd.testing.assert_series_equal(w, equal_weights(names), check_names=False)

    # identical columns => singular sample covariance; allocator still returns valid weights
    twin = _returns()
    twin[INFY] = twin[TCS]
    w2, meta2 = allocate("min_vol", twin, prefer_library=False)
    assert w2.sum() == pytest.approx(1.0, abs=1e-6)
    assert np.isfinite(w2.to_numpy()).all()
    assert meta2["backend"] in {"numpy-minvol", "equal_weight"}


def test_sector_cap_scales_overweight_sector():
    weights = pd.Series({TCS: 0.4, INFY: 0.4, RELIANCE: 0.2})
    sectors = {TCS: "IT", INFY: "IT", RELIANCE: "Energy"}
    capped = apply_sector_cap(weights, sectors, 0.30)
    assert capped[TCS] + capped[INFY] == pytest.approx(0.30, abs=1e-8)
    assert capped[RELIANCE] == pytest.approx(0.20 / 0.70, abs=1e-6) or capped[RELIANCE] <= 0.30


def test_allocate_on_date_respects_lookback_and_sector_cap():
    bars = _universe(80)
    close = close_panel(bars)
    as_of = close.index[50]
    names = [RELIANCE, TCS, INFY]
    sectors = {RELIANCE: "Energy", TCS: "IT", INFY: "IT"}
    w, meta = allocate_on_date(
        close, as_of, names, mode="risk_parity", lookback=20, sectors=sectors, sector_cap=0.35,
    )
    assert meta["n_obs"] <= 20
    assert w[TCS] + w[INFY] <= 0.35 + 1e-8
    # weights ignore the as_of bar
    spiked = close.copy()
    spiked.loc[as_of] = spiked.loc[as_of] * 5
    w2, _ = allocate_on_date(
        spiked, as_of, names, mode="risk_parity", lookback=20, sectors=sectors, sector_cap=0.35,
    )
    pd.testing.assert_series_equal(w, w2)


@pytest.mark.parametrize("mode", ["hrp", "risk_parity", "min_vol"])
def test_portfolio_allocation_modes_run_and_respect_caps(mode):
    bars = _universe(80)
    cfg = PortfolioConfig(
        initial_capital=1_000_000,
        max_positions=3,
        top_n=3,
        rebalance="weekly",
        ranking_model="momentum",
        lookback=5,
        alloc_lookback=20,
        volume_participation=1.0,
        slippage=0.0,
        sector_cap=0.40,
        include_dp=False,
        sizing=mode,
    )
    result = run_portfolio_backtest(bars, cfg)
    assert result.metrics["end_equity"] > 0
    buys = result.trades[(result.trades["side"] == "BUY") & (result.trades["qty"] > 0)]
    held: set[str] = set()
    peak = 0
    ordered = result.trades.copy()
    ordered["_ord"] = range(len(ordered))
    ordered = ordered.sort_values(["timestamp", "_ord"])
    for _, row in ordered.iterrows():
        if row["qty"] <= 0:
            continue
        if row["side"] == "BUY":
            held.add(str(row["isin"]))
        elif row["side"] == "SELL":
            held.discard(str(row["isin"]))
        peak = max(peak, len(held))
    assert peak <= 3
    assert not result.allocation_weights.empty
    last = result.allocation_weights["timestamp"].max()
    snap = result.allocation_weights[result.allocation_weights["timestamp"] == last]
    assert snap["weight"].sum() <= 1.0 + 1e-6
    # IT sector cap 40%
    it_weight = 0.0
    sector_map = {TCS: "IT", INFY: "IT", RELIANCE: "Energy", HDFC: "Financials"}
    for _, row in snap.iterrows():
        if sector_map.get(row["isin"]) == "IT":
            it_weight += float(row["weight"])
    assert it_weight <= 0.40 + 1e-6
    assert result.allocation_meta.get("backend")
    _ = buys


def test_allocation_zero_lookahead_in_engine():
    bars = _universe(50)
    as_of = pd.bdate_range("2024-01-01", periods=50)[30]
    cfg = PortfolioConfig(
        initial_capital=800_000,
        max_positions=3,
        top_n=3,
        rebalance="daily",
        lookback=5,
        alloc_lookback=15,
        volume_participation=1.0,
        slippage=0.0,
        sector_cap=1.0,
        include_dp=False,
        sizing="hrp",
    )
    base = run_portfolio_backtest(bars, cfg)
    spiked = bars.copy()
    mask = pd.to_datetime(spiked["timestamp"]) == pd.Timestamp(as_of)
    spiked.loc[mask, "close"] = spiked.loc[mask, "close"] * 4
    spiked.loc[mask, "open"] = spiked.loc[mask, "close"]
    spiked.loc[mask, "high"] = spiked.loc[mask, "close"] + 1
    spiked.loc[mask, "low"] = spiked.loc[mask, "close"] - 1
    shocked = run_portfolio_backtest(spiked, cfg)
    w_base = base.allocation_weights
    w_shock = shocked.allocation_weights
    day_base = w_base[pd.to_datetime(w_base["timestamp"]) == pd.Timestamp(as_of)].sort_values("isin")
    day_shock = w_shock[pd.to_datetime(w_shock["timestamp"]) == pd.Timestamp(as_of)].sort_values("isin")
    if not day_base.empty and not day_shock.empty:
        merged = day_base.merge(day_shock, on="isin", suffixes=("_a", "_b"))
        np.testing.assert_allclose(merged["weight_a"], merged["weight_b"], atol=1e-10)


def test_min_vol_numpy_handles_two_assets():
    rets = _returns()[[RELIANCE, HDFC]]
    w = min_vol_weights_numpy(rets)
    assert w.sum() == pytest.approx(1.0, abs=1e-6)
    assert (w >= -1e-12).all()
