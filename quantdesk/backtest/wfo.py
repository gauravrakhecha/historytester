"""
quantdesk.backtest.wfo — walk-forward optimisation (v7 Phase C).

A single in-sample/out-of-sample split (``engine.run_single``) is fragile to *where* you cut the
data. Walk-forward is the industry-standard cure: slide an optimise-then-evaluate window across the
series, **re-optimising on each in-sample window and trading the frozen best params on the next,
unseen out-of-sample window**. Stitching the OOS segments yields one honest equity curve, and the
**Walk-Forward Efficiency** (OOS return ÷ IS return) quantifies how much of the in-sample edge
survives out of sample (≈1 = robust; well below 1 = overfit).

Reuses :func:`engine.make_backtest` + :func:`optimizer.optimize` per window (no new engine code).

Options premiums use the same windows. Each in-sample slice re-scores exit specs with
:func:`quantdesk.backtest.options_premium.evaluate_exit_grid` and the frozen exit is filled on
the next out-of-sample slice. A purge gap sits between the two slices so a trade cannot be open
on both sides of the cut.
"""
from __future__ import annotations

from typing import Callable, Optional, Sequence

import numpy as np
import pandas as pd

from quantdesk.backtest import metrics
from quantdesk.backtest import optimizer as _opt
from quantdesk.backtest.engine import make_backtest
from quantdesk.backtest.options_premium import (
    ExitSpec,
    build_premium_paths,
    evaluate_exit_grid,
    simulate_paths,
)


def _oos_equity(stats, init_cash: float) -> pd.Series:
    """Datetime-indexed OOS equity series for one window (falls back to a flat line)."""
    try:
        eq = stats["_equity_curve"]["Equity"].copy()
        eq.index = pd.to_datetime(eq.index)
        return eq
    except Exception:
        return pd.Series([init_cash], dtype="float64")


def _windows_from_settings(n_windows, oos_frac) -> tuple[int, float]:
    """Fill omitted window count and OOS fraction from trading rules."""
    if n_windows is not None and oos_frac is not None:
        return int(n_windows), float(oos_frac)
    try:
        from quantdesk.costs.trading_rules import wfo_oos_fraction, wfo_windows
        default_windows, default_oos = int(wfo_windows()), float(wfo_oos_fraction())
    except Exception:  # noqa: BLE001
        default_windows, default_oos = 4, 0.4
    if n_windows is None:
        n_windows = default_windows
    if oos_frac is None:
        oos_frac = default_oos
    return int(n_windows), float(oos_frac)


def window_bounds(
    n_bars: int,
    n_windows: int = 4,
    oos_frac: float = 0.4,
    anchored: bool = True,
    purge: int = 0,
    *,
    min_is: int = 50,
    min_oos: int = 30,
) -> list[tuple[int, int, int, int, int]]:
    """In-sample and out-of-sample index cuts for one walk-forward.

    Returns ``(fold, is_start, is_end, oos_start, oos_end)`` with ``is_end <= oos_start``.
    ``purge`` bars between ``is_end`` and ``oos_start`` belong to neither sample.
    ``purge=0`` is the original contiguous cut: the in-sample slice ends where the
    out-of-sample slice starts. Anchored windows always start at bar 0. Rolling
    windows keep the first in-sample length and slide forward.

    Folds whose in-sample slice would be empty after the purge are left out. The
    call raises when nothing usable remains, including the original short-data
    check (each OOS slice at least ``min_oos`` bars and the first IS at least
    ``min_is``).
    """
    n_bars = int(n_bars)
    n_windows = max(2, int(n_windows))
    purge = max(0, int(purge))
    total_oos = int(n_bars * float(oos_frac))
    oos_len = total_oos // n_windows
    is_len_first = n_bars - total_oos
    if oos_len < min_oos or is_len_first < min_is:
        raise ValueError(
            f"Dataset too short for {n_windows}-window walk-forward (have {n_bars} bars; need each OOS "
            f">={min_oos} and first IS >={min_is}). Use fewer windows, a smaller OOS fraction, or more data."
        )
    bounds = []
    for i in range(n_windows):
        oos_start = is_len_first + i * oos_len
        oos_end = n_bars if i == n_windows - 1 else oos_start + oos_len
        is_end = oos_start - purge
        if is_end <= 0:
            continue
        is_start = 0 if anchored else max(0, is_end - is_len_first)
        if is_end - is_start < min_is or oos_end - oos_start < min_oos:
            continue
        bounds.append((i, is_start, is_end, oos_start, oos_end))
    if not bounds:
        raise ValueError(
            f"Dataset too short for {n_windows}-window walk-forward with a {purge}-bar purge "
            f"(have {n_bars} bars; the purge is the longer of the exit time stop and the session "
            f"flat at 15:15). Use fewer windows, a smaller OOS fraction, or more sessions."
        )
    return bounds


