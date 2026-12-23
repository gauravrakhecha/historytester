"""Market DNA profiler and automatic strategy-family recommender."""
from __future__ import annotations

import numpy as np
import pandas as pd

from quantdesk.research.ohlcv import (
    as_ohlcv,
    atr,
    is_intraday,
    log_returns,
    percentile_rank,
)

TREND_FAMILIES = ("Breakout", "Trend-Following", "Adaptive MA")
REVERT_FAMILIES = ("Mean-Reversion", "RSI", "VWAP Fade")
SQUEEZE_FAMILIES = ("Vol-Compression Squeeze",)


def hurst_exponent(close: pd.Series, *, min_obs: int = 64) -> float:
    """Hurst exponent of a price series. H > 0.5 is persistent / trending."""
    px = pd.to_numeric(close, errors="coerce").dropna().to_numpy(dtype=float)
    if len(px) < min_obs:
        return float("nan")
    try:
        from hurst import compute_Hc

        h, _c, _data = compute_Hc(px, kind="price", simplified=True)
        if np.isfinite(h):
            return float(h)
    except Exception:  # noqa: BLE001
        pass
    return _rs_hurst(px)


def _rs_hurst(prices: np.ndarray) -> float:
    rets = np.diff(np.log(np.clip(prices, 1e-12, None)))
    n = len(rets)
    if n < 32:
        return float("nan")
    sizes = []
    rs_vals = []
    for size in (8, 16, 32, 64, 128):
        if size * 2 > n:
            continue
        chunks = n // size
        rs_chunk = []
        for i in range(chunks):
            window = rets[i * size : (i + 1) * size]
            centered = window - window.mean()
            walk = np.cumsum(centered)
            r = walk.max() - walk.min()
            s = window.std(ddof=1)
            if s > 0:
                rs_chunk.append(r / s)
        if rs_chunk:
            sizes.append(size)
            rs_vals.append(float(np.mean(rs_chunk)))
    if len(sizes) < 2:
        return float("nan")
    slope, _intercept = np.polyfit(np.log(sizes), np.log(rs_vals), 1)
    return float(slope)


def variance_ratio(returns: pd.Series, q: int = 5) -> float:
    """Lo-MacKinlay overlapping variance ratio. VR > 1 trends; VR < 1 mean-reverts."""
    r = pd.to_numeric(returns, errors="coerce").dropna().to_numpy(dtype=float)
    q = max(int(q), 2)
    if len(r) < q * 4:
        return float("nan")
    mu = float(r.mean())
    var1 = float(np.mean((r - mu) ** 2))
    if var1 <= 0:
        return float("nan")
    rolled = pd.Series(r).rolling(q).sum().dropna().to_numpy(dtype=float)
    varq = float(np.mean((rolled - q * mu) ** 2))
    return float(varq / (q * var1))


def lag_autocorr(returns: pd.Series, lag: int = 1) -> float:
    r = pd.to_numeric(returns, errors="coerce").dropna()
    if len(r) <= lag + 2:
        return float("nan")
    return float(r.autocorr(lag=int(lag)))


def vol_clustering(returns: pd.Series, lag: int = 1) -> float:
    """Lag autocorrelation of squared returns (ARCH / volatility clustering)."""
    r = pd.to_numeric(returns, errors="coerce").dropna()
    if len(r) <= lag + 2:
        return float("nan")
    return float((r ** 2).autocorr(lag=int(lag)))


def atr_compression_percentile(frame: pd.DataFrame, period: int = 14, window: int = 100) -> float:
    series = atr(frame, period)
    ranks = percentile_rank(series, window=window)
    last = ranks.dropna()
    return float(last.iloc[-1]) if len(last) else float("nan")


def tod_edge(frame: pd.DataFrame) -> dict:
    """Mean return by clock hour when the series is intraday."""
    if not is_intraday(frame):
        return {"available": False, "best_hour": None, "worst_hour": None, "by_hour": {}}
    rets = frame["close"].pct_change()
    hours = frame.index.hour
    grouped = rets.groupby(hours).mean().dropna()
    if grouped.empty:
        return {"available": False, "best_hour": None, "worst_hour": None, "by_hour": {}}
    by_hour = {int(h): float(v) for h, v in grouped.items()}
    best = int(grouped.idxmax())
    worst = int(grouped.idxmin())
    return {
        "available": True,
        "best_hour": best,
        "worst_hour": worst,
        "best_hour_mean": float(grouped.loc[best]),
        "worst_hour_mean": float(grouped.loc[worst]),
        "by_hour": by_hour,
    }


def return_moments(returns: pd.Series) -> dict:
    r = pd.to_numeric(returns, errors="coerce").dropna()
    if len(r) < 8:
        return {"skewness": float("nan"), "kurtosis": float("nan"), "n": int(len(r))}
    return {
        "skewness": float(r.skew()),
        "kurtosis": float(r.kurtosis() + 3.0),
        "n": int(len(r)),
    }


