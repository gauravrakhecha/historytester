"""Robustness metrics for one optimiser run (grid or Optuna).

The existing optimiser calls :func:`assess` after it has chosen a configuration.
Nothing here selects parameters or changes the search.

Probability of backtest overfitting
    Combinatorially symmetric cross-validation (CSCV) from Bailey, Borwein,
    López de Prado and Zhu, "The Probability of Backtest Overfitting" (Journal
    of Computational Finance, 2017). The input is the matrix of per-period
    returns of every evaluated configuration. The sample is split into ``S``
    equal blocks (``S`` even). For every combination of ``S/2`` blocks the
    complement is the out-of-sample half. The configuration with the best
    in-sample Sharpe is ranked on the complementary half (1 = worst). Its
    relative rank is ``ω = rank / (N + 1)`` and ``λ = ln(ω / (1 − ω))``.
    PBO is the fraction of combinations with ``λ < 0`` (the in-sample winner
    landed strictly below the out-of-sample median).

Deflated Sharpe
    Bailey and López de Prado (2014), via
    :func:`quantdesk.backtest.metrics.deflated_sharpe_ratio`. For a grid run
    the trial count is the number of configurations evaluated, and the trial
    Sharpe variance is the spread of those configurations' own per-period
    Sharpes. The benchmark is the expected maximum of that many Sharpes
    (sample mean plus the usual extreme-value factor).

Ex-top trades
    Net profit is the sum of trade PnL. Profit factor is gross profit divided
    by gross loss. "Ex top N" drops the N trades with the largest PnL and
    recomputes both. N is 1, 3 and 5.

Slippage stress
    The chosen configuration is re-run at 0, 1 and 2 price points per side.
    QuantDesk already passes slippage through as backtesting.py's ``spread``,
    a fraction of price applied on the entry fill
    (``price * (1 + spread)``; see ``make_backtest``). ``k`` points per side
    uses that same argument, sized so the entry moves by ``k`` price units::

        spread(k) = k / median(Close)

    on the sample being re-run. No second cost model is introduced. The
    library applies this spread on the entry fill and leaves the recorded
    exit at the raw price, so one point is one price unit of adverse entry.

Parameter-plateau score
    On the Cartesian parameter grid ``G``, let ``m(x)`` be the in-sample
    objective at point ``x`` and let ``x*`` be the chosen point (the grid
    maximum; non-finite objectives are ignored).

    A point ``y`` in ``G`` is an adjacent neighbour of ``x*`` when ``y`` and
    ``x*`` differ in exactly one parameter and that parameter's value is the
    immediately previous or next value on that axis (orthogonal adjacency;
    diagonal neighbours are not included).

    With relative tolerance ``τ = 0.10`` and floor ``ε = 1e-9``, neighbour
    ``y`` is close when ``m(y)`` is finite and::

        |m(y) − m(x*)| ≤ τ · max(|m(x*)|, ε)

    The plateau score is::

        (number of close adjacent neighbours) / (number of adjacent neighbours)

    It lies in ``[0, 1]``. A score of 1 means every adjacent neighbour stays
    within 10% of the chosen objective (a plateau). A score of 0 means every
    neighbour falls outside that band (a spike). The score is withheld when
    fewer than two parameter axes vary, or when ``x*`` has no adjacent
    neighbour. The panel then states that reason instead of a number.

In-sample vs out-of-sample
    Every grid point is scored on the out-of-sample frame the backtest engine
    already held out (the trailing ``oos_fraction``, default 30%). The
    optimiser does not cut the series itself. Optuna has no grid, so the
    panel says so instead of inventing per-trial pairs.
"""
from __future__ import annotations

import json
import math
from itertools import combinations
from typing import Callable, Optional

import numpy as np
import pandas as pd

from quantdesk.backtest import metrics

# Relative band for "the neighbour's objective stays close to the chosen point".
PLATEAU_TOLERANCE = 0.10
PLATEAU_EPSILON = 1e-9

PLATEAU_FORMULA = (
    "plateau_score = (adjacent grid neighbours whose objective stays close to "
    "the chosen point) / (adjacent grid neighbours). A neighbour differs in "
    "exactly one parameter, by one grid step (orthogonal, not diagonal). "
    "Close means |m(y) - m(x*)| <= 0.10 * max(|m(x*)|, 1e-9). "
    "The score is in [0, 1] and is withheld when fewer than two axes vary."
)

