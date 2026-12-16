"""
quantdesk.backtest.optimizer — grid search + Optuna Bayesian optimisation.

Port of the optimiser block (upstox_app.py:2515-2542). Two engines:
- **Optuna** (Bayesian): suggest params per trial, maximise the chosen metric, then run once
  more with the best params to return a full stats object.
- **Grid Search**: ``backtesting.Backtest.optimize`` over the cartesian product.

Fix vs original: the Optuna integer upper bound is clamped to ``max(start, stop-step)`` so a
single-value range can't produce ``high < low``.

v7 Phase C — validation: every run now also returns a ``meta`` dict for downstream rigor:
- grid mode surfaces the previously-discarded ``return_heatmap`` (parameter-stability surface);
- Optuna mode records each trial's params/objective/per-period Sharpe (the trial-Sharpe
  variance feeds the Deflated Sharpe Ratio) and exposes the ``"__PSR__"`` objective.

Every finished run also calls :mod:`quantdesk.backtest.robustness` and stores the panel on
``meta["robustness"]``. That call does not choose parameters.
"""
from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Callable, Optional

import pandas as pd

# Sentinel objective: maximise the Probabilistic Sharpe Ratio (computed per trial from returns).
PSR_OBJECTIVE = "__PSR__"


def default_n_trials() -> int:
    """Optimiser trial count from Settings (50 until that rule is edited)."""
    from quantdesk.costs.trading_rules import optimizer_trials
    return int(optimizer_trials())


def _trial_sharpe_and_psr(res):
    """Per-period (daily) Sharpe, PSR, and the daily returns for one finished trial."""
    from quantdesk.backtest import metrics
    from quantdesk.backtest.robustness import per_period_sharpe
    try:
        sr, rets = per_period_sharpe(res)
        mo = metrics.sharpe_moments(rets) if rets is not None and len(rets) else None
        if mo is None:
            return sr, float("nan"), rets
        psr = metrics.probabilistic_sharpe_ratio(mo["sr"], mo["n"], mo["skew"], mo["kurtosis"], 0.0)
        return sr, psr, rets
    except Exception:
        return float("nan"), float("nan"), pd.Series(dtype="float64")


def _optuna_optimize(bt, opt_kwargs, maximize, n_trials, progress_cb=None):
    import numpy as np
    import optuna

    optuna.logging.set_verbosity(optuna.logging.WARNING)

    _SENTINEL = -999.0
    is_psr = maximize == PSR_OBJECTIVE
    trial_sharpes: list = []
    trial_returns: list = []

    def objective(trial):
        trial_kwargs = {}
        for k, v in opt_kwargs.items():
            if isinstance(v, range):
                high = max(v.start, v.stop - v.step)
                trial_kwargs[k] = trial.suggest_int(k, v.start, high, step=v.step)
            else:
                vals = list(v)
                # An int-natured param given as a float list (e.g. periods) must use suggest_int,
                # else Optuna feeds e.g. period=13.74 into indicators -> every trial silently fails.
                if vals and all(float(x).is_integer() for x in vals):
                    trial_kwargs[k] = trial.suggest_int(k, int(min(vals)), int(max(vals)))
                else:
                    trial_kwargs[k] = trial.suggest_float(k, min(vals), max(vals))
        res = bt.run(**trial_kwargs)
        sr, psr, rets = _trial_sharpe_and_psr(res)
        trial_sharpes.append(sr)
        trial_returns.append(rets)
        trial.set_user_attr("sharpe", sr)
        if is_psr:
            val = psr
        else:
            val = res.get(maximize, 0)
        return float(val) if val is not None and not pd.isna(val) else _SENTINEL

    study = optuna.create_study(direction="maximize")
    if progress_cb:
        def _cb(study_, trial_):
            progress_cb(len(study_.trials) / n_trials, f"Optuna trial {len(study_.trials)}/{n_trials}")

        study.optimize(objective, n_trials=n_trials, callbacks=[_cb])
    else:
        study.optimize(objective, n_trials=n_trials)

    # Don't return a fake "best" when every trial failed (sentinel) — surface it.
    if study.best_value is None or study.best_value <= _SENTINEL + 1.0:
        raise RuntimeError(
            "Optimizer found no valid parameter configuration (all trials failed). "
            "Check the parameter ranges/types for the selected indicators."
        )
    stats = bt.run(**study.best_params)

    # Trials table (params + objective + per-trial Sharpe) for the parameter-stability view.
    rows = []
    for t in study.trials:
        if t.value is None or t.value <= _SENTINEL + 1.0:
            continue
        row = dict(t.params)
        row["objective"] = float(t.value)
        row["sharpe"] = float(t.user_attrs.get("sharpe", float("nan")))
        rows.append(row)
    trials_df = pd.DataFrame(rows)
    clean_sharpes = [s for s in trial_sharpes if s is not None and not pd.isna(s)]
    # One recorded Sharpe per completed objective call: that is the configuration count.
    n_evaluated = len(trial_sharpes)
    returns_by_config = {}
    for i, rets in enumerate(trial_returns):
        if isinstance(rets, pd.Series) and len(rets):
            returns_by_config[f"trial_{i}"] = rets
    meta = {
        "engine": "optuna",
        "heatmap": None,
        "trials": trials_df,
        "trial_sharpes": clean_sharpes or None,
        "n_trials": n_evaluated,
        "maximize": maximize,
    }
    _attach_robustness(
        meta,
        stats=stats,
        engine="optuna",
        n_configurations=n_evaluated,
        trial_sharpes=trial_sharpes,
        returns_by_config=returns_by_config,
        heatmap=None,
        best_params=dict(study.best_params),
        run_at_spread=_spread_runner(bt, dict(study.best_params)),
        reference_price=_reference_price(bt._data),
        is_oos_rows=None,
        is_oos_metric=None,
        is_oos_reason=None,
    )
    return stats, dict(study.best_params), meta


