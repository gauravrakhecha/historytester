"""OHLCV helpers and causal indicator series for research modules."""
from __future__ import annotations

from typing import Optional

import numpy as np
import pandas as pd

OHLCV_COLS = ("open", "high", "low", "close", "volume")


def as_ohlcv(df: pd.DataFrame) -> pd.DataFrame:
    """Return a tz-naive IST OHLCV frame indexed by timestamp."""
    if df is None or df.empty:
        return pd.DataFrame(columns=list(OHLCV_COLS))
    frame = df.copy()
    if not isinstance(frame.index, pd.DatetimeIndex):
        lookup = {str(c).lower(): c for c in frame.columns}
        for key in ("timestamp", "time", "datetime", "date"):
            if key in lookup:
                frame = frame.set_index(lookup[key])
                break
        else:
            raise ValueError("OHLCV frame needs a datetime index or a timestamp column.")
    frame.index = pd.to_datetime(frame.index)
    if getattr(frame.index, "tz", None) is not None:
        frame.index = frame.index.tz_convert("Asia/Kolkata").tz_localize(None)
    lookup = {str(c).lower(): c for c in frame.columns}
    out = pd.DataFrame(index=frame.index)
    for name in ("open", "high", "low", "close"):
        if name not in lookup:
            raise ValueError(f"OHLCV frame is missing {name}.")
        out[name] = pd.to_numeric(frame[lookup[name]], errors="coerce")
    vol_col = lookup.get("volume")
    out["volume"] = pd.to_numeric(frame[vol_col], errors="coerce") if vol_col else 0.0
    out = out[~out.index.isna()].sort_index()
    out = out[~out.index.duplicated(keep="last")]
    return out.dropna(subset=["open", "high", "low", "close"])


def log_returns(close: pd.Series) -> pd.Series:
    px = pd.to_numeric(close, errors="coerce")
    return np.log(px / px.shift(1)).replace([np.inf, -np.inf], np.nan)


def true_range(frame: pd.DataFrame) -> pd.Series:
    prev = frame["close"].shift(1)
    high_low = frame["high"] - frame["low"]
    high_close = (frame["high"] - prev).abs()
    low_close = (frame["low"] - prev).abs()
    return pd.concat([high_low, high_close, low_close], axis=1).max(axis=1)


def atr(frame: pd.DataFrame, period: int = 14) -> pd.Series:
    tr = true_range(frame)
    return tr.ewm(alpha=1.0 / max(int(period), 1), adjust=False, min_periods=max(int(period), 1)).mean()


def ema(series: pd.Series, period: int) -> pd.Series:
    return pd.to_numeric(series, errors="coerce").ewm(span=max(int(period), 1), adjust=False).mean()


def rsi(close: pd.Series, period: int = 14) -> pd.Series:
    delta = pd.to_numeric(close, errors="coerce").diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    avg_gain = gain.ewm(alpha=1.0 / max(int(period), 1), adjust=False, min_periods=period).mean()
    avg_loss = loss.ewm(alpha=1.0 / max(int(period), 1), adjust=False, min_periods=period).mean()
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    out = 100.0 - (100.0 / (1.0 + rs))
    out = out.where(avg_loss != 0.0, 100.0)
    return out


def kama(close: pd.Series, period: int = 10, fast: int = 2, slow: int = 30) -> pd.Series:
    px = pd.to_numeric(close, errors="coerce")
    change = (px - px.shift(period)).abs()
    volatility = px.diff().abs().rolling(period, min_periods=period).sum()
    er = change / volatility.replace(0.0, np.nan)
    fast_sc = 2.0 / (fast + 1.0)
    slow_sc = 2.0 / (slow + 1.0)
    sc = (er * (fast_sc - slow_sc) + slow_sc) ** 2
    values = px.to_numpy(dtype=float)
    smooth = sc.to_numpy(dtype=float)
    out = np.full(len(values), np.nan)
    start = int(period)
    if len(values) <= start:
        return pd.Series(out, index=px.index)
    out[start] = values[start]
    for i in range(start + 1, len(values)):
        prev = out[i - 1]
        coeff = smooth[i] if np.isfinite(smooth[i]) else slow_sc ** 2
        if not np.isfinite(prev) or not np.isfinite(values[i]):
            out[i] = prev
            continue
        out[i] = prev + coeff * (values[i] - prev)
    return pd.Series(out, index=px.index)


