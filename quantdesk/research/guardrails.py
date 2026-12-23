"""Regime slicing, purged walk-forward, Deflated Sharpe and FDR promotion gates."""
from __future__ import annotations

from typing import Optional

import numpy as np
import pandas as pd

from quantdesk.backtest.metrics import deflated_sharpe_ratio, sharpe_moments
from quantdesk.backtest.wfo import window_bounds
from quantdesk.ml.patterns import benjamini_hochberg, binom_sf
from quantdesk.research.ohlcv import as_ohlcv, atr, log_returns

REGIMES = ("Bull-LowVol", "Bull-HighVol", "Bear/Crash", "Sideways-Chop")
SCENARIOS = ("base", "slippage_stress", "gap_stress")


def regime_label(df: pd.DataFrame, *, lookback: int = 20) -> pd.Series:
    """Tag each bar with Bull-LowVol, Bull-HighVol, Bear/Crash, or Sideways-Chop."""
    frame = as_ohlcv(df)
    rets = log_returns(frame["close"])
    trend = frame["close"].pct_change(lookback)
    vol = rets.rolling(lookback, min_periods=max(lookback // 2, 5)).std()
    vol_med = vol.rolling(max(lookback * 3, 30), min_periods=lookback).median()
    labels = []
    for i in range(len(frame)):
        t = trend.iloc[i]
        v = vol.iloc[i]
        med = vol_med.iloc[i]
        if not np.isfinite(t) or not np.isfinite(v):
            labels.append("Sideways-Chop")
            continue
        high_vol = bool(np.isfinite(med) and v > med)
        if t <= -0.04 or (t < 0 and high_vol and t <= -0.02):
            labels.append("Bear/Crash")
        elif t >= 0.02 and not high_vol:
            labels.append("Bull-LowVol")
        elif t >= 0.02 and high_vol:
            labels.append("Bull-HighVol")
        else:
            labels.append("Sideways-Chop")
    return pd.Series(labels, index=frame.index, name="regime")


def tag_events_with_regime(df: pd.DataFrame, events: pd.DataFrame) -> pd.DataFrame:
    if events is None or events.empty:
        return events
    labels = regime_label(df)
    out = events.copy()
    regimes = []
    for ts in pd.to_datetime(out["event_time"]):
        if ts in labels.index:
            regimes.append(str(labels.loc[ts]))
        else:
            loc = labels.index.get_indexer([ts], method="pad")[0]
            regimes.append(str(labels.iloc[loc]) if loc >= 0 else "Sideways-Chop")
    out["regime"] = regimes
    return out


def apply_scenario_stress(
    events: pd.DataFrame,
    *,
    scenario: str = "base",
    slippage_bps: float = 8.0,
    gap_atr_frac: float = 0.5,
    atr_pct: float = 0.01,
) -> pd.DataFrame:
    """Copy events and haircut forward returns under slippage or gap stress."""
    out = events.copy()
    out["scenario"] = scenario
    if scenario == "base" or out.empty:
        return out
    slip = float(slippage_bps) / 10_000.0
    gap = float(gap_atr_frac) * float(atr_pct)
    for col in ("fwd_ret_5", "fwd_ret_15", "fwd_ret_30", "fwd_ret_60", "mfe"):
        if col not in out.columns:
            continue
        series = pd.to_numeric(out[col], errors="coerce")
        if scenario == "slippage_stress":
            out[col] = series - slip
        elif scenario == "gap_stress":
            out[col] = series - gap
    if "mae" in out.columns:
        mae = pd.to_numeric(out["mae"], errors="coerce")
        haircut = slip if scenario == "slippage_stress" else gap
        out["mae"] = mae - haircut
    if "fwd_ret_15" in out.columns:
        out["hit"] = (pd.to_numeric(out["fwd_ret_15"], errors="coerce") > 0).astype(int)
    return out


def purged_walk_forward_scores(
    events: pd.DataFrame,
    *,
    n_windows: int = 3,
    oos_frac: float = 0.4,
    purge: int = 15,
    embargo: int = 5,
    horizon_col: str = "fwd_ret_15",
) -> dict:
    """Purged / embargoed walk-forward hit-rate of event forward returns."""
    if events is None or events.empty:
        return {"folds": [], "oos_hit_rate": float("nan"), "oos_mean": float("nan"), "n_oos": 0}
    ordered = events.sort_values("event_time").reset_index(drop=True)
    n = len(ordered)
    try:
        bounds = window_bounds(
            n, n_windows=n_windows, oos_frac=oos_frac, anchored=True,
            purge=max(int(purge), 0), min_is=max(8, n // 10), min_oos=max(4, n // 20),
        )
    except ValueError as exc:
        return {"folds": [], "oos_hit_rate": float("nan"), "oos_mean": float("nan"), "n_oos": 0, "reason": str(exc)}
    folds = []
    oos_vals = []
    embargo = max(int(embargo), 0)
    for fold, is_start, is_end, oos_start, oos_end in bounds:
        oos_from = min(n, oos_start + embargo)
        is_slice = ordered.iloc[is_start:is_end]
        oos_slice = ordered.iloc[oos_from:oos_end]
        is_ret = pd.to_numeric(is_slice[horizon_col], errors="coerce")
        oos_ret = pd.to_numeric(oos_slice[horizon_col], errors="coerce")
        folds.append({
            "fold": int(fold),
            "is_n": int(is_ret.notna().sum()),
            "oos_n": int(oos_ret.notna().sum()),
            "is_hit_rate": float((is_ret > 0).mean()) if is_ret.notna().any() else float("nan"),
            "oos_hit_rate": float((oos_ret > 0).mean()) if oos_ret.notna().any() else float("nan"),
            "oos_mean": float(oos_ret.mean()) if oos_ret.notna().any() else float("nan"),
        })
        oos_vals.extend(oos_ret.dropna().tolist())
    oos = pd.Series(oos_vals, dtype=float)
    return {
        "folds": folds,
        "oos_hit_rate": float((oos > 0).mean()) if len(oos) else float("nan"),
        "oos_mean": float(oos.mean()) if len(oos) else float("nan"),
        "n_oos": int(len(oos)),
        "purge": int(purge),
        "embargo": int(embargo),
    }


def validate_patterns(
    events: pd.DataFrame,
    *,
    group_cols: tuple[str, ...] = ("event_type", "direction", "regime"),
    fdr_alpha: float = 0.10,
    min_samples: int = 8,
    n_windows: int = 3,
    purge: int = 15,
    embargo: int = 5,
    dsr_min: float = 0.50,
) -> pd.DataFrame:
    """Score candidate patterns with purged WFO, BH-FDR, and Deflated Sharpe."""
    if events is None or events.empty:
        return pd.DataFrame()
    frame = events.copy()
    for col in group_cols:
        if col not in frame.columns:
            frame[col] = ""
    rows = []
    grouped = list(frame.groupby(list(group_cols), dropna=False))
    n_trials = max(len(grouped), 1)
    trial_sharpes = []
    interim = []
    for keys, grp in grouped:
        if not isinstance(keys, tuple):
            keys = (keys,)
        fwd = pd.to_numeric(grp["fwd_ret_15"], errors="coerce").dropna()
        n = int(len(fwd))
        wins = int((fwd > 0).sum())
        hit = float(wins / n) if n else 0.0
        pval = binom_sf(wins, n, 0.5) if n else 1.0
        moments = sharpe_moments(fwd) if n >= 2 else {"sr": 0.0, "n": n, "skew": 0.0, "kurtosis": 3.0}
        trial_sharpes.append(float(moments["sr"]))
        wfo = purged_walk_forward_scores(grp, n_windows=n_windows, purge=purge, embargo=embargo)
        pf = _profit_factor(fwd)
        rec = {col: keys[i] for i, col in enumerate(group_cols)}
        rec.update({
            "n": n,
            "hit_rate": hit,
            "mean_fwd_ret_15": float(fwd.mean()) if n else float("nan"),
            "profit_factor": pf,
            "pvalue": pval,
            "sharpe": float(moments["sr"]),
            "wfo_oos_hit_rate": wfo.get("oos_hit_rate"),
            "wfo_oos_mean": wfo.get("oos_mean"),
            "wfo_n_oos": wfo.get("n_oos"),
        })
        interim.append((rec, moments, fwd))
    sr_std = float(np.std(trial_sharpes, ddof=1)) if len(trial_sharpes) > 1 else 0.0
    pvals = [item[0]["pvalue"] for item in interim]
    reject, qvals = benjamini_hochberg(pvals, fdr_alpha)
    for i, (rec, moments, fwd) in enumerate(interim):
        dsr = deflated_sharpe_ratio(
            moments["sr"], max(int(moments["n"]), 2), n_trials, sr_std,
            moments.get("skew", 0.0), moments.get("kurtosis", 3.0),
        ) if moments["n"] >= 2 else float("nan")
        rec["fdr_q"] = float(qvals[i]) if len(qvals) else 1.0
        rec["fdr_reject_null"] = bool(reject[i]) if len(reject) else False
        rec["dsr"] = float(dsr) if np.isfinite(dsr) else float("nan")
        rec["n_trials"] = n_trials
        oos_hit = rec.get("wfo_oos_hit_rate")
        rec["promoted"] = bool(
            rec["n"] >= min_samples
            and rec["fdr_reject_null"]
            and np.isfinite(dsr) and dsr >= dsr_min
            and (not np.isfinite(oos_hit) or oos_hit >= 0.5)
        )
        rows.append(rec)
    return pd.DataFrame(rows)


def promote_patterns(events: pd.DataFrame, scores: pd.DataFrame) -> pd.DataFrame:
    """Mark event rows whose pattern group survived the guardrails."""
    if events is None or events.empty:
        return events
    out = events.copy()
    out["promoted"] = False
    out["dsr"] = np.nan
    out["fdr_q"] = np.nan
    if scores is None or scores.empty:
        return out
    keys = [c for c in ("event_type", "direction", "regime") if c in scores.columns and c in out.columns]
    if not keys:
        return out
    lookup = {
        tuple(row[k] for k in keys): row
        for row in scores.to_dict("records")
    }
    flags = []
    dsrs = []
    qs = []
    for rec in out.to_dict("records"):
        key = tuple(rec.get(k) for k in keys)
        info = lookup.get(key, {})
        flags.append(bool(info.get("promoted", False)))
        dsrs.append(info.get("dsr", np.nan))
        qs.append(info.get("fdr_q", np.nan))
    out["promoted"] = flags
    out["dsr"] = dsrs
    out["fdr_q"] = qs
    return out


def scenario_slice(events: pd.DataFrame, df: Optional[pd.DataFrame] = None) -> pd.DataFrame:
    """Evaluate base, slippage-stress and gap-stress copies of the event set."""
    atr_pct = 0.01
    if df is not None and not df.empty:
        frame = as_ohlcv(df)
        last_atr = atr(frame).dropna()
        last_close = frame["close"].iloc[-1]
        if len(last_atr) and last_close:
            atr_pct = float(last_atr.iloc[-1] / last_close)
    frames = []
    for scenario in SCENARIOS:
        frames.append(apply_scenario_stress(events, scenario=scenario, atr_pct=atr_pct))
    return pd.concat(frames, ignore_index=True) if frames else events


def _profit_factor(fwd: pd.Series) -> float:
    wins = fwd[fwd > 0]
    losses = fwd[fwd < 0]
    if len(losses) and float(losses.sum()) < 0:
        return float(wins.sum() / -losses.sum()) if len(wins) else 0.0
    return float("inf") if len(wins) else 0.0