def _backtest_run_kwargs(bt) -> dict:
    """Keyword args needed to rebuild ``bt`` (commission callables included)."""
    broker = bt._broker
    kw = dict(getattr(broker, "keywords", {}) or {})
    return {
        "cash": kw.get("cash", 10_000),
        "spread": kw.get("spread", 0.0),
        "commission": kw.get("commission", 0.0),
        "margin": kw.get("margin", 1.0),
        "trade_on_close": kw.get("trade_on_close", False),
        "hedging": kw.get("hedging", False),
        "exclusive_orders": kw.get("exclusive_orders", False),
        "finalize_trades": bool(getattr(bt, "_finalize_trades", False)),
    }


def _objective_value(stats, maximize) -> float:
    val = stats.get(maximize, float("nan"))
    if val is None or pd.isna(val):
        return float("nan")
    try:
        return float(val)
    except (TypeError, ValueError):
        return float("nan")


def _grid_eval_point(strategy_cls, data, run_kwargs, params, maximize):
    """Evaluate one grid point on a private Strategy subclass.

    Top-level so a process pool can pickle it when the strategy class and the
    commission callable are themselves picklable. The grid driver uses a thread
    pool instead: ``Backtest.optimize`` pickles the Backtest into a process
    pool, and that crashes on ``exec``'d strategy classes and on the closure
    returned by ``costs.india.make_fee_model``.

    The returned payload carries the objective used to rank the grid plus the
    per-period returns the robustness panel needs. Ranking still uses only the
    objective.
    """
    from backtesting import Backtest
    from quantdesk.backtest.robustness import per_period_sharpe

    cloned = type(strategy_cls.__name__, (strategy_cls,), {})
    local = Backtest(data.copy(), cloned, **run_kwargs)
    stats = local.run(**params)
    sr, rets = per_period_sharpe(stats)
    return params, {
        "value": _objective_value(stats, maximize),
        "per_period_sharpe": sr,
        "returns": rets,
    }


def _spread_runner(bt, params):
    """Re-run ``params`` on the same sample with a different fractional spread."""
    run_kwargs = _backtest_run_kwargs(bt)
    strategy_cls = bt._strategy
    data = bt._data

    def run(spread: float):
        from backtesting import Backtest
        kw = dict(run_kwargs)
        kw["spread"] = float(spread)
        cloned = type(strategy_cls.__name__, (strategy_cls,), {})
        return Backtest(data.copy(), cloned, **kw).run(**params)

    return run


def _reference_price(data) -> float:
    try:
        close = pd.to_numeric(data["Close"], errors="coerce").dropna()
    except Exception:
        return float("nan")
    if close.empty:
        return float("nan")
    return float(close.median())


def _attach_robustness(meta, **kwargs) -> None:
    """Call the robustness module. A failure is stored; it does not discard the run."""
    from quantdesk.backtest import robustness
    try:
        meta["robustness"] = robustness.assess(**kwargs)
    except Exception as exc:
        meta["robustness"] = {"error": f"Robustness panel failed: {exc}"}


def _eval_grid(strategy_cls, data, run_kwargs, combos, keys, maximize) -> tuple[dict, dict]:
    """Score every combination. Returns ``(objective_by_key, payload_by_key)``."""
    workers = max(1, min(len(combos), os.cpu_count() or 1, 8))
    scored: dict[tuple, float] = {}
    payloads: dict[tuple, dict] = {}

    def _store(params, payload):
        key = tuple(params[k] for k in keys)
        scored[key] = payload["value"] if payload else float("nan")
        if payload:
            payloads[key] = payload

    if workers == 1 or len(combos) == 1:
        for params in combos:
            try:
                got, payload = _grid_eval_point(strategy_cls, data, run_kwargs, params, maximize)
            except Exception:
                got, payload = params, None
            _store(got, payload)
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {
                pool.submit(_grid_eval_point, strategy_cls, data, run_kwargs, params, maximize): params
                for params in combos
            }
            for fut in as_completed(futures):
                params = futures[fut]
                try:
                    got, payload = fut.result()
                except Exception:
                    got, payload = params, None
                _store(got, payload)
    return scored, payloads