SLIPPAGE_POINTS = (0, 1, 2)
EX_TOP_NS = (1, 3, 5)


def per_period_sharpe(stats) -> tuple[float, pd.Series]:
    """Daily per-period Sharpe and the returns behind it.

    Sharpe is NaN when fewer than two return periods exist, so a short sample
    is not recorded as a zero Sharpe.
    """
    try:
        rets = metrics.equity_returns(stats, resample_daily=True)
        mo = metrics.sharpe_moments(rets)
    except Exception:
        return float("nan"), pd.Series(dtype="float64")
    if mo["n"] < 2 or not math.isfinite(mo["sr"]):
        return float("nan"), rets
    return float(mo["sr"]), rets


def _finite(value) -> Optional[float]:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v):
        return None
    return v


def _jsonable(value):
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating,)):
        v = float(value)
        return int(v) if v.is_integer() else v
    if isinstance(value, (np.bool_,)):
        return bool(value)
    return value


def _sharpe_row(block: np.ndarray) -> np.ndarray:
    """Per-column Sharpe of a ``(t, N)`` block. Zero-variance columns stay ranked."""
    mu = block.mean(axis=0)
    sd = block.std(axis=0, ddof=1)
    out = np.empty(block.shape[1], dtype="float64")
    for i in range(block.shape[1]):
        if not math.isfinite(sd[i]) or sd[i] <= 0:
            if not math.isfinite(mu[i]) or abs(mu[i]) < 1e-15:
                out[i] = 0.0
            else:
                # Strictly better or worse than any finite Sharpe, so argmax still works.
                out[i] = math.copysign(1e6, mu[i])
        else:
            out[i] = mu[i] / sd[i]
    return out


def _average_rank_worst1(values: np.ndarray) -> np.ndarray:
    """Average ranks, 1 = worst, N = best. Ties share the average rank."""
    n = len(values)
    order = np.argsort(values, kind="mergesort")
    ranks = np.empty(n, dtype="float64")
    sorted_vals = values[order]
    i = 0
    while i < n:
        j = i
        while j + 1 < n and sorted_vals[j + 1] == sorted_vals[i]:
            j += 1
        avg = (i + j) / 2.0 + 1.0
        ranks[order[i:j + 1]] = avg
        i = j + 1
    return ranks


def _even_splits(n_obs: int, requested: Optional[int] = None) -> Optional[int]:
    """Largest even block count in 2..16 whose blocks still have two observations."""
    if requested is not None:
        s = int(requested)
        if s >= 2 and s % 2 == 0 and n_obs // s >= 2:
            return s
        return None
    for s in (16, 14, 12, 10, 8, 6, 4, 2):
        if n_obs // s >= 2:
            return s
    return None


