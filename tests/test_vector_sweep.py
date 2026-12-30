"""Fast multi-asset parameter sweep: numpy fallback, optional vectorbt, portfolio handoff."""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from quantdesk.backtest.optional_deps import has_vectorbt, reset_optional_dep_cache
from quantdesk.backtest.portfolio import PortfolioConfig, run_portfolio_backtest
from quantdesk.backtest.vector_sweep import (
    STRATEGY_TEMPLATES,
    SweepConfig,
    expand_grid,
    generate_signals,
    load_sweep_universe,
    run_parameter_sweep,
    run_winner_on_portfolio,
    template_position_series,
    winner_to_portfolio_config,
)
from quantdesk.data.lake.api import DataLake

RELIANCE = "INE002A01018"
TCS = "INE467B01029"
INFY = "INE009A01021"


def _ohlcv(symbol, start, n, start_px, drift, seed=0):
    rng = np.random.default_rng(seed)
    ts = pd.bdate_range(start, periods=n)
    close = start_px + np.arange(n) * drift + np.cumsum(rng.normal(0, 0.4, size=n))
    close = np.maximum(close, 5.0)
    high = close + 1.2
    low = close - 1.2
    open_ = close - 0.2
    return pd.DataFrame(
        {
            "timestamp": ts,
            "symbol": symbol,
            "isin": symbol,
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
            "volume": 1_000_000,
        }
    )


def _universe_dict(n=90):
    return {
        "RELIANCE": _ohlcv("RELIANCE", "2024-01-01", n, 100, 0.35, seed=1),
        "TCS": _ohlcv("TCS", "2024-01-01", n, 200, 0.10, seed=2),
        "INFY": _ohlcv("INFY", "2024-01-01", n, 150, -0.05, seed=3),
    }


def _long_panel(n=90):
    frames = []
    mapping = {"RELIANCE": RELIANCE, "TCS": TCS, "INFY": INFY}
    sectors = {"RELIANCE": "Energy", "TCS": "IT", "INFY": "IT"}
    for i, (sym, df) in enumerate(_universe_dict(n).items()):
        g = df.copy()
        g["isin"] = mapping[sym]
        g["sector"] = sectors[sym]
        g["turnover"] = g["close"] * g["volume"]
        frames.append(g)
    return pd.concat(frames, ignore_index=True)


@pytest.mark.parametrize("strategy", list(STRATEGY_TEMPLATES))
def test_templates_emit_boolean_signals(strategy):
    frame = _ohlcv("RELIANCE", "2024-01-01", 80, 100, 0.2, seed=7)
    params = {"fast": 8, "slow": 21, "period": 14, "lookback": 20, "oversold": 30, "overbought": 70}
    entries, exits = generate_signals(frame, strategy, params)
    assert entries.dtype == bool or set(entries.unique()).issubset({True, False})
    assert len(entries) == len(frame)
    pos = template_position_series(frame, strategy, params)
    assert set(pos.unique()).issubset({0, 1})


def test_expand_grid_skips_invalid_ma_pairs():
    combos = expand_grid("ema_crossover", {"fast": [10, 30], "slow": [20]}, sl_pct=0.01, tgt_pct=0.02)
    assert combos
    assert all(c["fast"] < c["slow"] for c in combos)
    assert all("sl_pct" in c and "tgt_pct" in c for c in combos)


def test_numpy_backend_leaderboard_and_heatmap():
    data = _universe_dict()
    cfg = SweepConfig(
        strategy="ema_crossover",
        param_grid={"fast": [8, 12], "slow": [21]},
        sl_pct=0.03,
        tgt_pct=0.06,
        fees=0.0003,
        slippage=0.0002,
        backend="numpy-vectorized",
        rank_by="sharpe",
    )
    result = run_parameter_sweep(data, cfg)
    assert result.backend == "numpy-vectorized"
    assert not result.leaderboard.empty
    for col in ("sharpe", "sortino", "cagr", "max_drawdown", "calmar", "win_rate", "profit_factor", "trade_count"):
        assert col in result.leaderboard.columns
    assert result.leaderboard.iloc[0]["rank"] == 1
    assert result.best_params["strategy"] == "ema_crossover"
    assert result.heatmap is not None and not result.heatmap.empty
    # ranking is deterministic
    again = run_parameter_sweep(data, cfg)
    pd.testing.assert_series_equal(
        result.leaderboard["sharpe"].reset_index(drop=True),
        again.leaderboard["sharpe"].reset_index(drop=True),
    )


def test_fees_and_slippage_reduce_ending_equity():
    data = _universe_dict()
    grid = {"fast": [8], "slow": [21]}
    cheap = run_parameter_sweep(
        data,
        SweepConfig(strategy="sma_crossover", param_grid=grid, sl_pct=0.0, tgt_pct=0.0,
                    fees=0.0, slippage=0.0, backend="numpy-vectorized"),
    )
    costly = run_parameter_sweep(
        data,
        SweepConfig(strategy="sma_crossover", param_grid=grid, sl_pct=0.0, tgt_pct=0.0,
                    fees=0.01, slippage=0.01, backend="numpy-vectorized"),
    )
    assert costly.leaderboard.iloc[0]["end_equity"] <= cheap.leaderboard.iloc[0]["end_equity"] + 1e-6