def bollinger_width(close: pd.Series, period: int = 20, n_std: float = 2.0) -> pd.Series:
    mid = pd.to_numeric(close, errors="coerce").rolling(period, min_periods=period).mean()
    sd = pd.to_numeric(close, errors="coerce").rolling(period, min_periods=period).std(ddof=0)
    width = (2.0 * float(n_std) * sd) / mid.replace(0.0, np.nan)
    return width


def session_vwap(frame: pd.DataFrame) -> pd.Series:
    typical = (frame["high"] + frame["low"] + frame["close"]) / 3.0
    volume = frame["volume"].clip(lower=0.0).fillna(0.0)
    day = frame.index.normalize() if _is_intraday(frame.index) else pd.Series(0, index=frame.index)
    pv = typical * volume.replace(0.0, np.nan)
    grouped_pv = pv.groupby(day).cumsum()
    grouped_vol = volume.replace(0.0, np.nan).groupby(day).cumsum()
    vwap = grouped_pv / grouped_vol
    return vwap.fillna(typical)


def classic_pivots(frame: pd.DataFrame) -> pd.DataFrame:
    """Prior-bar (or prior-session) floor pivots. Causal: uses only completed history."""
    if _is_intraday(frame.index):
        daily = frame.resample("1D").agg({"high": "max", "low": "min", "close": "last"}).dropna()
        prev = daily.shift(1)
        pivot = (prev["high"] + prev["low"] + prev["close"]) / 3.0
        mapped = pivot.reindex(frame.index.normalize()).to_numpy()
        return pd.Series(mapped, index=frame.index, name="pivot")
    prev_high = frame["high"].shift(1)
    prev_low = frame["low"].shift(1)
    prev_close = frame["close"].shift(1)
    return (prev_high + prev_low + prev_close) / 3.0


def percentile_rank(series: pd.Series, window: int = 100) -> pd.Series:
    def _rank(values: np.ndarray) -> float:
        if len(values) == 0 or not np.isfinite(values[-1]):
            return np.nan
        finite = values[np.isfinite(values)]
        if len(finite) == 0:
            return np.nan
        return float((finite <= values[-1]).mean() * 100.0)

    return series.rolling(max(int(window), 2), min_periods=max(int(window) // 2, 2)).apply(_rank, raw=True)


def slope(series: pd.Series, lookback: int = 5) -> pd.Series:
    lag = max(int(lookback), 1)
    return (series - series.shift(lag)) / float(lag)


def _is_intraday(index: pd.DatetimeIndex) -> bool:
    if len(index) < 3:
        return False
    deltas = pd.Series(index).diff().dropna()
    if deltas.empty:
        return False
    median = deltas.median()
    return bool(median < pd.Timedelta(hours=12))


def is_intraday(frame: pd.DataFrame) -> bool:
    return _is_intraday(pd.DatetimeIndex(frame.index))


def htf_trend(frame: pd.DataFrame, period: int = 20) -> pd.Series:
    """Higher-timeframe EMA slope, shifted so the current bar is unused."""
    if is_intraday(frame):
        daily = frame["close"].resample("1D").last().dropna()
        trend = slope(ema(daily, period), 3).shift(1)
        mapped = trend.reindex(frame.index.normalize()).to_numpy()
        return pd.Series(mapped, index=frame.index)
    return slope(ema(frame["close"], max(period * 3, 30)), 5).shift(1)


def rolling_cost_hurdle(close: pd.Series, cost_bps: float) -> float:
    px = float(pd.to_numeric(close, errors="coerce").dropna().iloc[-1]) if len(close) else 0.0
    if px <= 0:
        return float(cost_bps) / 10_000.0
    return float(cost_bps) / 10_000.0