def probability_of_backtest_overfitting(
    returns,
    n_splits: Optional[int] = None,
) -> dict:
    """CSCV probability of backtest overfitting for a ``(T, N)`` return matrix.

    ``returns`` is a NumPy array or a DataFrame whose columns are configurations
    and whose rows are aligned per-period returns. The value is in ``[0, 1]``.
    A high value means the in-sample winner usually fails out of sample.
    """
    frame = pd.DataFrame(returns, dtype="float64")
    frame = frame.replace([np.inf, -np.inf], np.nan).dropna(axis=1, how="all")
    if frame.shape[1] < 2:
        n = int(frame.shape[1])
        return {
            "value": None,
            "n_configurations": n,
            "n_splits": None,
            "n_combinations": 0,
            "reason": (
                "Probability of backtest overfitting needs at least two configurations "
                f"with returns. This run has {n}."
            ),
        }
    matrix = frame.to_numpy(dtype="float64")
    # A row that is missing for every configuration cannot be a period.
    matrix = matrix[~np.isnan(matrix).all(axis=1)]
    if matrix.size:
        # Residual gaps (one configuration missing a day) stay flat that period.
        matrix = np.where(np.isnan(matrix), 0.0, matrix)
    t_obs, n_cfg = matrix.shape
    splits = _even_splits(t_obs, n_splits)
    if splits is None:
        return {
            "value": None,
            "n_configurations": int(n_cfg),
            "n_splits": None,
            "n_combinations": 0,
            "reason": (
                "Probability of backtest overfitting needs enough return periods to "
                "split into even blocks of at least two observations each. "
                f"This run has {t_obs} aligned periods."
            ),
        }
    usable = (t_obs // splits) * splits
    block = usable // splits
    blocks = matrix[:usable].reshape(splits, block, n_cfg)
    logits = []
    for comb in combinations(range(splits), splits // 2):
        chosen = set(comb)
        is_idx = list(comb)
        oos_idx = [i for i in range(splits) if i not in chosen]
        is_perf = _sharpe_row(np.concatenate([blocks[i] for i in is_idx], axis=0))
        oos_perf = _sharpe_row(np.concatenate([blocks[i] for i in oos_idx], axis=0))
        winner = int(np.argmax(is_perf))
        rank = float(_average_rank_worst1(oos_perf)[winner])
        omega = rank / (n_cfg + 1.0)
        # omega is in (0, 1) because rank is in [1, N].
        logits.append(math.log(omega / (1.0 - omega)))
    lam = np.asarray(logits, dtype="float64")
    pbo = float(np.mean(lam < 0.0))
    return {
        "value": pbo,
        "n_configurations": int(n_cfg),
        "n_splits": int(splits),
        "n_combinations": int(len(lam)),
        "reason": None,
    }


def deflated_sharpe_report(
    *,
    stats=None,
    sr: Optional[float] = None,
    n: Optional[int] = None,
    skew: float = 0.0,
    kurtosis: float = 3.0,
    trial_sharpes=None,
    n_configurations: int = 0,
) -> dict:
    """Deflated Sharpe of the selected configuration.

    ``n_configurations`` is the trial count (for a grid, every configuration
    that was evaluated). ``trial_sharpes`` are those configurations' per-period
    Sharpes and supply the variance of the trial Sharpe.
    """
    n_configurations = int(n_configurations or 0)
    base = {"value": None, "n_trials": n_configurations, "sr": None}
    if n_configurations < 2:
        base["reason"] = (
            "Deflated Sharpe needs at least two evaluated configurations. "
            f"This run has {n_configurations}."
        )
        return base
    ts = pd.to_numeric(pd.Series(list(trial_sharpes or [])), errors="coerce")
    ts = ts.replace([np.inf, -np.inf], np.nan).dropna()
    if len(ts) < 2:
        base["reason"] = (
            "Deflated Sharpe needs a per-period Sharpe for at least two configurations. "
            f"This run has {len(ts)}."
        )
        return base
    std = float(ts.std(ddof=1))
    if not math.isfinite(std) or std <= 0:
        base["reason"] = (
            "Deflated Sharpe needs differing Sharpes across configurations. "
            "Every configuration had the same Sharpe."
        )
        return base
    if stats is not None and sr is None:
        try:
            rets = metrics.equity_returns(stats, resample_daily=True)
            moments = metrics.sharpe_moments(rets)
        except Exception as exc:
            base["reason"] = f"Deflated Sharpe could not read the selected equity curve ({exc})."
            return base
        sr = moments["sr"]
        n = moments["n"]
        skew = moments["skew"]
        kurtosis = moments["kurtosis"]
    sr_f = _finite(sr)
    if sr_f is None or n is None or int(n) < 2:
        base["reason"] = (
            "Deflated Sharpe needs at least two return periods on the selected configuration."
        )
        return base
    value = metrics.deflated_sharpe_ratio(
        sr_f,
        int(n),
        n_trials=n_configurations,
        trials_sr_std=std,
        skew=float(skew) if skew is not None else 0.0,
        kurtosis=float(kurtosis) if kurtosis is not None else 3.0,
        trials_sr_mean=float(ts.mean()),
    )
    value_f = _finite(value)
    if value_f is None:
        base["reason"] = (
            "Deflated Sharpe is undefined for this sample "
            "(the Sharpe variance term was not positive)."
        )
        return base
    return {
        "value": value_f,
        "n_trials": n_configurations,
        "sr": sr_f,
        "reason": None,
        "detail": (
            f"Selected per-period Sharpe versus the expected maximum of "
            f"{n_configurations} evaluated configurations."
        ),
    }


def _profit_factor(pnl: pd.Series) -> tuple[Optional[float], Optional[str]]:
    wins = float(pnl[pnl > 0].sum())
    losses = float((-pnl[pnl < 0]).sum())
    if losses > 0:
        return wins / losses, None
    if wins > 0:
        return None, "Profit factor is undefined: no losing trades remain."
    return None, "Profit factor is undefined: the remaining trades have no profit and no loss."


def exclude_top_trades(pnl, ns=EX_TOP_NS) -> dict:
    """Net profit and profit factor after dropping the largest-PnL trades.

    ``ns`` defaults to the top 1, 3 and 5 trades. A drop that would leave no
    trade is reported as a reason; the missing figure is not filled with zero.
    """
    series = pd.to_numeric(pd.Series(pnl), errors="coerce").dropna()
    if len(series) == 0:
        return {
            "baseline_net": None,
            "baseline_profit_factor": None,
            "num_trades": 0,
            "by_n": {},
            "reason": (
                "Net profit excluding the top trades needs at least one closed trade. "
                "This run has none."
            ),
        }
    by_n = {}
    for n in ns:
        n = int(n)
        if len(series) <= n:
            by_n[str(n)] = {
                "net_profit": None,
                "profit_factor": None,
                "reason": (
                    f"Need more than {n} closed trades to exclude the top {n} by PnL. "
                    f"This run has {len(series)}."
                ),
            }
            continue
        kept = series.drop(index=series.nlargest(n).index)
        net = float(kept.sum())
        pf, pf_reason = _profit_factor(kept)
        by_n[str(n)] = {
            "net_profit": net,
            "profit_factor": pf,
            "trades_kept": int(len(kept)),
            "reason": pf_reason,
        }
    base_pf, base_pf_reason = _profit_factor(series)
    return {
        "baseline_net": float(series.sum()),
        "baseline_profit_factor": base_pf,
        "baseline_profit_factor_reason": base_pf_reason,
        "num_trades": int(len(series)),
        "by_n": by_n,
        "reason": None,
    }


def _pnl_series(stats) -> pd.Series:
    try:
        trades = stats["_trades"]
    except Exception:
        return pd.Series(dtype="float64")
    if trades is None or getattr(trades, "empty", True) or "PnL" not in trades.columns:
        return pd.Series(dtype="float64")
    return pd.to_numeric(trades["PnL"], errors="coerce").dropna()


def points_to_spread(points: float, reference_price: float) -> float:
    """Convert price points per side into backtesting.py's fractional ``spread``.

    ``spread(k) = k / reference_price`` moves the entry fill by ``k`` price
    units, which is the slippage argument :func:`quantdesk.backtest.engine.make_backtest`
    already forwards.
    """
    price = float(reference_price)
    if not math.isfinite(price) or price <= 0:
        raise ValueError("reference price must be a positive finite number")
    return float(points) / price


def slippage_stress(
    run_at_spread: Optional[Callable[[float], object]],
    reference_price: Optional[float],
    points=SLIPPAGE_POINTS,
) -> dict:
    """Re-run the chosen configuration at 0, 1 and 2 points per side.

    Each row uses ``spread = points / median Close``. A failed re-run keeps a
    reason and does not invent a profit.
    """
    price = _finite(reference_price)
    if price is None or price <= 0:
        return {
            "reference_price": None,
            "rows": [],
            "reason": (
                "Slippage stress needs a positive price to convert points into "
                "the backtester's fractional spread."
            ),
        }
    if run_at_spread is None:
        return {
            "reference_price": price,
            "rows": [],
            "reason": "Slippage stress needs the selected configuration so it can be re-run.",
        }
    rows = []
    for k in points:
        spread = points_to_spread(k, price)
        try:
            stats = run_at_spread(spread)
            pnl = _pnl_series(stats)
            if len(pnl) == 0:
                net, pf, pf_reason = 0.0, None, "Profit factor is undefined: this re-run has no closed trades."
                n_trades = 0
            else:
                net = float(pnl.sum())
                pf, pf_reason = _profit_factor(pnl)
                n_trades = int(len(pnl))
            rows.append({
                "points_per_side": int(k) if float(k).is_integer() else float(k),
                "spread": spread,
                "net_profit": net,
                "profit_factor": pf,
                "return_pct": _finite(stats.get("Return [%]")) if hasattr(stats, "get") else None,
                "num_trades": n_trades,
                "reason": pf_reason,
            })
        except Exception as exc:
            rows.append({
                "points_per_side": int(k) if float(k).is_integer() else float(k),
                "spread": spread,
                "net_profit": None,
                "profit_factor": None,
                "return_pct": None,
                "num_trades": None,
                "reason": f"Re-run at {k:g} point(s) per side failed: {exc}",
            })
    return {
        "reference_price": price,
        "rows": rows,
        "reason": None,
        "unit": "spread = points / median Close, the fractional spread the backtester already applies",
    }


def _grid_axes(heatmap: pd.Series) -> tuple[list[str], list[list]]:
    if isinstance(heatmap.index, pd.MultiIndex):
        names = [n if n is not None else f"param_{i}" for i, n in enumerate(heatmap.index.names)]
        axes = [list(heatmap.index.get_level_values(i)) for i in range(heatmap.index.nlevels)]
    else:
        names = [heatmap.index.name or "param"]
        axes = [list(heatmap.index)]
    norm_axes = []
    for axis in axes:
        vals = [_jsonable(v) for v in axis]
        try:
            ordered = sorted(set(vals), key=lambda z: float(z))
        except (TypeError, ValueError):
            ordered = []
            for v in vals:
                if v not in ordered:
                    ordered.append(v)
        norm_axes.append(ordered)
    return names, norm_axes


def _heatmap_lookup(heatmap: pd.Series, names: list[str]) -> dict[tuple, float]:
    lookup: dict[tuple, float] = {}
    if isinstance(heatmap.index, pd.MultiIndex):
        iterator = heatmap.items()
        for idx, val in iterator:
            lookup[tuple(_jsonable(v) for v in idx)] = val
    else:
        for idx, val in heatmap.items():
            lookup[(_jsonable(idx),)] = val
    return lookup


def plateau_score(
    heatmap: Optional[pd.Series],
    best_params: Optional[dict] = None,
    tolerance: float = PLATEAU_TOLERANCE,
) -> dict:
    """Fraction of orthogonal grid neighbours that stay close to the chosen point.

    See the module docstring for the formula. One varying axis (or a grid with
    no neighbour of the chosen point) returns a reason and ``value=None``.
    """
    out = {"value": None, "formula": PLATEAU_FORMULA, "tolerance": float(tolerance)}
    if heatmap is None or len(getattr(heatmap, "index", [])) == 0:
        out["reason"] = "Plateau score needs a parameter grid. This run has none."
        return out
    names, axes = _grid_axes(heatmap)
    varying = sum(1 for axis in axes if len(axis) >= 2)
    if varying < 2:
        out["reason"] = (
            "Plateau score needs adjacent neighbours on at least two varying parameter axes. "
            f"This grid has {varying} varying axis."
            if varying == 1
            else
            "Plateau score needs adjacent neighbours on at least two varying parameter axes. "
            f"This grid has {varying} varying axes."
        )
        return out
    lookup = _heatmap_lookup(heatmap, names)
    finite = {k: _finite(v) for k, v in lookup.items()}
    finite = {k: v for k, v in finite.items() if v is not None}
    if not finite:
        out["reason"] = (
            "Plateau score needs a finite objective at the chosen grid point. "
            "Every grid point was undefined."
        )
        return out
    if best_params:
        try:
            chosen = tuple(_jsonable(best_params[name]) for name in names)
        except KeyError:
            chosen = max(finite, key=finite.get)
    else:
        chosen = max(finite, key=finite.get)
    m_star = finite.get(chosen)
    if m_star is None:
        out["reason"] = (
            "Plateau score needs a finite objective at the chosen grid point. "
            "The chosen point's objective was undefined."
        )
        return out
    adjacent = []
    for i, axis in enumerate(axes):
        if chosen[i] not in axis or len(axis) < 2:
            continue
        pos = axis.index(chosen[i])
        for nb_pos in (pos - 1, pos + 1):
            if 0 <= nb_pos < len(axis):
                nb = list(chosen)
                nb[i] = axis[nb_pos]
                adjacent.append(tuple(nb))
    if not adjacent:
        out["reason"] = "Plateau score needs at least one adjacent grid neighbour. The chosen point has none."
        return out
    band = float(tolerance) * max(abs(m_star), PLATEAU_EPSILON)
    close = 0
    for nb in adjacent:
        m_nb = _finite(lookup.get(nb))
        if m_nb is not None and abs(m_nb - m_star) <= band + 1e-12:
            close += 1
    out.update({
        "value": close / len(adjacent),
        "close_neighbours": int(close),
        "adjacent_neighbours": int(len(adjacent)),
        "chosen": {name: chosen[i] for i, name in enumerate(names)},
        "chosen_objective": m_star,
        "reason": None,
    })
    return out


def package_is_oos(rows, metric: Optional[str], reason: Optional[str] = None) -> dict:
    """Per-grid-point in-sample and out-of-sample objective.

    Missing results stay ``None`` with a reason. They are not replaced with zero.
    """
    if reason:
        return {"metric": metric, "rows": [], "reason": reason}
    if not rows:
        return {
            "metric": metric,
            "rows": [],
            "reason": "No grid points were evaluated, so there is no in-sample versus out-of-sample result.",
        }
    clean = []
    for row in rows:
        params = {str(k): _jsonable(v) for k, v in dict(row.get("params") or {}).items()}
        clean.append({
            "params": params,
            "in_sample": _finite(row.get("in_sample")),
            "out_of_sample": _finite(row.get("out_of_sample")),
            "reason": row.get("reason"),
        })
    return {"metric": metric, "rows": clean, "reason": None}


def _returns_frame(returns_by_config: Optional[dict]) -> Optional[pd.DataFrame]:
    if not returns_by_config:
        return None
    cols = []
    for name, series in returns_by_config.items():
        if series is None:
            continue
        s = pd.to_numeric(pd.Series(series), errors="coerce").dropna()
        if s.empty:
            continue
        s.name = str(name)
        cols.append(s)
    if not cols:
        return None
    return pd.concat(cols, axis=1, join="inner")


def assess(
    *,
    stats,
    engine: str,
    n_configurations: int,
    trial_sharpes=None,
    returns_by_config: Optional[dict] = None,
    heatmap: Optional[pd.Series] = None,
    best_params: Optional[dict] = None,
    run_at_spread: Optional[Callable[[float], object]] = None,
    reference_price: Optional[float] = None,
    is_oos_rows=None,
    is_oos_metric: Optional[str] = None,
    is_oos_reason: Optional[str] = None,
) -> dict:
    """Bundle every robustness metric for the configuration the optimiser chose.

    Each metric is independent: one failure becomes a reason on that metric and
    does not blank the others or substitute a number.
    """
    report: dict = {"engine": engine}

    try:
        frame = _returns_frame(returns_by_config)
        if frame is None:
            report["pbo"] = {
                "value": None,
                "reason": (
                    "Probability of backtest overfitting needs per-period returns "
                    "for the evaluated configurations. None were recorded."
                ),
            }
        else:
            report["pbo"] = probability_of_backtest_overfitting(frame)
    except Exception as exc:
        report["pbo"] = {"value": None, "reason": f"Probability of backtest overfitting failed: {exc}"}

    try:
        report["deflated_sharpe"] = deflated_sharpe_report(
            stats=stats,
            trial_sharpes=trial_sharpes,
            n_configurations=n_configurations,
        )
    except Exception as exc:
        report["deflated_sharpe"] = {
            "value": None,
            "n_trials": int(n_configurations or 0),
            "reason": f"Deflated Sharpe failed: {exc}",
        }

    try:
        report["ex_top_trades"] = exclude_top_trades(_pnl_series(stats))
    except Exception as exc:
        report["ex_top_trades"] = {
            "reason": f"Ex-top-trades failed: {exc}",
            "by_n": {},
        }

    try:
        report["slippage_stress"] = slippage_stress(run_at_spread, reference_price)
    except Exception as exc:
        report["slippage_stress"] = {
            "rows": [],
            "reason": f"Slippage stress failed: {exc}",
        }

    try:
        if engine != "grid":
            report["is_oos"] = package_is_oos(
                None,
                is_oos_metric,
                is_oos_reason or (
                    "In-sample versus out-of-sample for every grid point is computed on a "
                    "parameter grid, using the backtester's existing split. This run used "
                    f"{engine}, which does not evaluate a grid."
                ),
            )
        else:
            report["is_oos"] = package_is_oos(is_oos_rows, is_oos_metric, is_oos_reason)
    except Exception as exc:
        report["is_oos"] = {"metric": is_oos_metric, "rows": [], "reason": f"In-sample versus out-of-sample failed: {exc}"}

    try:
        if engine != "grid":
            report["plateau"] = {
                "value": None,
                "formula": PLATEAU_FORMULA,
                "reason": (
                    "Plateau score uses adjacent neighbours on a parameter grid. "
                    f"This run used {engine}, which does not evaluate a grid."
                ),
            }
        else:
            report["plateau"] = plateau_score(heatmap, best_params)
    except Exception as exc:
        report["plateau"] = {
            "value": None,
            "formula": PLATEAU_FORMULA,
            "reason": f"Plateau score failed: {exc}",
        }
    try:
        report["gates"] = judge(report, stats)
    except Exception as exc:  # noqa: BLE001 — a threshold lookup must not blank the panel
        report["gates"] = {"checks": [], "reason": f"Robustness thresholds failed: {exc}"}
    return report


def _stats_get(stats, key):
    if stats is None:
        return None
    try:
        return stats.get(key)
    except Exception:  # noqa: BLE001
        return None


def _oos_retention(report) -> tuple[Optional[float], Optional[str]]:
    """Out-of-sample ÷ in-sample on the point with the highest in-sample value."""
    iso = (report or {}).get("is_oos") or {}
    rows = []
    for row in iso.get("rows") or []:
        is_v = _finite(row.get("in_sample"))
        oos_v = _finite(row.get("out_of_sample"))
        if is_v is None or oos_v is None:
            continue
        rows.append((is_v, oos_v))
    if not rows:
        return None, iso.get("reason") or "In-sample versus out-of-sample rows are not on this run."
    is_v, oos_v = max(rows, key=lambda pair: pair[0])
    if is_v <= 0:
        return None, "OOS retention needs a positive in-sample value on the chosen point."
    return oos_v / is_v, None


def judge(report, stats=None, thresholds=None) -> dict:
    """Compare a robustness report with Settings thresholds.

    ``thresholds`` defaults to
    :func:`quantdesk.costs.trading_rules.robustness_thresholds`. A missing
    metric is ``passed: None`` with a reason. It is not counted as a failure
    and it is not replaced with a stand-in number.
    """
    if thresholds is None:
        try:
            from quantdesk.costs.trading_rules import robustness_thresholds
            thresholds = robustness_thresholds()
        except Exception:  # noqa: BLE001
            thresholds = {
                "min_oos_retention": 0.5,
                "max_drawdown_pct": 25.0,
                "min_trades": 30,
                "min_sharpe": 0.5,
                "plateau_score": 0.6,
            }
    checks = []

    retention, retention_reason = _oos_retention(report or {})
    limit = float(thresholds["min_oos_retention"])
    checks.append({
        "name": "min_oos_retention",
        "threshold": limit,
        "actual": retention,
        "passed": None if retention is None else retention >= limit,
        "reason": retention_reason,
    })

    drawdown = _finite(_stats_get(stats, "Max. Drawdown [%]"))
    limit = float(thresholds["max_drawdown_pct"])
    if drawdown is None:
        checks.append({
            "name": "max_drawdown_pct",
            "threshold": limit,
            "actual": None,
            "passed": None,
            "reason": "Max drawdown is not on this run.",
        })
    else:
        magnitude = abs(drawdown)
        checks.append({
            "name": "max_drawdown_pct",
            "threshold": limit,
            "actual": magnitude,
            "passed": magnitude <= limit,
            "reason": None,
        })

    trades = _finite(_stats_get(stats, "# Trades"))
    if trades is None:
        trades = _finite(((report or {}).get("ex_top_trades") or {}).get("num_trades"))
    limit = int(thresholds["min_trades"])
    if trades is None:
        checks.append({
            "name": "min_trades",
            "threshold": limit,
            "actual": None,
            "passed": None,
            "reason": "Trade count is not on this run.",
        })
    else:
        checks.append({
            "name": "min_trades",
            "threshold": limit,
            "actual": trades,
            "passed": trades >= limit,
            "reason": None,
        })

    sharpe = _finite(_stats_get(stats, "Sharpe Ratio"))
    if sharpe is None:
        sharpe = _finite(((report or {}).get("deflated_sharpe") or {}).get("sr"))
    limit = float(thresholds["min_sharpe"])
    if sharpe is None:
        checks.append({
            "name": "min_sharpe",
            "threshold": limit,
            "actual": None,
            "passed": None,
            "reason": "Sharpe ratio is not on this run.",
        })
    else:
        checks.append({
            "name": "min_sharpe",
            "threshold": limit,
            "actual": sharpe,
            "passed": sharpe >= limit,
            "reason": None,
        })

    plateau = (report or {}).get("plateau") or {}
    score = _finite(plateau.get("value"))
    limit = float(thresholds["plateau_score"])
    if score is None:
        checks.append({
            "name": "plateau_score",
            "threshold": limit,
            "actual": None,
            "passed": None,
            "reason": plateau.get("reason") or "Plateau score is not on this run.",
        })
    else:
        checks.append({
            "name": "plateau_score",
            "threshold": limit,
            "actual": score,
            "passed": score >= limit,
            "reason": None,
        })

    return {"thresholds": dict(thresholds), "checks": checks}


def _export_value(value, reason: Optional[str]):
    """A finite number, otherwise the reason (never a stand-in number)."""
    if reason and value is None:
        return reason
    if value is None:
        return reason or "Unavailable"
    return value


def export_fields(report: Optional[dict]) -> dict:
    """Flat fields added to the existing stats export.

    Current keys are left untouched by the caller; this only supplies new ones.
    A metric that could not be computed is the reason text, not a fabricated number.
    """
    if not report:
        return {"Robustness": "Robustness was not computed for this run."}
    if report.get("error") and "pbo" not in report:
        return {"Robustness": report["error"]}
    pbo = report.get("pbo") or {}
    dsr = report.get("deflated_sharpe") or {}
    plateau = report.get("plateau") or {}
    ex = report.get("ex_top_trades") or {}
    fields = {
        "PBO (CSCV)": _export_value(pbo.get("value"), pbo.get("reason")),
        "Deflated Sharpe": _export_value(dsr.get("value"), dsr.get("reason")),
        "Plateau score": _export_value(plateau.get("value"), plateau.get("reason")),
    }
    by_n = ex.get("by_n") or {}
    if ex.get("reason") and not by_n:
        for n in EX_TOP_NS:
            fields[f"Net profit ex top {n}"] = ex["reason"]
            fields[f"Profit factor ex top {n}"] = ex["reason"]
    else:
        for n in EX_TOP_NS:
            row = by_n.get(str(n)) or {}
            fields[f"Net profit ex top {n}"] = _export_value(row.get("net_profit"), row.get("reason") or ex.get("reason"))
            # Profit factor can be missing while net profit is real (no losers left).
            pf_reason = row.get("reason") if row.get("profit_factor") is None else None
            fields[f"Profit factor ex top {n}"] = _export_value(row.get("profit_factor"), pf_reason or row.get("reason"))
    slip = report.get("slippage_stress") or {}
    if slip.get("reason"):
        fields["Slippage stress"] = slip["reason"]
    else:
        fields["Slippage stress"] = json.dumps(slip.get("rows") or [], default=str)
    iso = report.get("is_oos") or {}
    if iso.get("reason"):
        fields["IS/OOS by grid point"] = iso["reason"]
    else:
        fields["IS/OOS by grid point"] = json.dumps(
            {"metric": iso.get("metric"), "rows": iso.get("rows") or []},
            default=str,
        )
    gates = report.get("gates") or {}
    if gates.get("checks"):
        parts = []
        for check in gates["checks"]:
            flag = {True: "pass", False: "fail"}.get(check.get("passed"), "unavailable")
            parts.append(f"{check.get('name')}={flag}")
        fields["Robustness gates"] = "; ".join(parts)
    elif gates.get("reason"):
        fields["Robustness gates"] = gates["reason"]
    return fields
