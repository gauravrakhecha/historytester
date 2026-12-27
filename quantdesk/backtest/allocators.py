"""Institutional portfolio allocation modes.

HRP, inverse-volatility / equal-risk-contribution, and minimum-volatility
weights. Uses PyPortfolioOpt when that extra is installed; otherwise a
deterministic NumPy/SciPy implementation. Returns used for a rebalance on
date ``t`` are taken strictly before ``t`` (zero lookahead). Short history
or a singular covariance falls back to equal weight.
"""
from __future__ import annotations

from typing import Mapping, Optional, Sequence

import numpy as np
import pandas as pd
from scipy.cluster.hierarchy import leaves_list, linkage
from scipy.optimize import minimize
from scipy.spatial.distance import squareform

from quantdesk.backtest.optional_deps import has_pypfopt, pypfopt_modules
from quantdesk.core.logging import get_logger

log = get_logger("backtest.allocators")

ALLOCATION_MODES = ("hrp", "risk_parity", "min_vol")
SIZING_MODES = ("equal_weight", "fixed_value", "fixed_rupee", "atr", "hrp", "risk_parity", "min_vol")
MIN_HISTORY = 10
RIDGE = 1e-8


def canonical_sizing(mode: str) -> str:
    text = str(mode or "equal_weight").strip().lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "fixed_rupee": "fixed_value",
        "fixed": "fixed_value",
        "hrpopt": "hrp",
        "hierarchical_risk_parity": "hrp",
        "erc": "risk_parity",
        "inverse_vol": "risk_parity",
        "inv_vol": "risk_parity",
        "minvol": "min_vol",
        "minimum_volatility": "min_vol",
        "min_volatility": "min_vol",
    }
    return aliases.get(text, text)


def close_panel(bars: pd.DataFrame) -> pd.DataFrame:
    """Wide close matrix: index timestamps, columns ISINs."""
    if bars is None or bars.empty:
        return pd.DataFrame()
    frame = bars.copy()
    if "timestamp" not in frame.columns:
        if isinstance(frame.index, pd.DatetimeIndex):
            frame = frame.reset_index().rename(columns={frame.index.name or "index": "timestamp"})
        else:
            raise ValueError("Bars need a timestamp column.")
    key = "isin" if "isin" in frame.columns else "symbol"
    frame["timestamp"] = pd.to_datetime(frame["timestamp"])
    frame[key] = frame[key].astype(str)
    close_col = "close" if "close" in frame.columns else "Close"
    wide = frame.pivot_table(index="timestamp", columns=key, values=close_col, aggfunc="last")
    return wide.sort_index()


def returns_strictly_before(
    close: pd.DataFrame,
    as_of,
    lookback: int,
    names: Optional[Sequence[str]] = None,
) -> pd.DataFrame:
    """Simple returns using closes with timestamp **strictly before** ``as_of``."""
    if close is None or close.empty:
        return pd.DataFrame()
    cutoff = pd.Timestamp(as_of)
    hist = close.loc[close.index < cutoff]
    if names:
        cols = [c for c in names if c in hist.columns]
        hist = hist[cols]
    hist = hist.dropna(axis=1, how="all")
    rets = hist.pct_change().replace([np.inf, -np.inf], np.nan).dropna(how="all")
    lookback = max(2, int(lookback or 0))
    if len(rets) > lookback:
        rets = rets.iloc[-lookback:]
    return rets.dropna(axis=1, how="any")


def equal_weights(names: Sequence[str]) -> pd.Series:
    names = [str(n) for n in names]
    if not names:
        return pd.Series(dtype="float64")
    w = 1.0 / len(names)
    return pd.Series({n: w for n in names}, dtype="float64")


def _as_cov(returns: pd.DataFrame) -> pd.DataFrame:
    cov = returns.cov()
    cov = cov.replace([np.inf, -np.inf], np.nan).fillna(0.0)
    return cov


def regularize_covariance(cov: pd.DataFrame, ridge: float = RIDGE) -> pd.DataFrame:
    """Shrink toward the diagonal and add a ridge so the matrix is invertible."""
    if cov is None or cov.empty:
        return pd.DataFrame()
    values = cov.to_numpy(dtype="float64")
    values = np.nan_to_num(values, nan=0.0, posinf=0.0, neginf=0.0)
    values = 0.5 * (values + values.T)
    diag = np.diag(np.diag(values))
    shrunk = 0.9 * values + 0.1 * diag
    n = shrunk.shape[0]
    scale = float(np.mean(np.diag(shrunk))) if n else 1.0
    if not np.isfinite(scale) or scale <= 0:
        scale = 1.0
    shrunk = shrunk + np.eye(n) * max(float(ridge), 1e-12) * scale
    return pd.DataFrame(shrunk, index=cov.index, columns=cov.columns)


