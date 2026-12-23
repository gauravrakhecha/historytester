"""Cross-sectional ranking and strategy-signal helpers for the portfolio engine.

Built-in models (momentum, RSI, moving-average trend) are vectorized. Strategy
Builder / Pine signals reuse the compiled QuantDesk strategy: a single-name
Backtest reconstructs a long/flat series from completed trades.
"""
from __future__ import annotations

from typing import Optional

import numpy as np
import pandas as pd

from quantdesk.core.logging import get_logger

log = get_logger("backtest.portfolio_signals")


def _close_series(df: pd.DataFrame) -> pd.Series:
    if "close" in df.columns:
        s = df["close"]
    elif "Close" in df.columns:
        s = df["Close"]
    else:
        raise ValueError("Frame is missing close prices.")
    ts = df["timestamp"] if "timestamp" in df.columns else df.index
    out = pd.Series(pd.to_numeric(s, errors="coerce").to_numpy(), index=pd.to_datetime(ts))
    return out.sort_index()


def rsi(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = -delta.clip(upper=0.0)
    avg_gain = gain.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    return 100.0 - (100.0 / (1.0 + rs))


def atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    high = pd.to_numeric(df["high"] if "high" in df.columns else df["High"], errors="coerce")
    low = pd.to_numeric(df["low"] if "low" in df.columns else df["Low"], errors="coerce")
    close = pd.to_numeric(df["close"] if "close" in df.columns else df["Close"], errors="coerce")
    prev = close.shift(1)
    tr = pd.concat([(high - low).abs(), (high - prev).abs(), (low - prev).abs()], axis=1).max(axis=1)
    return tr.rolling(period, min_periods=period).mean()


def ranking_score(df: pd.DataFrame, model: str = "momentum", lookback: int = 20) -> pd.Series:
    """Return a score series aligned to the frame's timestamps (higher = stronger)."""
    close = _close_series(df)
    model = str(model or "momentum").strip().lower()
    lookback = max(2, int(lookback))
    if model in {"momentum", "mom", "return"}:
        score = close.pct_change(lookback)
    elif model in {"rsi"}:
        score = rsi(close, period=lookback)
    elif model in {"ma_trend", "trend", "sma"}:
        sma = close.rolling(lookback, min_periods=lookback).mean()
        score = close / sma - 1.0
    elif model in {"rsi_momentum", "combo"}:
        mom = close.pct_change(lookback)
        r = rsi(close, period=min(14, lookback))
        score = mom.rank(pct=True) + (r / 100.0)
    else:
        raise ValueError(f"Unknown ranking model: {model}")
    score.index = close.index
    return score


def panel_scores(bars: pd.DataFrame, model: str = "momentum", lookback: int = 20) -> pd.DataFrame:
    """Long panel: timestamp, isin, score."""
    if bars is None or bars.empty:
        return pd.DataFrame(columns=["timestamp", "isin", "score"])
    rows = []
    key = "isin" if "isin" in bars.columns else "symbol"
    for isin, grp in bars.groupby(key, sort=False):
        g = grp.sort_values("timestamp" if "timestamp" in grp.columns else grp.index.name or "timestamp")
        score = ranking_score(g, model=model, lookback=lookback)
        rows.append(pd.DataFrame({"timestamp": score.index, "isin": str(isin), "score": score.to_numpy()}))
    return pd.concat(rows, ignore_index=True) if rows else pd.DataFrame(columns=["timestamp", "isin", "score"])


def _ohlcv_for_backtest(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    rename = {}
    for src, dest in (("open", "Open"), ("high", "High"), ("low", "Low"), ("close", "Close"), ("volume", "Volume")):
        if src in out.columns and dest not in out.columns:
            rename[src] = dest
    out = out.rename(columns=rename)
    if "timestamp" in out.columns:
        out["Timestamp"] = pd.to_datetime(out["timestamp"])
        out = out.set_index("Timestamp")
    elif "Timestamp" in out.columns:
        out = out.set_index("Timestamp")
    cols = [c for c in ("Open", "High", "Low", "Close", "Volume") if c in out.columns]
    return out[cols].dropna()


def strategy_position_series(df: pd.DataFrame, code: str) -> pd.Series:
    """Run a compiled QuantDesk strategy on one symbol and return 1 when long, else 0.

    Uses the existing AST-sandboxed compiler. Failures yield a flat series so one
    bad symbol cannot abort a universe run.
    """
    frame = _ohlcv_for_backtest(df)
    index = frame.index
    flat = pd.Series(0, index=index, dtype="int64")
    if frame.empty or not code:
        return flat
    try:
        from quantdesk.backtest.engine import make_backtest

        bt = make_backtest(frame, code, init_cash=1_000_000.0, total_commission=0.0, margin=1.0)
        stats = bt.run()
        trades = stats.get("_trades") if hasattr(stats, "get") else stats["_trades"]
        pos = flat.copy()
        if trades is None or len(trades) == 0:
            return pos
        for _, tr in trades.iterrows():
            entry = pd.Timestamp(tr["EntryTime"])
            exit_ = pd.Timestamp(tr["ExitTime"]) if pd.notna(tr.get("ExitTime")) else index[-1]
            pos.loc[(pos.index >= entry) & (pos.index <= exit_)] = 1
        return pos
    except Exception as exc:  # noqa: BLE001
        log.warning("Strategy signal extraction failed: %s", exc)
        return flat


def pine_score_series(df: pd.DataFrame, script: str, params: Optional[dict] = None) -> pd.Series:
    """Evaluate a Pine indicator and use the first plot as a ranking score."""
    from quantdesk.strategy.pine.engine import compute_pine_indicator

    frame = _ohlcv_for_backtest(df)
    if frame.empty:
        return pd.Series(dtype="float64")
    out = compute_pine_indicator(
        script,
        frame["Open"],
        frame["High"],
        frame["Low"],
        frame["Close"],
        frame["Volume"] if "Volume" in frame.columns else None,
        index=frame.index,
        params=params or {},
    )
    arr = out[0] if isinstance(out, tuple) else out
    return pd.Series(np.asarray(arr, dtype="float64"), index=frame.index)
