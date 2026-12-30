"""Fail if vectorbt is missing or disagrees with the NumPy sweep reference."""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path("/app") if Path("/app/quantdesk").is_dir() else Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np
import pandas as pd

from quantdesk.backtest.optional_deps import has_vectorbt, reset_optional_dep_cache, vectorbt_module
from quantdesk.backtest.vector_sweep import SweepConfig, collect_sweep_trade_bars, load_sweep_universe, run_parameter_sweep

TOL = 1e-6
CASES = (
    ("ema_crossover", {"fast": [8], "slow": [21]}, 0.005, 0.04, 0.0003, 0.0002, False),
    ("ema_crossover", {"fast": [8], "slow": [21]}, 0.01, 0.08, 0.0003, 0.0002, True),
    ("sma_crossover", {"fast": [10], "slow": [50]}, 0.005, 0.04, 0.0010, 0.0005, False),
    ("rsi_mean_reversion", {"period": [7], "oversold": [30], "overbought": [70]}, 0.01, 0.04, 0.0003, 0.0002, False),
    ("donchian_breakout", {"lookback": [10]}, 0.005, 0.10, 0.0003, 0.0002, True),
    ("kama_trend", {"period": [10], "fast": [2], "slow": [30]}, 0.01, 0.04, 0.0003, 0.0002, False),
    ("ema_crossover", {"fast": [8], "slow": [21]}, 0.05, 0.20, 0.0003, 0.0002, False),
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
    close = start_px + np.arange(n) * drift + np.cumsum(rng.normal(0, 0.35, size=n))
    close = np.maximum(close, 5.0)
    return pd.DataFrame(
        {
            "timestamp": pd.date_range("2024-01-01 09:15", periods=n, freq="5min"),
            "symbol": symbol,
            "isin": symbol,
            "open": close - 0.15,
            "high": close + 3.5,
            "low": close - 3.5,
            "close": close,
            "volume": 1_000_000,
        }
    )


def _universe(staggered: bool, n: int = 160):
    csv_path = os.environ.get("QUANTDESK_TEST_CSV")
    if csv_path:
        frames = load_sweep_universe(pd.read_csv(csv_path))
        if frames:
            return frames
    data = {
        "RELIANCE": _ohlcv("RELIANCE", n, 11, 100, 0.04),
        "TCS": _ohlcv("TCS", n, 12, 200, -0.02),
    }
    if staggered:
        data["TCS"] = data["TCS"].iloc[20:].reset_index(drop=True)
    return data


def main() -> int:
    reset_optional_dep_cache()
    vbt = vectorbt_module()
    if vbt is None or not has_vectorbt():
        print("FAIL: import vectorbt failed", file=sys.stderr)
        return 1
    print("vectorbt", getattr(vbt, "__version__", "unknown"))
    print("strategy sl tgt fees staggered numpy_trades vbt_trades bars_match max_metric_diff")

    for strategy, grid, sl, tgt, fees, slip, staggered in CASES:
        n = 44 if (strategy == "ema_crossover" and sl == 0.05) else 160
        data = _universe(staggered, n=n)
        common = dict(
            strategy=strategy,
            param_grid=grid,
            sl_pct=sl,
            tgt_pct=tgt,
            fees=fees,
            slippage=slip,
        )
        numpy_result = run_parameter_sweep(data, SweepConfig(**common, backend="numpy-vectorized"))
        vbt_result = run_parameter_sweep(data, SweepConfig(**common, backend="vectorbt"))
        if vbt_result.backend != "vectorbt":
            print(f"FAIL: {strategy} backend is {vbt_result.backend!r}", file=sys.stderr)
            return 1
        numpy_trades = int(numpy_result.leaderboard.iloc[0]["trade_count"])
        vbt_trades = int(vbt_result.leaderboard.iloc[0]["trade_count"])
        numpy_bars = collect_sweep_trade_bars(data, SweepConfig(**common, backend="numpy-vectorized"))
        vbt_bars = collect_sweep_trade_bars(data, SweepConfig(**common, backend="vectorbt"))
        max_diff = 0.0
        for col in METRIC_COLS:
            max_diff = max(max_diff, abs(float(vbt_result.leaderboard.iloc[0][col]) - float(numpy_result.leaderboard.iloc[0][col])))
        bars_match = vbt_bars == numpy_bars
        print(
            f"{strategy} {sl} {tgt} {fees} {staggered} {numpy_trades} {vbt_trades} {bars_match} {max_diff:.3e}"
        )
        if numpy_trades != vbt_trades or not bars_match or max_diff > TOL:
            print(f"FAIL: {strategy} parity mismatch", file=sys.stderr)
            if not bars_match:
                print("numpy bars", numpy_bars, file=sys.stderr)
                print("vectorbt bars", vbt_bars, file=sys.stderr)
            return 1
        if numpy_result.equity is not None and vbt_result.equity is not None:
            left, right = numpy_result.equity.align(vbt_result.equity, join="inner")
            eq_diff = float((right - left).abs().max()) if len(left) else 0.0
            if eq_diff > TOL:
                print(f"FAIL: {strategy} equity max abs {eq_diff}", file=sys.stderr)
                return 1
    print("sweep backend vectorbt agrees with numpy-vectorized")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
