"""Vectorized and stateful implementations of the supported ``ta.*`` library."""
from __future__ import annotations

from typing import Optional

import numpy as np
import pandas as pd

NAN = np.nan


def _as_array(x) -> np.ndarray:
    arr = np.asarray(x, dtype="float64")
    if arr.ndim == 0:
        return arr.reshape(1)
    return arr


def _scalar_number(n, name: str = "value") -> float:
    if isinstance(n, np.ndarray):
        if n.size == 0:
            raise ValueError(f"{name} is empty")
        flat = n.reshape(-1)
        finite = flat[np.isfinite(flat)]
        if finite.size == 0:
            raise ValueError(f"{name} is NA")
        n = finite[-1]
    return float(n)


def _length(n, name: str = "length") -> int:
    v = int(_scalar_number(n, name))
    if v < 1:
        raise ValueError(f"{name} must be >= 1, got {n!r}")
    return v


def sma(src, length) -> np.ndarray:
    n = _length(length)
    return pd.Series(_as_array(src), dtype="float64").rolling(n, min_periods=n).mean().to_numpy()


def ema(src, length) -> np.ndarray:
    n = _length(length)
    s = pd.Series(_as_array(src), dtype="float64")
    return s.ewm(span=n, adjust=False, min_periods=n).mean().to_numpy()


def rma(src, length) -> np.ndarray:
    """Wilder's RMA: SMA seed, then alpha = 1/length."""
    n = _length(length)
    x = _as_array(src)
    out = np.full(len(x), NAN, dtype="float64")
    if len(x) < n:
        return out
    seed = np.nanmean(x[:n]) if np.isfinite(x[:n]).any() else NAN
    # Match Pine: seed with SMA of first n values; if any NA in seed window, stay NA until a full window.
    window_ok = np.isfinite(x[:n]).all()
    if not window_ok:
        # Find first full finite window
        start = None
        for i in range(n - 1, len(x)):
            if np.isfinite(x[i - n + 1:i + 1]).all():
                start = i
                break
        if start is None:
            return out
        out[start] = float(np.mean(x[start - n + 1:start + 1]))
        alpha = 1.0 / n
        for i in range(start + 1, len(x)):
            prev = out[i - 1]
            cur = x[i]
            if not np.isfinite(cur) or not np.isfinite(prev):
                out[i] = prev if np.isfinite(prev) else NAN
            else:
                out[i] = alpha * cur + (1.0 - alpha) * prev
        return out
    out[n - 1] = float(np.mean(x[:n]))
    alpha = 1.0 / n
    for i in range(n, len(x)):
        prev = out[i - 1]
        cur = x[i]
        if not np.isfinite(cur):
            out[i] = prev
        else:
            out[i] = alpha * cur + (1.0 - alpha) * prev
    return out


def wma(src, length) -> np.ndarray:
    n = _length(length)
    x = _as_array(src)
    w = np.arange(1, n + 1, dtype="float64")
    w /= w.sum()
    out = np.full(len(x), NAN, dtype="float64")
    if len(x) < n:
        return out
    for i in range(n - 1, len(x)):
        window = x[i - n + 1:i + 1]
        if not np.isfinite(window).all():
            continue
        out[i] = float(np.dot(window, w))
    return out


def vwma(src, length, volume) -> np.ndarray:
    n = _length(length)
    s = _as_array(src)
    v = _as_array(volume)
    num = pd.Series(s * v).rolling(n, min_periods=n).sum()
    den = pd.Series(v).rolling(n, min_periods=n).sum().replace(0, np.nan)
    return (num / den).to_numpy()


def rsi(src, length) -> np.ndarray:
    n = _length(length)
    x = _as_array(src)
    delta = np.diff(x, prepend=NAN)
    gain = np.where(np.isfinite(delta), np.maximum(delta, 0.0), NAN)
    loss = np.where(np.isfinite(delta), np.maximum(-delta, 0.0), NAN)
    avg_gain = rma(gain, n)
    avg_loss = rma(loss, n)
    with np.errstate(divide="ignore", invalid="ignore"):
        rs = avg_gain / avg_loss
        out = 100.0 - (100.0 / (1.0 + rs))
    out = np.where(~np.isfinite(avg_gain) | ~np.isfinite(avg_loss), NAN, out)
    out = np.where((avg_loss == 0) & (avg_gain > 0), 100.0, out)
    out = np.where((avg_loss == 0) & (avg_gain == 0), 0.0, out)
    return out


def true_range(high, low, close) -> np.ndarray:
    h = _as_array(high)
    l = _as_array(low)
    c = _as_array(close)
    prev_c = np.roll(c, 1)
    prev_c[0] = NAN
    tr = np.nanmax(np.vstack([h - l, np.abs(h - prev_c), np.abs(l - prev_c)]), axis=0)
    tr[0] = h[0] - l[0] if len(h) else tr[0]
    return tr


def atr(high, low, close, length) -> np.ndarray:
    return rma(true_range(high, low, close), length)


def stdev(src, length) -> np.ndarray:
    n = _length(length)
    return pd.Series(_as_array(src), dtype="float64").rolling(n, min_periods=n).std(ddof=0).to_numpy()


def highest(src, length) -> np.ndarray:
    n = _length(length)
    return pd.Series(_as_array(src), dtype="float64").rolling(n, min_periods=n).max().to_numpy()


def lowest(src, length) -> np.ndarray:
    n = _length(length)
    return pd.Series(_as_array(src), dtype="float64").rolling(n, min_periods=n).min().to_numpy()