def _history_ok(returns: pd.DataFrame, min_history: int = MIN_HISTORY) -> bool:
    if returns is None or returns.empty:
        return False
    if returns.shape[1] < 1:
        return False
    if len(returns) < max(min_history, returns.shape[1] + 1):
        return False
    if not np.isfinite(returns.to_numpy(dtype="float64")).any():
        return False
    return True


def _normalize(weights: pd.Series) -> pd.Series:
    w = pd.to_numeric(weights, errors="coerce").fillna(0.0).clip(lower=0.0)
    total = float(w.sum())
    if total <= 0 or not np.isfinite(total):
        return equal_weights(list(w.index))
    return w / total


def apply_sector_cap(
    weights: pd.Series,
    sectors: Mapping[str, str],
    sector_cap: float,
) -> pd.Series:
    """Scale a sector down when its weight exceeds ``sector_cap``. Residual stays cash."""
    w = _normalize(weights)
    cap = float(sector_cap or 0.0)
    if cap <= 0 or cap >= 1.0 or w.empty:
        return w
    sector_of = {str(k): str(sectors.get(k) or sectors.get(str(k)) or "Unknown") for k in w.index}
    for _ in range(8):
        totals: dict[str, float] = {}
        for name, wt in w.items():
            sec = sector_of.get(str(name), "Unknown")
            totals[sec] = totals.get(sec, 0.0) + float(wt)
        overflow = {sec: tot for sec, tot in totals.items() if tot > cap + 1e-12}
        if not overflow:
            break
        for name in list(w.index):
            sec = sector_of.get(str(name), "Unknown")
            if sec in overflow and totals[sec] > 0:
                w[name] = float(w[name]) * (cap / totals[sec])
    return w.clip(lower=0.0)


def inverse_vol_weights(returns: pd.DataFrame) -> pd.Series:
    vol = returns.std(ddof=1).replace(0.0, np.nan)
    inv = 1.0 / vol
    if inv.isna().all():
        return equal_weights(list(returns.columns))
    inv = inv.fillna(inv.median() if np.isfinite(inv.median()) else 1.0)
    return _normalize(inv)


def erc_weights(cov: pd.DataFrame, max_iter: int = 250, tol: float = 1e-8) -> pd.Series:
    """Long-only equal risk contribution via a multiplicative update."""
    names = list(cov.columns)
    n = len(names)
    if n == 0:
        return pd.Series(dtype="float64")
    if n == 1:
        return pd.Series({names[0]: 1.0})
    sigma = regularize_covariance(cov).to_numpy(dtype="float64")
    w = np.ones(n, dtype="float64") / n
    for _ in range(max_iter):
        mrc = sigma @ w
        rc = w * mrc
        target = float(np.mean(rc))
        if not np.isfinite(target) or target == 0:
            return inverse_vol_from_cov(cov)
        w = w * (target / np.maximum(rc, 1e-16))
        w = np.maximum(w, 0.0)
        total = float(w.sum())
        if total <= 0:
            return inverse_vol_from_cov(cov)
        w = w / total
        rc = w * (sigma @ w)
        share = rc / rc.sum() if rc.sum() else rc
        if float(np.max(np.abs(share - 1.0 / n))) < tol:
            break
    return pd.Series(w, index=names, dtype="float64")


def inverse_vol_from_cov(cov: pd.DataFrame) -> pd.Series:
    vol = np.sqrt(np.clip(np.diag(cov.to_numpy(dtype="float64")), 0.0, None))
    inv = np.where(vol > 0, 1.0 / vol, 0.0)
    if inv.sum() <= 0:
        return equal_weights(list(cov.columns))
    return pd.Series(inv / inv.sum(), index=cov.columns, dtype="float64")


def _hrp_quasi_diag(link: np.ndarray) -> list[int]:
    link = link.astype(int)
    sort_ix = pd.Series([link[-1, 0], link[-1, 1]])
    num_items = link[-1, 3]
    while sort_ix.max() >= num_items:
        sort_ix.index = range(0, sort_ix.shape[0] * 2, 2)
        clusters = sort_ix[sort_ix >= num_items]
        i = clusters.index
        j = clusters.values - num_items
        sort_ix[i] = link[j, 0]
        extra = pd.Series(link[j, 1], index=i + 1)
        sort_ix = pd.concat([sort_ix, extra])
        sort_ix = sort_ix.sort_index()
        sort_ix.index = range(sort_ix.shape[0])
    return [int(x) for x in sort_ix.tolist()]