def session_flat_bars(index, flat_minute: int | None = None) -> int:
    """Longest same-day hold, in bars, of a fill that is flat by the square-off.

    For each calendar day the hold is the index distance from that day's first
    bar to its last bar still strictly before the square-off (Settings, default
    15:15). A position opened on the first bar is out on that last bar. Days
    with no bar before the square-off contribute nothing. The result is in rows
    of ``index``, which is how the walk-forward slices the underlying.
    """
    idx = pd.DatetimeIndex(pd.to_datetime(index))
    if len(idx) == 0:
        return 0
    if flat_minute is None:
        from quantdesk.costs.trading_rules import flat_minute as global_flat
        flat_minute = global_flat()
    cutoff = int(flat_minute)
    minutes = idx.hour.to_numpy() * 60 + idx.minute.to_numpy()
    days = idx.normalize()
    longest = 0
    for day in pd.unique(days):
        positions = np.flatnonzero(np.asarray(days == day))
        tradable = positions[minutes[positions] < cutoff]
        if len(tradable) == 0:
            continue
        longest = max(longest, int(tradable[-1] - tradable[0]))
    return int(longest)


def purge_bars(index, specs: Sequence[ExitSpec], flat_minute: int | None = None) -> int:
    """Purge gap in underlying bars: the longer of the exit time stop and the flat.

    The time stop is the largest ``ExitSpec.time_bars`` in ``specs`` (a spec with
    no time stop contributes 0). The session flat is :func:`session_flat_bars`
    at ``flat_minute`` (Settings square-off, default 15:15). The walk-forward
    leaves this many bars out of both samples, between the in-sample end and
    the out-of-sample start, so a trade opened on the last in-sample bar is
    already flat before the out-of-sample slice.
    """
    stop = 0
    for spec in specs or []:
        bars = getattr(spec, "time_bars", None)
        if bars is None:
            continue
        stop = max(stop, int(bars))
    return max(int(stop), session_flat_bars(index, flat_minute))


def _stitch_equity(segments: list, init_cash: float) -> tuple[pd.Series, float]:
    """Chain each window's growth onto the running balance. Returns the curve and its last value."""
    running = float(init_cash)
    stitched_parts = []
    for eq in segments:
        if eq is None or len(eq) == 0 or float(eq.iloc[0]) == 0:
            continue
        seg = running * (eq / float(eq.iloc[0]))
        stitched_parts.append(seg)
        running = float(seg.iloc[-1])
    stitched = pd.concat(stitched_parts) if stitched_parts else pd.Series(dtype="float64")
    stitched = stitched[~stitched.index.duplicated(keep="first")].sort_index()
    return stitched, running


def walk_forward_efficiency(oos_return, is_return) -> float:
    """OOS/IS ratio. Non-positive in-sample returns are undefined, not a fake edge."""
    try:
        is_ann = float(is_return)
        oos_ann = float(oos_return)
    except (TypeError, ValueError):
        return float("nan")
    if is_ann <= 1e-9:
        return float("nan")
    return oos_ann / is_ann


def _pack_result(rows, segments, init_cash: float, anchored: bool) -> dict:
    stitched, running = _stitch_equity(segments, init_cash)
    windows_df = pd.DataFrame(rows)
    ok = windows_df[windows_df.get("WFE").notna()] if "WFE" in windows_df.columns else pd.DataFrame()
    wfe_vals = pd.to_numeric(ok["WFE"], errors="coerce").dropna() if not ok.empty else pd.Series(dtype="float64")
    is_ret = pd.to_numeric(windows_df.get("IS Return [%]"), errors="coerce").dropna() if "IS Return [%]" in windows_df else pd.Series(dtype="float64")
    oos_ret = pd.to_numeric(windows_df.get("OOS Return [%]"), errors="coerce").dropna() if "OOS Return [%]" in windows_df else pd.Series(dtype="float64")
    if not segments:
        raise RuntimeError("Walk-forward produced no usable OOS windows (every window failed).")
    return {
        "windows": windows_df,
        "stitched_equity": stitched,
        "wfe_median": float(wfe_vals.median()) if len(wfe_vals) else float("nan"),
        "wfe_mean": float(wfe_vals.mean()) if len(wfe_vals) else float("nan"),
        "combined_oos_return_pct": (running / init_cash - 1) * 100 if len(stitched) else float("nan"),
        "is_return_mean_pct": float(is_ret.mean()) if len(is_ret) else float("nan"),
        "oos_return_mean_pct": float(oos_ret.mean()) if len(oos_ret) else float("nan"),
        "n_windows": len(segments),
        "anchored": anchored,
        "error": None,
    }


