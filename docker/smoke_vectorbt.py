"""Fail if vectorbt is missing or disagrees with the NumPy sweep reference."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path("/app") if Path("/app/quantdesk").is_dir() else Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np
import pandas as pd

from quantdesk.backtest.optional_deps import has_vectorbt, reset_optional_dep_cache, vectorbt_module
from quantdesk.backtest.vector_sweep import SweepConfig, run_parameter_sweep

TOL = 1e-6
CASES = (
    ("ema_crossover", {"fast": [8], "slow": [21]}),
    ("sma_crossover", {"fast": [10], "slow": [50]}),
    ("rsi_mean_reversion", {"period": [14], "oversold": [30], "overbought": [70]}),
    ("donchian_breakout", {"lookback": [20]}),
    ("kama_trend", {"period": [10], "fast": [2], "slow": [30]}),
)
METRIC_COLS = (
    "trade_count",
    "sharpe",
    "cagr",
    "max_drawdown",
    "end_equity",
    "sortino",
    "calmar",
    "win_rate",
)


def _ohlcv(symbol: str, n: int, seed: int, start_px: float, drift: float) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    close = start_px + np.arange(n) * drift + np.cumsum(rng.normal(0, 0.4, size=n))
    close = np.maximum(close, 5.0)
    return pd.DataFrame(
        {
            "timestamp": pd.bdate_range("2024-01-01", periods=n),
            "symbol": symbol,
            "isin": symbol,
            "open": close - 0.2,
            "high": close + 1.2,
            "low": close - 1.2,
            "close": close,
            "volume": 1_000_000,
        }
    )


def main() -> int:
    reset_optional_dep_cache()
    vbt = vectorbt_module()
    if vbt is None or not has_vectorbt():
        print("FAIL: import vectorbt failed", file=sys.stderr)
        return 1
    print("vectorbt", getattr(vbt, "__version__", "unknown"))

    data = {
        "RELIANCE": _ohlcv("RELIANCE", 90, 1, 100, 0.35),
        "TCS": _ohlcv("TCS", 90, 2, 200, 0.10),
        "INFY": _ohlcv("INFY", 90, 3, 150, -0.05),
    }
    for strategy, grid in CASES:
        common = dict(
            strategy=strategy,
            param_grid=grid,
            sl_pct=0.02,
            tgt_pct=0.04,
            fees=0.0003,
            slippage=0.0002,
        )
        numpy_result = run_parameter_sweep(data, SweepConfig(**common, backend="numpy-vectorized"))
        vbt_result = run_parameter_sweep(data, SweepConfig(**common, backend="vectorbt"))
        if vbt_result.backend != "vectorbt":
            print(f"FAIL: {strategy} backend is {vbt_result.backend!r}", file=sys.stderr)
            return 1
        if int(vbt_result.leaderboard.iloc[0]["trade_count"]) != int(numpy_result.leaderboard.iloc[0]["trade_count"]):
            print(
                f"FAIL: {strategy} trade_count numpy={numpy_result.leaderboard.iloc[0]['trade_count']} "
                f"vectorbt={vbt_result.leaderboard.iloc[0]['trade_count']}",
                file=sys.stderr,
            )
            return 1
        for col in METRIC_COLS:
            left = float(numpy_result.leaderboard.iloc[0][col])
            right = float(vbt_result.leaderboard.iloc[0][col])
            if abs(right - left) > TOL:
                print(f"FAIL: {strategy} {col} numpy={left} vectorbt={right}", file=sys.stderr)
                return 1
        if numpy_result.equity is not None and vbt_result.equity is not None:
            left, right = numpy_result.equity.align(vbt_result.equity, join="inner")
            max_abs = float((right - left).abs().max()) if len(left) else 0.0
            if max_abs > TOL:
                print(f"FAIL: {strategy} equity max abs {max_abs}", file=sys.stderr)
                return 1
        print(f"parity {strategy} trades={int(vbt_result.leaderboard.iloc[0]['trade_count'])}")
    print("sweep backend vectorbt agrees with numpy-vectorized")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