def _grid_optimize(bt, opt_kwargs, maximize, oos_df=None, oos_unavailable_reason=None):
    # PSR isn't a backtesting.py stat key; grid mode maximises Sharpe instead.
    # The winner is still chosen only from this objective. Deflated Sharpe is
    # computed afterwards from each configuration's per-period Sharpe.
    grid_maximize = "Sharpe Ratio" if maximize == PSR_OBJECTIVE else maximize
    import itertools

    keys = list(opt_kwargs)
    axes = []
    for v in opt_kwargs.values():
        axes.append(list(v) if not isinstance(v, range) else list(v))
    combos = [dict(zip(keys, combo)) for combo in itertools.product(*axes)]
    if not combos:
        raise ValueError("No admissible parameter combinations to test")

    run_kwargs = _backtest_run_kwargs(bt)
    data = bt._data
    strategy_cls = bt._strategy
    scored, payloads = _eval_grid(strategy_cls, data, run_kwargs, combos, keys, grid_maximize)

    ordered = [tuple(params[k] for k in keys) for params in combos]
    if len(keys) == 1:
        heatmap = pd.Series(
            [scored[c] for c in ordered],
            index=pd.Index([c[0] for c in ordered], name=keys[0]),
        )
    else:
        heatmap = pd.Series(
            [scored[c] for c in ordered],
            index=pd.MultiIndex.from_tuples(ordered, names=keys),
        )

    finite = heatmap.dropna()
    if finite.empty:
        stats = bt.run(**combos[0])
        best_params = dict(combos[0])
    else:
        best_key = finite.idxmax()
        if not isinstance(best_key, tuple):
            best_key = (best_key,)
        best_params = dict(zip(keys, best_key))
        stats = bt.run(**best_params)
    strat = stats.get("_strategy", None)
    best = {k: getattr(strat, k, best_params.get(k)) for k in opt_kwargs} if strat is not None else dict(best_params)
    trial_sharpes = []
    returns_by_config = {}
    for key in ordered:
        payload = payloads.get(key) or {}
        sr = payload.get("per_period_sharpe", float("nan"))
        trial_sharpes.append(sr)
        rets = payload.get("returns")
        if isinstance(rets, pd.Series) and len(rets):
            returns_by_config[str(key)] = rets
    is_oos_rows = None
    is_oos_reason = None
    if oos_df is not None:
        _oos_scored, oos_payloads = _eval_grid(
            strategy_cls, oos_df, run_kwargs, combos, keys, grid_maximize,
        )
        is_oos_rows = []
        for params, key in zip(combos, ordered):
            is_payload = payloads.get(key) or {}
            oos_payload = oos_payloads.get(key)
            row = {
                "params": params,
                "in_sample": is_payload.get("value", scored.get(key)),
                "out_of_sample": None if oos_payload is None else oos_payload.get("value"),
            }
            if oos_payload is None:
                row["reason"] = "Out-of-sample evaluation failed for this grid point."
            is_oos_rows.append(row)
    else:
        is_oos_reason = oos_unavailable_reason or (
            "In-sample versus out-of-sample for every grid point needs the out-of-sample "
            "frame from the existing split. This run did not supply one."
        )
    meta = {
        "engine": "grid",
        "heatmap": heatmap,
        "trials": None,
        "trial_sharpes": [s for s in trial_sharpes if s is not None and not pd.isna(s)] or None,
        "n_trials": int(len(heatmap)),
        "maximize": grid_maximize,
    }
    _attach_robustness(
        meta,
        stats=stats,
        engine="grid",
        n_configurations=int(len(heatmap)),
        trial_sharpes=trial_sharpes,
        returns_by_config=returns_by_config,
        heatmap=heatmap,
        best_params=best_params,
        run_at_spread=_spread_runner(bt, best_params),
        reference_price=_reference_price(data),
        is_oos_rows=is_oos_rows,
        is_oos_metric=grid_maximize,
        is_oos_reason=is_oos_reason,
    )
    return stats, best, meta


def optimize(
    bt,
    mode: str,
    opt_kwargs: dict,
    maximize: str,
    n_trials: int = 50,
    progress_cb: Optional[Callable[[float, str], None]] = None,
    *,
    oos_df: Optional[pd.DataFrame] = None,
    oos_unavailable_reason: Optional[str] = None,
):
    """Run the chosen optimiser. Returns ``(stats, best_params, meta)``.

    ``meta`` carries validation artefacts: ``heatmap`` (grid), ``trials``/``trial_sharpes``
    (Optuna), ``n_trials`` and ``maximize`` — used for the parameter-stability surface and the
    Deflated Sharpe Ratio — plus ``robustness``, the panel from
    :mod:`quantdesk.backtest.robustness`.

    ``oos_df`` is the out-of-sample frame the engine already split off. Grid search
    scores every point on it after the winner is chosen. It is not used to pick
    the winner, and it is not a second split.
    """
    if mode.startswith("Optuna"):
        return _optuna_optimize(bt, opt_kwargs, maximize, n_trials, progress_cb)
    return _grid_optimize(
        bt, opt_kwargs, maximize,
        oos_df=oos_df, oos_unavailable_reason=oos_unavailable_reason,
    )