def walk_forward(
    df: pd.DataFrame,
    code: str,
    init_cash: float,
    total_commission: float,
    margin: float,
    *,
    opt_kwargs: dict,
    maximize: str,
    mode: str = "Grid Search (Exhaustive)",
    n_windows: int | None = None,
    oos_frac: float | None = None,
    anchored: bool = True,
    n_trials: int | None = None,
    segment: Optional[str] = None,
    slippage: float = 0.0,
    preset: Optional[str] = None,
    progress_cb: Optional[Callable[[float, str], None]] = None,
) -> dict:
    """Run anchored/rolling walk-forward optimisation. Returns a result dict.

    Parameters
    ----------
    opt_kwargs : the same param-range dict ``engine.run_single`` uses (must be non-empty).
    maximize : the metric/objective optimised on each in-sample window.
    mode : "Grid Search (Exhaustive)" or "Optuna (...)".
    n_windows : number of OOS windows (>= 2).
    oos_frac : fraction of the WHOLE series used as combined out-of-sample (split across windows).
    anchored : True = IS always starts at bar 0 and grows; False = fixed-length rolling IS window.

    Returns ``{windows: DataFrame, stitched_equity: Series, wfe_median, wfe_mean,
    combined_oos_return_pct, is_return_mean_pct, oos_return_mean_pct, n_windows, anchored, error}``.

    ``n_trials``, ``n_windows`` and ``oos_frac`` default to the Settings values
    (30 trials, 4 windows, 0.4 out-of-sample until you change them).
    """
    if n_trials is None:
        from quantdesk.costs.trading_rules import wfo_trials
        n_trials = wfo_trials()
    n_windows, oos_frac = _windows_from_settings(n_windows, oos_frac)
    if not opt_kwargs:
        raise ValueError("Walk-forward needs at least one parameter range to optimise.")
    bounds = window_bounds(len(df), n_windows, oos_frac, anchored, purge=0)
    rows, segments = [], []
    n_folds = max(n_windows, bounds[-1][0] + 1)
    for fold, is_start, is_end, oos_start, oos_end in bounds:
        is_df, oos_df = df.iloc[is_start:is_end], df.iloc[oos_start:oos_end]
        try:
            bt_is = make_backtest(is_df, code, init_cash, total_commission, margin, segment=segment, slippage=slippage, preset=preset)
            _, best, _meta = _opt.optimize(bt_is, mode, opt_kwargs, maximize, n_trials, None)
            is_stats = make_backtest(is_df, code, init_cash, total_commission, margin, segment=segment, slippage=slippage, preset=preset).run(**best)
            oos_stats = make_backtest(oos_df, code, init_cash, total_commission, margin, segment=segment, slippage=slippage, preset=preset).run(**best)
        except Exception as e:  # noqa: BLE001 - record per-window failure, keep going
            rows.append({"Window": fold + 1, "Error": str(e)[:120]})
            continue

        is_ann = metrics.annualized_return(is_stats)
        oos_ann = metrics.annualized_return(oos_stats)
        wfe = walk_forward_efficiency(oos_ann, is_ann)
        rows.append({
            "Window": fold + 1,
            "IS bars": len(is_df), "OOS bars": len(oos_df),
            "Best Params": best,
            "IS Return [%]": round(float(is_stats.get("Return [%]", 0)), 2),
            "OOS Return [%]": round(float(oos_stats.get("Return [%]", 0)), 2),
            "IS Ann [%]": round(float(is_ann), 2), "OOS Ann [%]": round(float(oos_ann), 2),
            "OOS Sharpe": round(float(metrics.safe_stat(oos_stats, "Sharpe Ratio")), 2),
            "OOS Trades": int(metrics.safe_stat(oos_stats, "# Trades")),
            "WFE": round(float(wfe), 2) if not np.isnan(wfe) else None,
        })
        segments.append(_oos_equity(oos_stats, init_cash))
        if progress_cb:
            progress_cb((fold + 1) / n_folds, f"Walk-forward window {fold + 1}/{n_folds}")

    return _pack_result(rows, segments, init_cash, anchored)


