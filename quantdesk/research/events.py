"""Configurable high-value event detector: flash trend, expansion, gap-and-go, exhaustion."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import numpy as np
import pandas as pd

from quantdesk.research.ohlcv import as_ohlcv, atr, bollinger_width, percentile_rank


@dataclass(frozen=True)
class EventSpec:
    flash_atr_mult: float = 2.5
    flash_bars: int = 5
    expansion_pct: float = 80.0
    compression_pct: float = 25.0
    gap_atr_mult: float = 0.8
    exhaustion_atr_mult: float = 2.0
    atr_period: int = 14
    lookback: int = 20


def detect_events(
    df: pd.DataFrame,
    spec: Optional[EventSpec] = None,
    *,
    symbol: str = "",
    isin: str = "",
) -> pd.DataFrame:
    """Scan one series for flash-trend, expansion, gap-and-go, and exhaustion events.

    An event is stamped on the bar where the condition first becomes true.
    Thresholds use ATR and ranges from *prior* bars so the event bar itself
    does not set its own trigger.
    """
    spec = spec or EventSpec()
    frame = as_ohlcv(df)
    if len(frame) < max(spec.atr_period + spec.flash_bars + 2, 30):
        return _empty_events()
    atr_s = atr(frame, spec.atr_period)
    prior_atr = atr_s.shift(1)
    bb = bollinger_width(frame["close"])
    bb_pct = percentile_rank(bb, window=max(spec.lookback * 5, 50))
    atr_pct = percentile_rank(atr_s, window=max(spec.lookback * 5, 50))
    prior_bb_pct = bb_pct.shift(1)
    prior_atr_pct = atr_pct.shift(1)
    donch_high = frame["high"].shift(1).rolling(spec.lookback, min_periods=spec.lookback).max()
    donch_low = frame["low"].shift(1).rolling(spec.lookback, min_periods=spec.lookback).min()

    rows: list[dict] = []
    close = frame["close"].to_numpy(dtype=float)
    open_ = frame["open"].to_numpy(dtype=float)
    high = frame["high"].to_numpy(dtype=float)
    low = frame["low"].to_numpy(dtype=float)
    idx = frame.index
    k = max(int(spec.flash_bars), 1)

    for i in range(max(k, spec.lookback, spec.atr_period) + 1, len(frame)):
        atr_ref = float(prior_atr.iloc[i]) if np.isfinite(prior_atr.iloc[i]) else float("nan")
        if not np.isfinite(atr_ref) or atr_ref <= 0:
            continue
        ts = idx[i]

        # Flash trend: close-to-close move over <= K bars exceeds N * prior ATR.
        window_move = close[i] - close[i - k]
        if abs(window_move) >= spec.flash_atr_mult * atr_ref:
            rows.append(_event(ts, symbol, isin, "flash_trend", 1 if window_move > 0 else -1, i, window_move / atr_ref))

        # Volatility expansion breakout: prior compression, then range expansion + Donchian break.
        compressed = (
            (np.isfinite(prior_bb_pct.iloc[i]) and prior_bb_pct.iloc[i] <= spec.compression_pct)
            or (np.isfinite(prior_atr_pct.iloc[i]) and prior_atr_pct.iloc[i] <= spec.compression_pct)
        )
        expanded = np.isfinite(atr_pct.iloc[i]) and atr_pct.iloc[i] >= spec.expansion_pct
        if compressed and expanded:
            if np.isfinite(donch_high.iloc[i]) and close[i] > donch_high.iloc[i]:
                rows.append(_event(ts, symbol, isin, "vol_expansion", 1, i, (close[i] - donch_high.iloc[i]) / atr_ref))
            elif np.isfinite(donch_low.iloc[i]) and close[i] < donch_low.iloc[i]:
                rows.append(_event(ts, symbol, isin, "vol_expansion", -1, i, (donch_low.iloc[i] - close[i]) / atr_ref))

        # Gap-and-go: open gaps versus prior close, then the bar continues in the gap direction.
        gap = open_[i] - close[i - 1]
        if abs(gap) >= spec.gap_atr_mult * atr_ref:
            continued = (gap > 0 and close[i] >= open_[i]) or (gap < 0 and close[i] <= open_[i])
            if continued:
                rows.append(_event(ts, symbol, isin, "gap_and_go", 1 if gap > 0 else -1, i, gap / atr_ref))

        # Exhaustion reversal: extended prior run, then a rejection wick and close against the run.
        run = close[i - 1] - close[i - 1 - k]
        body = abs(close[i] - open_[i])
        upper = high[i] - max(open_[i], close[i])
        lower = min(open_[i], close[i]) - low[i]
        rng = max(high[i] - low[i], 1e-12)
        if abs(run) >= spec.exhaustion_atr_mult * atr_ref:
            if run > 0 and upper / rng >= 0.45 and close[i] < open_[i]:
                rows.append(_event(ts, symbol, isin, "exhaustion_reversal", -1, i, run / atr_ref))
            elif run < 0 and lower / rng >= 0.45 and close[i] > open_[i]:
                rows.append(_event(ts, symbol, isin, "exhaustion_reversal", 1, i, abs(run) / atr_ref))

    if not rows:
        return _empty_events()
    out = pd.DataFrame(rows)
    return out.drop_duplicates(subset=["event_time", "event_type", "direction"], keep="first").reset_index(drop=True)


def detect_universe_events(
    bars: pd.DataFrame,
    spec: Optional[EventSpec] = None,
    *,
    symbol_col: str = "symbol",
) -> pd.DataFrame:
    if bars is None or bars.empty:
        return _empty_events()
    key = symbol_col if symbol_col in bars.columns else ("isin" if "isin" in bars.columns else None)
    frames = []
    groups = bars.groupby(key, sort=False) if key else [(None, bars)]
    for name, grp in groups:
        isin = str(grp["isin"].iloc[0]) if "isin" in grp.columns else ""
        symbol = str(name or (grp["symbol"].iloc[0] if "symbol" in grp.columns else ""))
        found = detect_events(grp, spec, symbol=symbol, isin=isin)
        if not found.empty:
            frames.append(found)
    return pd.concat(frames, ignore_index=True) if frames else _empty_events()


def _event(ts, symbol, isin, event_type, direction, bar, strength) -> dict:
    return {
        "event_time": pd.Timestamp(ts),
        "symbol": symbol,
        "isin": isin,
        "event_type": event_type,
        "direction": int(direction),
        "bar_index": int(bar),
        "strength": float(strength) if np.isfinite(strength) else float("nan"),
    }


def _empty_events() -> pd.DataFrame:
    return pd.DataFrame(
        columns=["event_time", "symbol", "isin", "event_type", "direction", "bar_index", "strength"]
    )
