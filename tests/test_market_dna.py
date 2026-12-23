"""Market DNA metrics and strategy recommendations."""
from __future__ import annotations

import numpy as np
import pandas as pd

from quantdesk.research.dna import (
    hurst_exponent,
    lag_autocorr,
    profile_symbol,
    recommend_strategies,
    variance_ratio,
    vol_clustering,
)


def _ohlcv_from_close(close, start="2024-01-01", freq="B"):
    idx = pd.bdate_range(start, periods=len(close)) if freq == "B" else pd.date_range(start, periods=len(close), freq=freq)
    close = np.asarray(close, dtype=float)
    high = close + 1.0
    low = close - 1.0
    open_ = np.r_[close[0], close[:-1]]
    return pd.DataFrame(
        {"open": open_, "high": high, "low": low, "close": close, "volume": np.full(len(close), 1000.0)},
        index=idx,
    )


def _trending(n=400, seed=1):
    rng = np.random.default_rng(seed)
    rets = 0.004 + rng.normal(0, 0.004, n)
    close = 100 * np.exp(np.cumsum(rets))
    return _ohlcv_from_close(close)


def _mean_reverting(n=400, seed=2):
    rng = np.random.default_rng(seed)
    x = np.zeros(n)
    for i in range(1, n):
        x[i] = 0.85 * x[i - 1] * -0.6 + rng.normal(0, 0.8)
    close = 100 + x
    return _ohlcv_from_close(close)


def test_hurst_trending_above_mean_reverting():
    h_trend = hurst_exponent(_trending()["close"])
    h_revert = hurst_exponent(_mean_reverting()["close"])
    assert np.isfinite(h_trend) and np.isfinite(h_revert)
    assert h_trend > h_revert


def test_variance_ratio_and_autocorr_signs():
    trend = _trending()
    revert = _mean_reverting()
    vr_t = variance_ratio(np.log(trend["close"]).diff(), q=5)
    vr_r = variance_ratio(np.log(revert["close"]).diff(), q=5)
    assert vr_t > vr_r
    ac_t = lag_autocorr(np.log(trend["close"]).diff(), 1)
    ac_r = lag_autocorr(np.log(revert["close"]).diff(), 1)
    assert ac_t > ac_r
    clustered = vol_clustering(np.log(trend["close"]).diff(), 1)
    assert np.isfinite(clustered)


def test_profile_recommends_trend_family_and_checks_cost_hurdle():
    profile = profile_symbol(_trending(), symbol="TREND", cost_bps=4.0, hurdle_multiple=1.0)
    rec = profile["recommendation"]
    assert rec["regime"] in {"trend", "squeeze", "mixed"}
    assert any(name in rec["families"] for name in ("Breakout", "Trend-Following", "Adaptive MA", "Vol-Compression Squeeze"))
    assert "clears_cost_hurdle" in rec
    expensive = recommend_strategies(profile, cost_bps=5_000.0, hurdle_multiple=3.0)
    assert expensive["clears_cost_hurdle"] is False
    assert expensive["tradeable"] is False


def test_profile_recommends_mean_reversion_family():
    profile = profile_symbol(_mean_reverting(), symbol="CHOP", cost_bps=1.0)
    rec = profile["recommendation"]
    assert rec["families"]
    # Mean-reverting DNA should not be classified as a pure trend regime.
    assert rec["regime"] in {"mean_reversion", "mixed", "squeeze"}


def test_intraday_tod_edge_present_on_minute_bars():
    idx = pd.date_range("2024-06-03 09:15", periods=375, freq="min")
    close = 22000 + np.linspace(0, 40, len(idx))
    # Lift the 10:00 hour.
    hours = idx.hour
    close = close + np.where(hours == 10, 15.0, 0.0)
    frame = pd.DataFrame(
        {"open": close, "high": close + 2, "low": close - 2, "close": close, "volume": 100.0},
        index=idx,
    )
    profile = profile_symbol(frame, symbol="NIFTY")
    assert profile["intraday"] is True
    assert profile["tod_edge"]["available"] is True
    assert profile["tod_edge"]["best_hour"] is not None


def test_backend_research_modules_do_not_import_streamlit():
    import quantdesk.research.dna as dna
    import quantdesk.research.lab as lab

    src = open(dna.__file__, encoding="utf-8").read() + open(lab.__file__, encoding="utf-8").read()
    assert "import streamlit" not in src
