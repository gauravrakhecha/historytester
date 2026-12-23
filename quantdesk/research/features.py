"""Zero-lookahead pre-event feature vectors.

Every snapshot uses bars strictly before the event bar. The event bar itself
and every later bar are excluded from the numerical state.
"""
from __future__ import annotations

from typing import Optional, Sequence

import numpy as np
import pandas as pd

from quantdesk.research.ohlcv import (
    as_ohlcv,
    atr,
    bollinger_width,
    classic_pivots,
    ema,
    htf_trend,
    kama,
    percentile_rank,
    rsi,
    session_vwap,
    slope,
)

FEATURE_NAMES = (
    "atr_compression_pct",
    "bb_width_pct",
    "volume_ratio",
    "ema_slope",
    "kama_slope",
    "rsi",
    "momentum",
    "vwap_distance",
    "pivot_distance",
    "body_ratio",
    "upper_wick",
    "lower_wick",
    "htf_trend",
)

FORWARD_HORIZONS = (5, 15, 30, 60)


def extract_pre_event_vector(
    df: pd.DataFrame,
    event_index: int,
    *,
    lookback: int = 20,
    atr_period: int = 14,
) -> dict:
    """Snapshot the feature vector from bars strictly before ``event_index``.

    ``event_index`` is the integer position of the bar where the event fired.
    Features are computed on ``df.iloc[:event_index]`` only.
    """
    frame = as_ohlcv(df)
    event_index = int(event_index)
    if event_index <= 1 or event_index > len(frame):
        raise ValueError("event_index must point at a bar that has prior history.")
    prior = frame.iloc[:event_index]
    if len(prior) < max(lookback, atr_period) + 2:
        raise ValueError("Not enough pre-event bars to snapshot a feature vector.")
    return _vector_from_prior(prior, lookback=lookback, atr_period=atr_period)


def extract_latest_vector(df: pd.DataFrame, *, lookback: int = 20, atr_period: int = 14) -> dict:
    """Feature vector of the latest completed history, including the last bar.

    Used for live analog scans of the current state. This is not an event
    snapshot: the last bar is treated as already closed.
    """
    frame = as_ohlcv(df)
    if len(frame) < max(lookback, atr_period) + 2:
        raise ValueError("Not enough bars to snapshot a feature vector.")
    return _vector_from_prior(frame, lookback=lookback, atr_period=atr_period)


def vector_array(features: dict) -> np.ndarray:
    return np.asarray([_num(features.get(name)) for name in FEATURE_NAMES], dtype=float)


def attach_forward_outcomes(
    df: pd.DataFrame,
    event_index: int,
    direction: int,
    *,
    horizons: Sequence[int] = FORWARD_HORIZONS,
) -> dict:
    """Forward returns, MFE and MAE after the event bar. Outcomes may use future bars."""
    frame = as_ohlcv(df)
    i = int(event_index)
    side = 1 if int(direction) >= 0 else -1
    if i < 0 or i >= len(frame):
        raise ValueError("event_index is outside the frame.")
    entry = float(frame["close"].iloc[i])
    out: dict = {}
    max_h = max(int(h) for h in horizons)
    end = min(len(frame) - 1, i + max_h)
    window = frame.iloc[i : end + 1]
    if entry <= 0 or window.empty:
        for h in horizons:
            out[f"fwd_ret_{int(h)}"] = float("nan")
        out.update({"mfe": float("nan"), "mae": float("nan"), "hit": 0})
        return out
    if side > 0:
        mfe = float(window["high"].max() / entry - 1.0)
        mae = float(window["low"].min() / entry - 1.0)
    else:
        mfe = float(1.0 - window["low"].min() / entry)
        mae = float(1.0 - window["high"].max() / entry)
    hit_h = 15 if 15 in set(int(h) for h in horizons) else int(horizons[0])
    for h in horizons:
        j = i + int(h)
        if j >= len(frame):
            out[f"fwd_ret_{int(h)}"] = float("nan")
        else:
            raw = float(frame["close"].iloc[j] / entry - 1.0)
            out[f"fwd_ret_{int(h)}"] = side * raw
    fwd_hit = out.get(f"fwd_ret_{hit_h}")
    out["mfe"] = mfe
    out["mae"] = mae
    out["hit"] = int(np.isfinite(fwd_hit) and fwd_hit > 0)
    return out