def change(src, length=1) -> np.ndarray:
    n = int(_scalar_number(length, "length"))
    if n < 0:
        raise ValueError("change length must be >= 0")
    x = _as_array(src)
    out = np.full(len(x), NAN, dtype="float64")
    if n == 0:
        return np.zeros(len(x), dtype="float64")
    if len(x) > n:
        out[n:] = x[n:] - x[:-n]
    return out


def crossover(a, b) -> np.ndarray:
    x = _as_array(a)
    y = _as_array(b)
    prev_x = np.roll(x, 1)
    prev_y = np.roll(y, 1)
    prev_x[0] = NAN
    prev_y[0] = NAN
    cond = (prev_x <= prev_y) & (x > y) & np.isfinite(x) & np.isfinite(y) & np.isfinite(prev_x) & np.isfinite(prev_y)
    return cond.astype("float64")


def crossunder(a, b) -> np.ndarray:
    x = _as_array(a)
    y = _as_array(b)
    prev_x = np.roll(x, 1)
    prev_y = np.roll(y, 1)
    prev_x[0] = NAN
    prev_y[0] = NAN
    cond = (prev_x >= prev_y) & (x < y) & np.isfinite(x) & np.isfinite(y) & np.isfinite(prev_x) & np.isfinite(prev_y)
    return cond.astype("float64")


def pivothigh(src, left, right) -> np.ndarray:
    left_n = _length(left, "leftbars")
    right_n = _length(right, "rightbars")
    x = _as_array(src)
    n = len(x)
    out = np.full(n, NAN, dtype="float64")
    for i in range(left_n + right_n, n):
        pivot_i = i - right_n
        val = x[pivot_i]
        if not np.isfinite(val):
            continue
        left_win = x[pivot_i - left_n:pivot_i]
        right_win = x[pivot_i + 1:pivot_i + right_n + 1]
        if left_win.size != left_n or right_win.size != right_n:
            continue
        if np.all(val > left_win) and np.all(val > right_win):
            out[i] = val
    return out


def pivotlow(src, left, right) -> np.ndarray:
    left_n = _length(left, "leftbars")
    right_n = _length(right, "rightbars")
    x = _as_array(src)
    n = len(x)
    out = np.full(n, NAN, dtype="float64")
    for i in range(left_n + right_n, n):
        pivot_i = i - right_n
        val = x[pivot_i]
        if not np.isfinite(val):
            continue
        left_win = x[pivot_i - left_n:pivot_i]
        right_win = x[pivot_i + 1:pivot_i + right_n + 1]
        if left_win.size != left_n or right_win.size != right_n:
            continue
        if np.all(val < left_win) and np.all(val < right_win):
            out[i] = val
    return out


def valuewhen(cond, src, occurrence=0) -> np.ndarray:
    occ = int(_scalar_number(occurrence, "occurrence"))
    if occ < 0:
        raise ValueError("occurrence must be >= 0")
    c = _as_array(cond)
    s = _as_array(src)
    out = np.full(len(s), NAN, dtype="float64")
    hits: list[float] = []
    for i in range(len(s)):
        if np.isfinite(c[i]) and c[i] != 0:
            hits.append(float(s[i]) if np.isfinite(s[i]) else NAN)
        if len(hits) > occ:
            out[i] = hits[-1 - occ]
    return out


def percentile_nearest_rank(src, length, percentage) -> np.ndarray:
    n = _length(length)
    pct = float(_scalar_number(percentage, "percentage"))
    x = _as_array(src)
    out = np.full(len(x), NAN, dtype="float64")
    rank = int(np.ceil(pct / 100.0 * n))
    rank = min(max(rank, 1), n)
    for i in range(n - 1, len(x)):
        window = x[i - n + 1:i + 1]
        if not np.isfinite(window).all():
            continue
        ordered = np.sort(window)
        out[i] = float(ordered[rank - 1])
    return out


def linreg(src, length, offset=0) -> np.ndarray:
    n = _length(length)
    off = int(_scalar_number(offset, "offset"))
    x = _as_array(src)
    out = np.full(len(x), NAN, dtype="float64")
    t = np.arange(n, dtype="float64")
    t_mean = t.mean()
    denom = ((t - t_mean) ** 2).sum()
    for i in range(n - 1, len(x)):
        window = x[i - n + 1:i + 1]
        if not np.isfinite(window).all() or denom == 0:
            continue
        slope = ((t - t_mean) * (window - window.mean())).sum() / denom
        intercept = window.mean() - slope * t_mean
        out[i] = intercept + slope * (n - 1 - off)
    return out


def vwap(src, volume, index: Optional[pd.Index] = None) -> np.ndarray:
    """Session VWAP. Resets on calendar-date change when a datetime index is provided."""
    s = _as_array(src)
    v = _as_array(volume)
    n = len(s)
    out = np.full(n, NAN, dtype="float64")
    if n == 0:
        return out
    dates = None
    if index is not None:
        try:
            dates = pd.DatetimeIndex(index).normalize()
        except Exception:
            dates = None
    cum_pv = 0.0
    cum_v = 0.0
    prev_day = None
    for i in range(n):
        day = dates[i] if dates is not None and i < len(dates) else None
        if day is not None and prev_day is not None and day != prev_day:
            cum_pv = 0.0
            cum_v = 0.0
        prev_day = day
        if np.isfinite(s[i]) and np.isfinite(v[i]):
            cum_pv += float(s[i]) * float(v[i])
            cum_v += float(v[i])
        out[i] = cum_pv / cum_v if cum_v else NAN
    return out
