"""Cosine / Euclidean analog search against the persistent pattern store."""
from __future__ import annotations

from typing import Optional

import numpy as np
import pandas as pd

from quantdesk.research.features import FEATURE_NAMES, extract_latest_vector, vector_array
from quantdesk.research.pattern_store import PatternStore


def scan_analogs(
    query,
    store: PatternStore,
    *,
    metric: str = "cosine",
    k: int = 10,
    promoted_only: bool = False,
    event_type: Optional[str] = None,
) -> dict:
    """Return the closest stored pattern vectors and their empirical outcomes."""
    q = _as_vector(query)
    frame, matrix = store.feature_matrix(promoted_only=promoted_only)
    if frame.empty or matrix.size == 0:
        return {"analogs": pd.DataFrame(), "forecast": _empty_forecast(), "metric": metric}
    if event_type:
        mask = frame["event_type"].astype(str) == str(event_type)
        frame = frame.loc[mask].reset_index(drop=True)
        matrix = matrix[mask.to_numpy()]
        if frame.empty:
            return {"analogs": pd.DataFrame(), "forecast": _empty_forecast(), "metric": metric}
    scores = _similarity(q, matrix, metric=metric)
    order = np.argsort(-scores)[: max(int(k), 1)]
    analogs = frame.iloc[order].copy()
    analogs["similarity"] = scores[order]
    analogs["distance"] = _distance(q, matrix[order], metric=metric)
    return {
        "analogs": analogs.reset_index(drop=True),
        "forecast": outcome_distribution(analogs),
        "metric": metric,
        "query": {name: float(q[i]) for i, name in enumerate(FEATURE_NAMES)},
    }


def scan_universe_analogs(
    universe_bars: pd.DataFrame,
    store: PatternStore,
    *,
    metric: str = "cosine",
    k: int = 5,
    lookback: int = 20,
    promoted_only: bool = True,
) -> pd.DataFrame:
    """For each symbol's latest bars, find stored analogs and summarise the forecast."""
    if universe_bars is None or universe_bars.empty:
        return pd.DataFrame()
    key = "symbol" if "symbol" in universe_bars.columns else ("isin" if "isin" in universe_bars.columns else None)
    rows = []
    groups = universe_bars.groupby(key, sort=True) if key else [(None, universe_bars)]
    for name, grp in groups:
        try:
            feats = extract_latest_vector(grp, lookback=lookback)
        except ValueError:
            continue
        result = scan_analogs(
            feats, store, metric=metric, k=k, promoted_only=promoted_only
        )
        forecast = result["forecast"]
        rows.append({
            "symbol": str(name or ""),
            "n_analogs": int(forecast.get("n") or 0),
            "mean_fwd_ret_15": forecast.get("mean_fwd_ret_15"),
            "hit_rate": forecast.get("hit_rate"),
            "profit_factor": forecast.get("profit_factor"),
            "best_similarity": float(result["analogs"]["similarity"].iloc[0]) if not result["analogs"].empty else float("nan"),
        })
    return pd.DataFrame(rows)


def outcome_distribution(analogs: pd.DataFrame) -> dict:
    if analogs is None or analogs.empty:
        return _empty_forecast()
    fwd = pd.to_numeric(analogs.get("fwd_ret_15"), errors="coerce")
    wins = fwd[fwd > 0]
    losses = fwd[fwd < 0]
    if len(losses) and float(losses.sum()) < 0:
        pf = float(wins.sum() / -losses.sum()) if len(wins) else 0.0
    else:
        pf = float("inf") if len(wins) else 0.0
    out = {
        "n": int(len(analogs)),
        "hit_rate": float((fwd > 0).mean()) if len(fwd) else 0.0,
        "profit_factor": pf,
        "mean_mfe": float(pd.to_numeric(analogs.get("mfe"), errors="coerce").mean()),
        "mean_mae": float(pd.to_numeric(analogs.get("mae"), errors="coerce").mean()),
    }
    for horizon in (5, 15, 30, 60):
        col = f"fwd_ret_{horizon}"
        series = pd.to_numeric(analogs.get(col), errors="coerce")
        out[f"mean_{col}"] = float(series.mean()) if series.notna().any() else float("nan")
        out[f"median_{col}"] = float(series.median()) if series.notna().any() else float("nan")
    return out


def _as_vector(query) -> np.ndarray:
    if isinstance(query, dict):
        return vector_array(query)
    arr = np.asarray(query, dtype=float).reshape(-1)
    if arr.size != len(FEATURE_NAMES):
        raise ValueError(f"Query vector must have {len(FEATURE_NAMES)} features.")
    arr = np.where(np.isfinite(arr), arr, 0.0)
    return arr


def _similarity(query: np.ndarray, matrix: np.ndarray, *, metric: str) -> np.ndarray:
    metric = str(metric or "cosine").lower()
    mat = np.where(np.isfinite(matrix), matrix, 0.0)
    if metric == "euclidean":
        dist = np.linalg.norm(mat - query.reshape(1, -1), axis=1)
        return 1.0 / (1.0 + dist)
    qn = np.linalg.norm(query)
    mn = np.linalg.norm(mat, axis=1)
    denom = np.clip(qn * mn, 1e-12, None)
    return (mat @ query) / denom


def _distance(query: np.ndarray, matrix: np.ndarray, *, metric: str) -> np.ndarray:
    mat = np.where(np.isfinite(matrix), matrix, 0.0)
    if str(metric).lower() == "euclidean":
        return np.linalg.norm(mat - query.reshape(1, -1), axis=1)
    sim = _similarity(query, mat, metric="cosine")
    return 1.0 - sim


def _empty_forecast() -> dict:
    out = {"n": 0, "hit_rate": 0.0, "profit_factor": 0.0, "mean_mfe": float("nan"), "mean_mae": float("nan")}
    for horizon in (5, 15, 30, 60):
        out[f"mean_fwd_ret_{horizon}"] = float("nan")
        out[f"median_fwd_ret_{horizon}"] = float("nan")
    return out