def test_rsi_donchian_kama_sweeps_run_on_numpy():
    data = _universe_dict(70)
    for strategy, grid in (
        ("rsi_mean_reversion", {"period": [7], "oversold": [30], "overbought": [70]}),
        ("donchian_breakout", {"lookback": [10]}),
        ("kama_trend", {"period": [10], "fast": [2], "slow": [30]}),
    ):
        result = run_parameter_sweep(
            data,
            SweepConfig(strategy=strategy, param_grid=grid, sl_pct=0.02, tgt_pct=0.04, backend="numpy-vectorized"),
        )
        assert result.backend == "numpy-vectorized"
        assert len(result.leaderboard) >= 1


def test_vectorbt_backend_or_forced_fallback(monkeypatch):
    data = _universe_dict(60)
    cfg = SweepConfig(
        strategy="ema_crossover",
        param_grid={"fast": [8], "slow": [21]},
        sl_pct=0.02,
        tgt_pct=0.04,
        backend="vectorbt",
    )
    result = run_parameter_sweep(data, cfg)
    if has_vectorbt():
        assert result.backend == "vectorbt"
        assert not result.leaderboard.empty
        assert (result.leaderboard["backend"] == "vectorbt").all()
        numpy_result = run_parameter_sweep(
            data,
            SweepConfig(
                strategy="ema_crossover",
                param_grid={"fast": [8], "slow": [21]},
                sl_pct=0.02,
                tgt_pct=0.04,
                backend="numpy-vectorized",
            ),
        )
        assert int(result.leaderboard.iloc[0]["trade_count"]) == int(numpy_result.leaderboard.iloc[0]["trade_count"])
        for col in ("sharpe", "cagr", "max_drawdown", "end_equity", "sortino", "calmar"):
            assert abs(float(result.leaderboard.iloc[0][col]) - float(numpy_result.leaderboard.iloc[0][col])) <= 1e-6
    else:
        assert result.backend == "numpy-vectorized"

    reset_optional_dep_cache()
    monkeypatch.setattr("quantdesk.backtest.vector_sweep.has_vectorbt", lambda: False)
    monkeypatch.setattr("quantdesk.backtest.vector_sweep.vectorbt_module", lambda: None)
    forced = run_parameter_sweep(
        data,
        SweepConfig(strategy="ema_crossover", param_grid={"fast": [8], "slow": [21]}, backend="auto"),
    )
    assert forced.backend == "numpy-vectorized"
    reset_optional_dep_cache()


def test_load_from_long_panel_and_lake(tmp_path):
    panel = _long_panel(40)
    frames = load_sweep_universe(panel)
    assert set(frames) >= {"RELIANCE", "TCS", "INFY"} or set(frames) >= {RELIANCE, TCS, INFY}

    lake = DataLake(tmp_path / "lake")
    lake.upsert_instrument(RELIANCE, symbol="RELIANCE", sector="Energy")
    lake.upsert_instrument(TCS, symbol="TCS", sector="IT")
    for isin, symbol, seed in ((RELIANCE, "RELIANCE", 1), (TCS, "TCS", 2)):
        raw = _ohlcv(symbol, "2024-01-01", 30, 100, 0.3, seed=seed)
        raw["isin"] = isin
        ingest = raw.rename(columns={"timestamp": "Timestamp", "open": "Open", "high": "High",
                                     "low": "Low", "close": "Close", "volume": "Volume"})
        lake.ingest.ingest_frame(ingest, isin=isin, symbol=symbol)
    lake.define_universe("TWO", [RELIANCE, TCS])
    loaded = load_sweep_universe(lake, universe="TWO", adjusted=False)
    assert loaded
    result = run_parameter_sweep(
        lake,
        SweepConfig(strategy="donchian_breakout", param_grid={"lookback": [5]}, sl_pct=0.0, tgt_pct=0.0,
                    backend="numpy-vectorized"),
        universe="TWO",
        adjusted=False,
    )
    assert not result.leaderboard.empty


def test_winner_handoff_to_event_driven_portfolio():
    panel = _long_panel(80)
    sweep = run_parameter_sweep(
        panel,
        SweepConfig(
            strategy="ema_crossover",
            param_grid={"fast": [8], "slow": [21]},
            sl_pct=0.0,
            tgt_pct=0.0,
            fees=0.0,
            slippage=0.0,
            backend="numpy-vectorized",
        ),
    )
    cfg = winner_to_portfolio_config(
        sweep.best_params,
        PortfolioConfig(
            initial_capital=500_000,
            max_positions=2,
            top_n=2,
            volume_participation=1.0,
            slippage=0.0,
            sector_cap=1.0,
            include_dp=False,
            sizing="equal_weight",
        ),
    )
    assert cfg.signal_mode == "template"
    assert cfg.strategy_template == "ema_crossover"
    result = run_winner_on_portfolio(panel, sweep, cfg)
    assert result.metrics["end_equity"] > 0
    # event-driven path still records India charges when enabled
    charged = run_portfolio_backtest(
        panel,
        PortfolioConfig(
            initial_capital=500_000,
            max_positions=2,
            top_n=2,
            rebalance="signal",
            signal_mode="template",
            strategy_template="ema_crossover",
            template_params={"fast": 8, "slow": 21},
            volume_participation=1.0,
            slippage=0.0002,
            sector_cap=1.0,
            include_dp=True,
            sizing="hrp",
            alloc_lookback=20,
            lookback=5,
        ),
    )
    filled = charged.trades[charged.trades["qty"] > 0]
    if not filled.empty:
        assert filled["charges"].sum() >= 0
    assert charged.config["sizing"] == "hrp"
