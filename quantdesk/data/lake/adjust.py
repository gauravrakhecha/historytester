"""Corporate-action cumulative backward-adjustment factors.

Raw OHLCV stays in Parquet. Adjusted prices are computed at query time:

* splits / bonuses scale pre-ex-date OHLC by ``1/multiplier`` and volume by
  ``multiplier`` (same convention as ``quantdesk.data.corporate_actions``);
* cash dividends optionally apply a total-return factor
  ``(prev_close - dividend) / prev_close`` to bars before the ex-date.

Factors are strictly backward: the latest bar keeps factor 1.0 so the most
recent print matches the raw close.
"""
from __future__ import annotations

from typing import Iterable, Optional

import numpy as np
import pandas as pd


def split_bonus_multiplier(action_type: str, ratio: Optional[str]) -> float:
    """Return the share-count multiplier for a split or bonus.

    Bonus ``a:b`` means *a* new shares for every *b* held, so the multiplier is
    ``(a+b)/b``. Split ``a:b`` uses ``max(a,b)/min(a,b)`` to stay consistent with
    the existing QuantDesk corporate-action engine.
    """
    if not ratio or ":" not in str(ratio):
        return 1.0
    try:
        a, b = (float(x) for x in str(ratio).split(":", 1))
    except (TypeError, ValueError):
        return 1.0
    if a <= 0 or b <= 0:
        return 1.0
    kind = str(action_type or "").strip().upper()
    if "BONUS" in kind:
        return (a + b) / b
    if "SPLIT" in kind:
        return max(a, b) / min(a, b)
    return 1.0


def cumulative_factors(
    timestamps: pd.Series,
    close: pd.Series,
    actions: pd.DataFrame,
    *,
    adjust_dividends: bool = False,
) -> pd.DataFrame:
    """Return per-bar ``price_factor`` and ``volume_factor`` (backward, last=1)."""
    n = len(timestamps)
    price = np.ones(n, dtype="float64")
    volume = np.ones(n, dtype="float64")
    if n == 0:
        return pd.DataFrame({"price_factor": price, "volume_factor": volume})

    ts = pd.to_datetime(timestamps)
    dates = ts.dt.date.to_numpy()
    closes = pd.to_numeric(close, errors="coerce").to_numpy(dtype="float64")

    if actions is None or actions.empty:
        return pd.DataFrame({"price_factor": price, "volume_factor": volume})

    events = actions.copy()
    events["ex_date"] = pd.to_datetime(events["ex_date"], errors="coerce")
    events = events.dropna(subset=["ex_date"]).sort_values("ex_date", ascending=False)

    for _, ev in events.iterrows():
        ex = ev["ex_date"].date()
        kind = str(ev.get("action_type") or ev.get("name") or "").upper()
        mask = dates < ex
        if not mask.any():
            continue
        if "SPLIT" in kind or "BONUS" in kind:
            mult = split_bonus_multiplier(kind, ev.get("ratio"))
            if mult != 1.0:
                price[mask] /= mult
                volume[mask] *= mult
        elif adjust_dividends and "DIVIDEND" in kind:
            amount = ev.get("amount")
            try:
                div = float(amount)
            except (TypeError, ValueError):
                continue
            if div <= 0:
                continue
            prev_idx = np.where(dates < ex)[0]
            if len(prev_idx) == 0:
                continue
            prev_close = closes[prev_idx[-1]]
            if not np.isfinite(prev_close) or prev_close <= div:
                continue
            factor = (prev_close - div) / prev_close
            price[mask] *= factor

    return pd.DataFrame({"price_factor": price, "volume_factor": volume})


def apply_adjustment(
    bars: pd.DataFrame,
    actions: pd.DataFrame,
    *,
    adjust_dividends: bool = False,
) -> pd.DataFrame:
    """Return a copy of ``bars`` with adjusted OHLCV. Raw columns are preserved as ``raw_*``."""
    if bars is None or bars.empty:
        return bars.copy() if bars is not None else pd.DataFrame()
    out = bars.copy()
    ts_col = "timestamp" if "timestamp" in out.columns else "Timestamp"
    close_col = "close" if "close" in out.columns else "Close"
    factors = cumulative_factors(
        out[ts_col], out[close_col], actions, adjust_dividends=adjust_dividends
    )
    ohlc = [("open", "Open"), ("high", "High"), ("low", "Low"), ("close", "Close")]
    vol_names = [("volume", "Volume")]
    for lower, upper in ohlc:
        col = lower if lower in out.columns else upper
        if col in out.columns:
            out[f"raw_{lower}"] = out[col]
            out[col] = pd.to_numeric(out[col], errors="coerce") * factors["price_factor"].to_numpy()
    for lower, upper in vol_names:
        col = lower if lower in out.columns else upper
        if col in out.columns:
            out[f"raw_{lower}"] = out[col]
            out[col] = pd.to_numeric(out[col], errors="coerce") * factors["volume_factor"].to_numpy()
    out["price_factor"] = factors["price_factor"].to_numpy()
    out["volume_factor"] = factors["volume_factor"].to_numpy()
    return out


def actions_for_isin(actions: pd.DataFrame, isin: str) -> pd.DataFrame:
    if actions is None or actions.empty:
        return pd.DataFrame(columns=["isin", "ex_date", "action_type", "ratio", "amount"])
    key = str(isin).strip().upper()
    frame = actions.copy()
    frame["isin"] = frame["isin"].astype(str).str.upper()
    return frame[frame["isin"] == key].reset_index(drop=True)


def iter_isin_groups(bars: pd.DataFrame) -> Iterable[tuple[str, pd.DataFrame]]:
    if bars is None or bars.empty:
        return []
    key = "isin" if "isin" in bars.columns else None
    if key is None:
        yield "", bars
        return
    for isin, grp in bars.groupby(bars["isin"].astype(str).str.upper(), sort=False):
        yield str(isin), grp.sort_values("timestamp" if "timestamp" in grp.columns else grp.columns[0])
