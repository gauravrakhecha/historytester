"""Fail if vectorbt is missing or the vector sweep silently uses NumPy."""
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


def _ohlcv(symbol: str, n: int, seed: int) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    close = 100 + np.cumsum(rng.normal(0.2, 0.4, size=n))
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
        "RELIANCE": _ohlcv("RELIANCE", 80, 1),
        "TCS": _ohlcv("TCS", 80, 2),
    }
    result = run_parameter_sweep(
        data,
        SweepConfig(
            strategy="ema_crossover",
            param_grid={"fast": [8], "slow": [21]},
            sl_pct=0.02,
            tgt_pct=0.04,
            backend="vectorbt",
        ),
    )
    if result.backend != "vectorbt":
        print(f"FAIL: sweep backend is {result.backend!r}, expected 'vectorbt'", file=sys.stderr)
        return 1
    if result.leaderboard.empty or not (result.leaderboard["backend"] == "vectorbt").all():
        print("FAIL: leaderboard did not record the vectorbt backend", file=sys.stderr)
        return 1
    print("sweep backend vectorbt rows", len(result.leaderboard))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