class _CutoffStore:
    """Premium store that hides bars at or after ``end``.

    In-sample paths can still finish inside the purge. They cannot read the
    out-of-sample slice. Expiries and contract lookup stay on the real store.
    """

    def __init__(self, store, end):
        self._store = store
        self._end = pd.Timestamp(end)

    def expiries(self, symbol: str):
        return self._store.expiries(symbol)

    def read_contract(self, symbol, expiry, strike, right):
        frame = self._store.read_contract(symbol, expiry, strike, right)
        if frame is None or len(frame) == 0:
            return frame
        kept = frame.loc[pd.to_datetime(frame.index) < self._end]
        if kept.empty:
            return kept
        return kept


def _chrono(underlying: pd.DataFrame) -> pd.DataFrame:
    frame = underlying.copy()
    if not isinstance(frame.index, pd.DatetimeIndex):
        if "Timestamp" in frame.columns:
            frame = frame.set_index("Timestamp")
        elif "time" in frame.columns:
            frame = frame.set_index("time")
        else:
            raise ValueError("underlying needs a datetime index or a time column.")
    frame.index = pd.to_datetime(frame.index)
    if getattr(frame.index, "tz", None) is not None:
        frame.index = frame.index.tz_convert("Asia/Kolkata").tz_localize(None)
    frame = frame.sort_index()
    return frame[~frame.index.duplicated(keep="last")]


def _signals_between(signals: pd.DataFrame, index: pd.DatetimeIndex, start: int, end: int) -> pd.DataFrame:
    if signals is None or len(signals) == 0 or start >= end:
        return signals.iloc[0:0].copy() if isinstance(signals, pd.DataFrame) else pd.DataFrame()
    t0 = pd.Timestamp(index[start])
    t1 = pd.Timestamp(index[end]) if end < len(index) else pd.Timestamp(index[-1]) + pd.Timedelta(days=1)
    times = pd.to_datetime(signals["time"])
    return signals.loc[(times >= t0) & (times < t1)].reset_index(drop=True)


def _spec_params(spec: ExitSpec) -> dict:
    return {
        "exit": spec.name,
        "time_bars": spec.time_bars,
        "target_pct": spec.target_pct,
        "stop_pct": spec.stop_pct,
        "trail_pct": spec.trail_pct,
        "use_signal": bool(spec.use_signal),
    }


def _best_result(results):
    """Highest period return, then highest net. Equal keys keep the earlier spec."""
    def key(item):
        metrics_row = item.metrics or {}
        return (float(metrics_row.get("return_pct") or 0.0), float(metrics_row.get("net") or 0.0))

    return max(results, key=key)


def _equity_series(result, init_cash: float, anchor) -> pd.Series:
    equity = result.equity
    if equity is None or equity.empty:
        return pd.Series([float(init_cash)], index=pd.DatetimeIndex([pd.Timestamp(anchor)]))
    series = pd.Series(equity["equity"].to_numpy(dtype=float), index=pd.to_datetime(equity["time"]))
    return series[~series.index.duplicated(keep="last")].sort_index()


def _period_ann(return_pct: float, start, end):
    days = (pd.Timestamp(end) - pd.Timestamp(start)).days
    if days <= 0:
        return None
    return round(((float(return_pct) / 100.0 + 1.0) ** (365.25 / days) - 1.0) * 100.0, 2)