def _cluster_var(cov: pd.DataFrame, items: Sequence[str]) -> float:
    sub = cov.loc[list(items), list(items)]
    diag = np.diag(sub.to_numpy(dtype="float64"))
    inv = np.where(diag > 0, 1.0 / diag, 0.0)
    if inv.sum() <= 0:
        w = np.ones(len(items)) / max(len(items), 1)
    else:
        w = inv / inv.sum()
    return float(w @ sub.to_numpy(dtype="float64") @ w)


def hrp_weights_numpy(returns: pd.DataFrame) -> pd.Series:
    """Lopez de Prado HRP using SciPy hierarchical clustering."""
    names = list(returns.columns)
    if len(names) == 1:
        return pd.Series({names[0]: 1.0})
    cov = regularize_covariance(_as_cov(returns))
    corr = returns.corr().fillna(0.0).clip(-1.0, 1.0)
    dist = np.sqrt(np.clip(0.5 * (1.0 - corr.to_numpy(dtype="float64")), 0.0, None))
    np.fill_diagonal(dist, 0.0)
    condensed = squareform(dist, checks=False)
    if not np.isfinite(condensed).all() or condensed.size == 0:
        return inverse_vol_weights(returns)
    link = linkage(condensed, method="single")
    order = _hrp_quasi_diag(link)
    sort_ix = [names[i] for i in order]
    weights = pd.Series(1.0, index=sort_ix, dtype="float64")
    clusters = [sort_ix]
    while clusters:
        clusters = [
            part
            for cluster in clusters
            for part in (cluster[: len(cluster) // 2], cluster[len(cluster) // 2 :])
            if len(cluster) > 1
        ]
        for i in range(0, len(clusters), 2):
            if i + 1 >= len(clusters):
                break
            left, right = clusters[i], clusters[i + 1]
            var_l = _cluster_var(cov, left)
            var_r = _cluster_var(cov, right)
            denom = var_l + var_r
            alpha = 0.5 if denom <= 0 else 1.0 - var_l / denom
            weights[left] *= alpha
            weights[right] *= 1.0 - alpha
    return _normalize(weights.reindex(names).fillna(0.0))


def min_vol_weights_numpy(returns: pd.DataFrame) -> pd.Series:
    """Long-only min-vol via SLSQP on a regularized covariance; IV fallback."""
    names = list(returns.columns)
    n = len(names)
    if n == 1:
        return pd.Series({names[0]: 1.0})
    cov = regularize_covariance(_as_cov(returns))
    sigma = cov.to_numpy(dtype="float64")

    def objective(w):
        return float(w @ sigma @ w)

    cons = {"type": "eq", "fun": lambda w: float(np.sum(w) - 1.0)}
    bounds = [(0.0, 1.0)] * n
    x0 = inverse_vol_from_cov(cov).to_numpy(dtype="float64")
    try:
        result = minimize(objective, x0, method="SLSQP", bounds=bounds, constraints=cons, tol=1e-12)
        if result.success and np.isfinite(result.x).all():
            return _normalize(pd.Series(result.x, index=names, dtype="float64"))
    except Exception as exc:  # noqa: BLE001
        log.warning("SLSQP min-vol failed: %s", exc)
    try:
        inv = np.linalg.pinv(sigma)
        ones = np.ones(n)
        raw = inv @ ones
        if np.isfinite(raw).all() and raw.sum() != 0:
            clipped = np.clip(raw, 0.0, None)
            if clipped.sum() > 0:
                return _normalize(pd.Series(clipped, index=names, dtype="float64"))
    except Exception as exc:  # noqa: BLE001
        log.warning("Inverse-variance min-vol failed: %s", exc)
    return inverse_vol_from_cov(cov)


def _pypfopt_hrp(returns: pd.DataFrame) -> Optional[pd.Series]:
    mods = pypfopt_modules()
    if not mods:
        return None
    try:
        hrp = mods["HRPOpt"](returns)
        hrp.optimize()
        cleaned = hrp.clean_weights()
        return _normalize(pd.Series(cleaned, dtype="float64"))
    except Exception as exc:  # noqa: BLE001
        log.warning("PyPortfolioOpt HRP failed, using NumPy fallback: %s", exc)
        return None


def _pypfopt_min_vol(returns: pd.DataFrame) -> Optional[pd.Series]:
    mods = pypfopt_modules()
    if not mods:
        return None
    try:
        cov = mods["risk_models"].sample_cov(returns, returns_data=True)
        ef = mods["EfficientFrontier"](None, cov, weight_bounds=(0.0, 1.0))
        ef.min_volatility()
        cleaned = ef.clean_weights()
        return _normalize(pd.Series(cleaned, dtype="float64"))
    except Exception as exc:  # noqa: BLE001
        log.warning("PyPortfolioOpt min-vol failed, using NumPy fallback: %s", exc)
        return None


def allocate(
    mode: str,
    returns: pd.DataFrame,
    *,
    names: Optional[Sequence[str]] = None,
    prefer_library: bool = True,
) -> tuple[pd.Series, dict]:
    """Return long-only weights and a small metadata dict (backend, fallback reason)."""
    mode = canonical_sizing(mode)
    cols = [str(c) for c in (names if names is not None else (returns.columns if returns is not None else []))]
    meta = {"mode": mode, "backend": "equal_weight", "fallback": None, "library": has_pypfopt()}
    if not cols:
        return pd.Series(dtype="float64"), meta
    if returns is None or returns.empty:
        meta["fallback"] = "empty_returns"
        return equal_weights(cols), meta
    usable = returns[[c for c in cols if c in returns.columns]].dropna(how="any")
    if not _history_ok(usable):
        meta["fallback"] = "short_history"
        return equal_weights(cols), meta
    cov = _as_cov(usable)
    try:
        eig = np.linalg.eigvalsh(regularize_covariance(cov).to_numpy(dtype="float64"))
        singular = (not np.isfinite(eig).all()) or float(np.min(eig)) <= 0
    except np.linalg.LinAlgError:
        singular = True
    if singular and mode == "min_vol":
        # still try regularized path; flag only if even ridge fails later
        meta["note"] = "regularized_covariance"

    weights: Optional[pd.Series] = None
    if mode == "hrp":
        if prefer_library:
            weights = _pypfopt_hrp(usable)
            if weights is not None:
                meta["backend"] = "pypfopt"
        if weights is None:
            weights = hrp_weights_numpy(usable)
            meta["backend"] = "numpy-hrp"
    elif mode == "risk_parity":
        weights = erc_weights(cov)
        meta["backend"] = "numpy-erc"
        if weights.isna().any() or float(weights.sum()) <= 0:
            weights = inverse_vol_weights(usable)
            meta["backend"] = "numpy-invvol"
    elif mode == "min_vol":
        if prefer_library:
            weights = _pypfopt_min_vol(usable)
            if weights is not None:
                meta["backend"] = "pypfopt"
        if weights is None:
            weights = min_vol_weights_numpy(usable)
            meta["backend"] = "numpy-minvol"
    else:
        weights = equal_weights(cols)
        meta["backend"] = "equal_weight"

    aligned = equal_weights(cols)
    for name in cols:
        if name in weights.index and np.isfinite(weights[name]):
            aligned[name] = float(weights[name])
        else:
            aligned[name] = 0.0
    if float(aligned.sum()) <= 0:
        meta["fallback"] = "invalid_weights"
        return equal_weights(cols), meta
    # names missing from usable history stay at 0 and the rest renormalize
    return _normalize(aligned), meta


def allocate_on_date(
    close: pd.DataFrame,
    as_of,
    names: Sequence[str],
    *,
    mode: str,
    lookback: int = 60,
    sectors: Optional[Mapping[str, str]] = None,
    sector_cap: float = 1.0,
    prefer_library: bool = True,
) -> tuple[pd.Series, dict]:
    """Weights for ``names`` on rebalance date ``as_of`` with zero lookahead."""
    names = [str(n) for n in names]
    rets = returns_strictly_before(close, as_of, lookback, names=names)
    weights, meta = allocate(mode, rets, names=names, prefer_library=prefer_library)
    if sectors:
        weights = apply_sector_cap(weights, sectors, sector_cap)
        meta["sector_cap"] = float(sector_cap)
    meta["as_of"] = str(pd.Timestamp(as_of).date())
    meta["lookback"] = int(lookback)
    meta["n_obs"] = int(len(rets))
    return weights, meta