def profile_symbol(
    df: pd.DataFrame,
    *,
    symbol: str = "",
    vr_lag: int = 5,
    atr_period: int = 14,
    cost_bps: float = 8.0,
    hurdle_multiple: float = 2.0,
) -> dict:
    """Statistical DNA of one OHLCV series plus a cost-aware recommendation."""
    frame = as_ohlcv(df)
    rets = log_returns(frame["close"])
    moments = return_moments(rets)
    atr_series = atr(frame, atr_period)
    last_atr = float(atr_series.dropna().iloc[-1]) if atr_series.notna().any() else float("nan")
    last_close = float(frame["close"].iloc[-1]) if len(frame) else float("nan")
    atr_pct = float(last_atr / last_close) if last_close and np.isfinite(last_atr) else float("nan")
    profile = {
        "symbol": symbol,
        "bars": int(len(frame)),
        "hurst": hurst_exponent(frame["close"]),
        "variance_ratio": variance_ratio(rets, q=vr_lag),
        "lag1_autocorr": lag_autocorr(rets, 1),
        "vol_clustering": vol_clustering(rets, 1),
        "atr": last_atr,
        "atr_pct": atr_pct,
        "atr_compression_percentile": atr_compression_percentile(frame, period=atr_period),
        "tod_edge": tod_edge(frame),
        "skewness": moments["skewness"],
        "kurtosis": moments["kurtosis"],
        "intraday": is_intraday(frame),
        "cost_bps": float(cost_bps),
    }
    profile["recommendation"] = recommend_strategies(
        profile, cost_bps=cost_bps, hurdle_multiple=hurdle_multiple
    )
    return profile


def recommend_strategies(
    profile: dict,
    *,
    cost_bps: float = 8.0,
    hurdle_multiple: float = 2.0,
) -> dict:
    """Map DNA to strategy families and apply a round-trip cost hurdle."""
    hurst = _finite(profile.get("hurst"))
    vr = _finite(profile.get("variance_ratio"))
    acf = _finite(profile.get("lag1_autocorr"))
    compress = _finite(profile.get("atr_compression_percentile"))
    atr_pct = _finite(profile.get("atr_pct"))
    cost = float(cost_bps) / 10_000.0
    expected_move = atr_pct if np.isfinite(atr_pct) else 0.0
    hurdle = cost * float(hurdle_multiple)
    clears = bool(expected_move >= hurdle) if hurdle > 0 else True

    families: list[str] = []
    reasons: list[str] = []
    regime = "mixed"
    if np.isfinite(compress) and compress <= 20.0:
        families.extend(SQUEEZE_FAMILIES)
        reasons.append(f"ATR compression percentile {compress:.1f} is in the squeeze zone.")
        regime = "squeeze"
    trending = (np.isfinite(hurst) and hurst >= 0.55) or (np.isfinite(vr) and vr >= 1.05) or (
        np.isfinite(acf) and acf >= 0.05
    )
    reverting = (np.isfinite(hurst) and hurst <= 0.45) or (np.isfinite(vr) and vr <= 0.95) or (
        np.isfinite(acf) and acf <= -0.05
    )
    if trending and not reverting:
        families.extend(TREND_FAMILIES)
        reasons.append("Hurst / variance ratio / lag autocorrelation point to persistence.")
        regime = "trend" if regime == "mixed" else regime
    elif reverting and not trending:
        families.extend(REVERT_FAMILIES)
        reasons.append("Hurst / variance ratio / lag autocorrelation point to mean reversion.")
        regime = "mean_reversion" if regime == "mixed" else regime
    elif trending and reverting:
        families.extend(("Adaptive MA", "RSI"))
        reasons.append("DNA is mixed; prefer adaptive filters over a single style.")
        regime = "mixed"
    else:
        families.extend(("Adaptive MA",))
        reasons.append("DNA is inconclusive; start with an adaptive moving average.")

    if not clears:
        reasons.append(
            f"Typical ATR move {expected_move:.4%} does not clear the "
            f"{hurdle_multiple:.1f}x round-trip cost hurdle of {hurdle:.4%}."
        )
    tod = profile.get("tod_edge") or {}
    if tod.get("available") and tod.get("best_hour") is not None:
        reasons.append(f"Intraday edge concentrates around hour {int(tod['best_hour']):02d}:00 IST.")

    # Preserve order, drop duplicates.
    ordered = list(dict.fromkeys(families))
    return {
        "regime": regime,
        "families": ordered,
        "primary": ordered[0] if ordered else "Adaptive MA",
        "clears_cost_hurdle": clears,
        "expected_move": expected_move,
        "cost_hurdle": hurdle,
        "tradeable": bool(clears and ordered),
        "reasons": reasons,
    }


def profile_universe(
    bars: pd.DataFrame,
    *,
    symbol_col: str = "symbol",
    cost_bps: float = 8.0,
    hurdle_multiple: float = 2.0,
) -> pd.DataFrame:
    """Profile every symbol in a long lake frame (one row per symbol)."""
    if bars is None or bars.empty:
        return pd.DataFrame()
    key = symbol_col if symbol_col in bars.columns else ("isin" if "isin" in bars.columns else None)
    rows = []
    groups = bars.groupby(key, sort=True) if key else [(None, bars)]
    for name, grp in groups:
        profile = profile_symbol(
            grp, symbol=str(name or ""), cost_bps=cost_bps, hurdle_multiple=hurdle_multiple
        )
        rec = profile["recommendation"]
        rows.append({
            "symbol": profile["symbol"],
            "bars": profile["bars"],
            "hurst": profile["hurst"],
            "variance_ratio": profile["variance_ratio"],
            "lag1_autocorr": profile["lag1_autocorr"],
            "vol_clustering": profile["vol_clustering"],
            "atr_compression_percentile": profile["atr_compression_percentile"],
            "skewness": profile["skewness"],
            "kurtosis": profile["kurtosis"],
            "regime": rec["regime"],
            "primary": rec["primary"],
            "families": ", ".join(rec["families"]),
            "clears_cost_hurdle": rec["clears_cost_hurdle"],
            "tradeable": rec["tradeable"],
        })
    return pd.DataFrame(rows)


def _finite(value) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return float("nan")
    return out if np.isfinite(out) else float("nan")