def walk_forward_options(
    underlying: pd.DataFrame,
    signals: pd.DataFrame,
    store,
    specs: Sequence[ExitSpec],
    *,
    symbol: str,
    min_days: int = 1,
    strike: str | int = "ATM",
    slippage: float = 0.0,
    preset: str = "zerodha",
    max_positions: int = 1,
    initial_capital: float = 500_000.0,
    n_windows: int | None = None,
    oos_frac: float | None = None,
    anchored: bool = True,
    entry_on_next_bar: bool = False,
    horizon: Optional[int] = None,
    progress_cb: Optional[Callable[[float, str], None]] = None,
) -> dict:
    """Walk-forward the option exits on the same anchored or rolling windows.

    Signals stay on ``underlying``. Fills, lots, strikes and charges come from
    :mod:`quantdesk.backtest.options_premium` and ``store``. Each window scores
    ``specs`` on the in-sample signals and trades the winning exit, frozen, on
    the out-of-sample signals.

    The purge gap is :func:`purge_bars`: the longer of the largest exit time
    stop and the session flat at 15:15. In-sample premium paths are cut at the
    out-of-sample start, which only hides bars the purge has already kept a
    finished trade from needing.

    The result matches :func:`walk_forward` (windows, stitched equity, walk-forward
    efficiency) and adds ``purge_bars`` and ``folds`` (the cuts and the trades).
    Efficiency is the median of out-of-sample period return ÷ in-sample period
    return. An intraday window is often shorter than a day, so this is the
    period return rather than an annualised figure.
    """
    if signals is None or len(signals) == 0:
        raise ValueError("Walk-forward needs at least one option signal.")
    if not specs:
        raise ValueError("Walk-forward needs at least one option exit to score.")
    n_windows, oos_frac = _windows_from_settings(n_windows, oos_frac)
    frame = _chrono(underlying)
    from quantdesk.costs.instruments import square_off_minute
    purge = purge_bars(frame.index, specs, flat_minute=square_off_minute(symbol))
    bounds = window_bounds(len(frame), n_windows, oos_frac, anchored, purge=purge)
    span = max((int(spec.time_bars) for spec in specs if spec.time_bars is not None), default=0)
    path_horizon = max(375, span, int(horizon) if horizon else 0)
    shared = dict(
        slippage=float(slippage),
        preset=preset,
        max_positions=max(1, int(max_positions)),
        initial_capital=float(initial_capital),
    )
    rows, segments, folds = [], [], []
    n_folds = max(int(n_windows), bounds[-1][0] + 1)
    for fold, is_start, is_end, oos_start, oos_end in bounds:
        try:
            is_signals = _signals_between(signals, frame.index, is_start, is_end)
            oos_signals = _signals_between(signals, frame.index, oos_start, oos_end)
            is_store = _CutoffStore(store, frame.index[oos_start])
            is_paths = build_premium_paths(
                symbol, frame, is_signals, is_store,
                min_days=int(min_days), strike=strike, horizon=path_horizon,
                entry_on_next_bar=entry_on_next_bar,
            )
            scored = evaluate_exit_grid(symbol, is_paths, specs, **shared)
            best = _best_result(scored)
            oos_paths = build_premium_paths(
                symbol, frame, oos_signals, store,
                min_days=int(min_days), strike=strike, horizon=path_horizon,
                entry_on_next_bar=entry_on_next_bar,
            )
            oos = simulate_paths(symbol, oos_paths, best.spec, **shared)
        except Exception as exc:  # noqa: BLE001 - record per-window failure, keep going
            rows.append({"Window": fold + 1, "Error": str(exc)[:120]})
            continue

        is_ret = float(best.metrics.get("return_pct") or 0.0)
        oos_ret = float(oos.metrics.get("return_pct") or 0.0)
        wfe = walk_forward_efficiency(oos_ret, is_ret)
        is_anchor = frame.index[is_start]
        oos_anchor = frame.index[oos_start]
        is_last = frame.index[is_end - 1]
        oos_last = frame.index[oos_end - 1]
        rows.append({
            "Window": fold + 1,
            "IS bars": is_end - is_start,
            "OOS bars": oos_end - oos_start,
            "Purge bars": purge,
            "Best Params": _spec_params(best.spec),
            "IS Return [%]": round(is_ret, 2),
            "OOS Return [%]": round(oos_ret, 2),
            "IS Ann [%]": _period_ann(is_ret, is_anchor, is_last),
            "OOS Ann [%]": _period_ann(oos_ret, oos_anchor, oos_last),
            "OOS Trades": int(oos.metrics.get("n") or 0),
            "WFE": round(float(wfe), 2) if not np.isnan(wfe) else None,
        })
        segments.append(_equity_series(oos, initial_capital, oos_anchor))
        folds.append({
            "fold": fold,
            "is_start": is_start,
            "is_end": is_end,
            "oos_start": oos_start,
            "oos_end": oos_end,
            "spec": best.spec,
            "is_trades": best.trades,
            "oos_trades": oos.trades,
        })
        if progress_cb:
            progress_cb((fold + 1) / n_folds, f"Walk-forward window {fold + 1}/{n_folds}")

    packed = _pack_result(rows, segments, float(initial_capital), anchored)
    packed["purge_bars"] = purge
    packed["folds"] = folds
    return packed