def build_event_dataset(
    df: pd.DataFrame,
    events: pd.DataFrame,
    *,
    lookback: int = 20,
    atr_period: int = 14,
) -> pd.DataFrame:
    """Join zero-lookahead features and forward outcomes onto detected events."""
    frame = as_ohlcv(df)
    if events is None or events.empty:
        return pd.DataFrame()
    rows = []
    index = frame.index
    for rec in events.itertuples(index=False):
        ts = pd.Timestamp(rec.event_time)
        loc = int(index.get_indexer([ts])[0])
        if loc < 0:
            loc = int(getattr(rec, "bar_index", -1))
        if loc < 0:
            continue
        try:
            feats = extract_pre_event_vector(frame, loc, lookback=lookback, atr_period=atr_period)
        except ValueError:
            continue
        outcomes = attach_forward_outcomes(frame, loc, int(rec.direction))
        row = {
            "event_time": ts,
            "symbol": getattr(rec, "symbol", ""),
            "isin": getattr(rec, "isin", ""),
            "event_type": rec.event_type,
            "direction": int(rec.direction),
            "bar_index": loc,
            "strength": float(getattr(rec, "strength", np.nan)),
            **{name: feats[name] for name in FEATURE_NAMES},
            **outcomes,
        }
        rows.append(row)
    return pd.DataFrame(rows)


def _vector_from_prior(prior: pd.DataFrame, *, lookback: int, atr_period: int) -> dict:
    atr_s = atr(prior, atr_period)
    bb = bollinger_width(prior["close"])
    vol_ma = prior["volume"].rolling(lookback, min_periods=max(lookback // 2, 2)).mean()
    ema_s = ema(prior["close"], lookback)
    kama_s = kama(prior["close"], period=min(lookback, 10))
    rsi_s = rsi(prior["close"], 14)
    vwap = session_vwap(prior)
    pivot = classic_pivots(prior)
    htf = htf_trend(prior)
    last = prior.iloc[-1]
    rng = float(last["high"] - last["low"])
    body = abs(float(last["close"] - last["open"]))
    upper = float(last["high"] - max(last["open"], last["close"]))
    lower = float(min(last["open"], last["close"]) - last["low"])
    atr_last = float(atr_s.iloc[-1]) if np.isfinite(atr_s.iloc[-1]) else float("nan")
    close = float(last["close"])
    vol_ratio = float(last["volume"] / vol_ma.iloc[-1]) if vol_ma.iloc[-1] and np.isfinite(vol_ma.iloc[-1]) else float("nan")
    mom = float(close / float(prior["close"].iloc[-1 - min(lookback, len(prior) - 1)]) - 1.0) if len(prior) > lookback else float("nan")
    feats = {
        "atr_compression_pct": _last(percentile_rank(atr_s, window=max(lookback * 5, 50))),
        "bb_width_pct": _last(percentile_rank(bb, window=max(lookback * 5, 50))),
        "volume_ratio": vol_ratio,
        "ema_slope": _last(slope(ema_s, 5) / atr_s.replace(0.0, np.nan)),
        "kama_slope": _last(slope(kama_s, 5) / atr_s.replace(0.0, np.nan)),
        "rsi": _last(rsi_s),
        "momentum": mom,
        "vwap_distance": float((close - float(vwap.iloc[-1])) / atr_last) if atr_last and np.isfinite(atr_last) else float("nan"),
        "pivot_distance": float((close - float(pivot.iloc[-1])) / atr_last) if atr_last and np.isfinite(pivot.iloc[-1]) else float("nan"),
        "body_ratio": float(body / rng) if rng > 0 else 0.0,
        "upper_wick": float(upper / rng) if rng > 0 else 0.0,
        "lower_wick": float(lower / rng) if rng > 0 else 0.0,
        "htf_trend": _last(htf / atr_s.replace(0.0, np.nan)) if isinstance(htf, pd.Series) else float("nan"),
        "asof_time": prior.index[-1],
        "asof_close": close,
        "lookback": int(lookback),
    }
    return feats


def _last(series: pd.Series) -> float:
    if series is None or len(series) == 0:
        return float("nan")
    value = series.iloc[-1]
    return float(value) if np.isfinite(value) else float("nan")


def _num(value) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return 0.0
    return out if np.isfinite(out) else 0.0
