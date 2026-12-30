"""Fast multi-asset parameter sweep.

Runs vectorized strategy-template grids across a universe loaded from the
DuckDB data lake or a dict of OHLCV frames. Uses ``vectorbt.Portfolio.from_signals``
when vectorbt is installed; otherwise a NumPy/Pandas engine. The winning
parameter set can be handed to the event-driven portfolio backtester.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from itertools import product
from typing import Any, Iterable, Mapping, Optional, Sequence, Union

import numpy as np
import pandas as pd

from quantdesk.backtest.optional_deps import has_vectorbt, vectorbt_module
from quantdesk.backtest.portfolio import PortfolioConfig, PortfolioResult, load_universe_bars, run_portfolio_backtest
from quantdesk.backtest.portfolio_metrics import cagr, max_drawdown, sharpe, sortino
from quantdesk.backtest.portfolio_signals import rsi
from quantdesk.core.logging import get_logger
from quantdesk.data.lake.api import DataLake

log = get_logger("backtest.vector_sweep")

STRATEGY_TEMPLATES = (
    "ema_crossover",
    "sma_crossover",
    "rsi_mean_reversion",
    "donchian_breakout",
    "kama_trend",
)

DEFAULT_GRIDS: dict[str, dict[str, list]] = {
    "ema_crossover": {"fast": [8, 12, 20], "slow": [21, 50]},
    "sma_crossover": {"fast": [10, 20], "slow": [50, 100]},
    "rsi_mean_reversion": {"period": [7, 14], "oversold": [25, 30], "overbought": [70, 75]},
    "donchian_breakout": {"lookback": [10, 20, 55]},
    "kama_trend": {"period": [10, 20], "fast": [2], "slow": [30]},
}

LEADERBOARD_METRICS = (
    "sharpe",
    "sortino",
    "cagr",
    "max_drawdown",
    "calmar",
    "win_rate",
    "profit_factor",
    "trade_count",
)

DataLike = Union[pd.DataFrame, Mapping[str, pd.DataFrame], DataLake]


@dataclass
class SweepConfig:
    strategy: str = "ema_crossover"
    param_grid: dict = field(default_factory=dict)
    sl_pct: Union[float, Sequence[float]] = 0.02
    tgt_pct: Union[float, Sequence[float]] = 0.04
    fees: float = 0.0003
    slippage: float = 0.0002
    init_cash: float = 1_000_000.0
    rank_by: str = "sharpe"
    backend: Optional[str] = None  # None = auto, or vectorbt / numpy-vectorized
    heatmap_x: Optional[str] = None
    heatmap_y: Optional[str] = None


@dataclass
class SweepResult:
    leaderboard: pd.DataFrame
    heatmap: pd.DataFrame
    backend: str
    best_params: dict
    strategy: str
    config: dict
    equity: Optional[pd.Series] = None


def _as_list(value) -> list:
    if value is None:
        return []
    if isinstance(value, (list, tuple, np.ndarray, pd.Index)):
        return list(value)
    return [value]


def _norm_ohlcv(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    rename = {}
    for src, dest in (
        ("Open", "open"), ("High", "high"), ("Low", "low"), ("Close", "close"),
        ("Volume", "volume"), ("Timestamp", "timestamp"),
    ):
        if src in out.columns and dest not in out.columns:
            rename[src] = dest
    out = out.rename(columns=rename)
    if "timestamp" not in out.columns:
        if "index" in out.columns and pd.api.types.is_datetime64_any_dtype(out["index"]):
            out = out.rename(columns={"index": "timestamp"})
        elif isinstance(out.index, pd.DatetimeIndex):
            out = out.reset_index().rename(columns={out.index.name or "index": "timestamp"})
        else:
            raise ValueError("OHLCV needs a timestamp column or DatetimeIndex.")
    out["timestamp"] = pd.to_datetime(out["timestamp"])
    for col in ("open", "high", "low", "close"):
        if col not in out.columns:
            raise ValueError(f"OHLCV missing {col}")
        out[col] = pd.to_numeric(out[col], errors="coerce")
    if "volume" not in out.columns:
        out["volume"] = 0.0
    else:
        out["volume"] = pd.to_numeric(out["volume"], errors="coerce").fillna(0.0)
    return out.dropna(subset=["timestamp", "close"]).sort_values("timestamp").drop_duplicates("timestamp").reset_index(drop=True)


def panel_to_symbol_frames(bars: pd.DataFrame) -> dict[str, pd.DataFrame]:
    if bars is None or bars.empty:
        return {}
    frame = bars.copy()
    key = "symbol" if "symbol" in frame.columns else ("isin" if "isin" in frame.columns else None)
    if key is None:
        return {"ASSET": _norm_ohlcv(frame)}
    out = {}
    for name, grp in frame.groupby(key, sort=True):
        out[str(name)] = _norm_ohlcv(grp)
    return out


def load_sweep_universe(
    data: DataLike,
    *,
    universe: Optional[str] = None,
    symbols: Optional[Sequence[str]] = None,
    start=None,
    end=None,
    adjusted: bool = True,
    timeframe: str = "1d",
) -> dict[str, pd.DataFrame]:
    """Accept a lake, a long OHLCV panel, or a dict of per-symbol frames."""
    if isinstance(data, DataLake):
        bars = load_universe_bars(
            lake=data,
            universe=universe,
            start=start,
            end=end,
            adjusted=adjusted,
            timeframe=timeframe,
        )
        frames = panel_to_symbol_frames(bars)
        if symbols:
            wanted = {str(s).upper() for s in symbols}
            frames = {k: v for k, v in frames.items() if k.upper() in wanted or k in wanted}
        return frames
    if isinstance(data, Mapping) and not isinstance(data, pd.DataFrame):
        return {str(k): _norm_ohlcv(v) for k, v in data.items() if v is not None and len(v)}
    if isinstance(data, pd.DataFrame):
        return panel_to_symbol_frames(data)
    raise TypeError("Sweep data must be a DataLake, a long OHLCV panel, or a dict of frames.")


def _ema(close: pd.Series, span: int) -> pd.Series:
    return close.ewm(span=max(1, int(span)), adjust=False, min_periods=max(1, int(span))).mean()


def _sma(close: pd.Series, window: int) -> pd.Series:
    w = max(1, int(window))
    return close.rolling(w, min_periods=w).mean()


def kama(close: pd.Series, period: int = 10, fast: int = 2, slow: int = 30) -> pd.Series:
    period = max(2, int(period))
    change = (close - close.shift(period)).abs()
    volatility = close.diff().abs().rolling(period, min_periods=period).sum()
    er = change / volatility.replace(0.0, np.nan)
    fast_sc = 2.0 / (int(fast) + 1.0)
    slow_sc = 2.0 / (int(slow) + 1.0)
    sc = (er * (fast_sc - slow_sc) + slow_sc) ** 2
    values = close.to_numpy(dtype="float64")
    sc_v = sc.to_numpy(dtype="float64")
    out = np.full(len(values), np.nan)
    start = period
    if len(values) <= start:
        return pd.Series(out, index=close.index)
    out[start] = values[start]
    for i in range(start + 1, len(values)):
        prev = out[i - 1]
        coeff = sc_v[i] if np.isfinite(sc_v[i]) else slow_sc ** 2
        if not np.isfinite(prev):
            out[i] = values[i]
        else:
            out[i] = prev + coeff * (values[i] - prev)
    return pd.Series(out, index=close.index)


def generate_signals(frame: pd.DataFrame, strategy: str, params: Mapping[str, Any]) -> tuple[pd.Series, pd.Series]:
    """Boolean entry/exit series aligned to the frame index. No lookahead in indicators."""
    data = _norm_ohlcv(frame).set_index("timestamp")
    close, high, low = data["close"], data["high"], data["low"]
    strategy = str(strategy or "ema_crossover").strip().lower()
    idx = data.index
    false = pd.Series(False, index=idx)

    if strategy in {"ema_crossover", "ema", "ema_cross"}:
        fast = int(params.get("fast", 12))
        slow = int(params.get("slow", 26))
        if fast >= slow:
            return false, false
        f, s = _ema(close, fast), _ema(close, slow)
        entries = (f > s) & (f.shift(1) <= s.shift(1))
        exits = (f < s) & (f.shift(1) >= s.shift(1))
    elif strategy in {"sma_crossover", "sma", "sma_cross"}:
        fast = int(params.get("fast", 10))
        slow = int(params.get("slow", 50))
        if fast >= slow:
            return false, false
        f, s = _sma(close, fast), _sma(close, slow)
        entries = (f > s) & (f.shift(1) <= s.shift(1))
        exits = (f < s) & (f.shift(1) >= s.shift(1))
    elif strategy in {"rsi_mean_reversion", "rsi"}:
        period = int(params.get("period", params.get("lookback", 14)))
        oversold = float(params.get("oversold", 30))
        overbought = float(params.get("overbought", 70))
        r = rsi(close, period=period)
        entries = (r < oversold) & (r.shift(1) >= oversold)
        exits = (r > overbought) & (r.shift(1) <= overbought)
    elif strategy in {"donchian_breakout", "breakout", "donchian"}:
        lookback = max(2, int(params.get("lookback", params.get("period", 20))))
        upper = high.rolling(lookback, min_periods=lookback).max().shift(1)
        lower = low.rolling(lookback, min_periods=lookback).min().shift(1)
        entries = close > upper
        exits = close < lower
    elif strategy in {"kama_trend", "kama", "trend"}:
        period = int(params.get("period", params.get("lookback", 10)))
        fast = int(params.get("fast", 2))
        slow = int(params.get("slow", 30))
        k = kama(close, period=period, fast=fast, slow=slow)
        entries = (close > k) & (close.shift(1) <= k.shift(1))
        exits = (close < k) & (close.shift(1) >= k.shift(1))
    else:
        raise ValueError(f"Unknown strategy template: {strategy}")
    return entries.fillna(False).astype(bool), exits.fillna(False).astype(bool)


def template_position_series(frame: pd.DataFrame, strategy: str, params: Optional[Mapping[str, Any]] = None) -> pd.Series:
    """Long/flat series (1/0) for the event-driven portfolio engine."""
    data = _norm_ohlcv(frame)
    entries, exits = generate_signals(data, strategy, params or {})
    pos = np.zeros(len(data), dtype="int64")
    in_pos = 0
    e = entries.to_numpy()
    x = exits.to_numpy()
    for i in range(len(data)):
        if in_pos and x[i]:
            in_pos = 0
        elif (not in_pos) and e[i]:
            in_pos = 1
        pos[i] = in_pos
    return pd.Series(pos, index=pd.to_datetime(data["timestamp"]), dtype="int64")


def expand_grid(strategy: str, param_grid: Optional[Mapping[str, Iterable]] = None, sl_pct=0.02, tgt_pct=0.04) -> list[dict]:
    grid = dict(param_grid or DEFAULT_GRIDS.get(strategy, {}))
    keys = list(grid.keys())
    values = [_as_list(grid[k]) or [None] for k in keys]
    combos = []
    sls = _as_list(sl_pct) or [0.0]
    tgts = _as_list(tgt_pct) or [0.0]
    for prod in product(*values) if keys else [()]:
        base = {k: v for k, v in zip(keys, prod)}
        fast, slow = base.get("fast"), base.get("slow")
        if fast is not None and slow is not None and strategy in {"ema_crossover", "sma_crossover"}:
            if float(fast) >= float(slow):
                continue
        for sl in sls:
            for tgt in tgts:
                row = dict(base)
                row["sl_pct"] = float(sl or 0.0)
                row["tgt_pct"] = float(tgt or 0.0)
                combos.append(row)
    return combos


def _align_universe(frames: Mapping[str, pd.DataFrame]) -> tuple[pd.DatetimeIndex, dict[str, pd.DataFrame]]:
    cleaned = {k: _norm_ohlcv(v).set_index("timestamp") for k, v in frames.items() if v is not None and len(v)}
    if not cleaned:
        return pd.DatetimeIndex([]), {}
    calendar = pd.DatetimeIndex(sorted(set().union(*[set(df.index) for df in cleaned.values()])), name="timestamp")
    aligned = {}
    for name, df in cleaned.items():
        rebuilt = df.reindex(calendar)
        rebuilt.index.name = "timestamp"
        aligned[name] = rebuilt
    return calendar, aligned


def _metrics_from_equity(equity: pd.Series, trade_pnls: Sequence[float]) -> dict:
    eq = pd.to_numeric(equity, errors="coerce").dropna()
    rets = eq.pct_change().dropna()
    mdd = max_drawdown(eq)
    cg = cagr(eq)
    pnls = [float(x) for x in trade_pnls if np.isfinite(x)]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]
    gross_win = float(sum(wins)) if wins else 0.0
    gross_loss = float(abs(sum(losses))) if losses else 0.0
    n = len(pnls)
    return {
        "sharpe": sharpe(rets),
        "sortino": sortino(rets),
        "cagr": cg,
        "max_drawdown": mdd,
        "calmar": (cg / abs(mdd)) if mdd < 0 else 0.0,
        "win_rate": (len(wins) / n) if n else 0.0,
        "profit_factor": (gross_win / gross_loss) if gross_loss > 0 else (float("inf") if gross_win > 0 else 0.0),
        "trade_count": n,
        "end_equity": float(eq.iloc[-1]) if len(eq) else 0.0,
    }


def _simulate_numpy_symbol(
    df: pd.DataFrame,
    entries: pd.Series,
    exits: pd.Series,
    *,
    sl_pct: float,
    tgt_pct: float,
    fees: float,
    slippage: float,
    cash: float,
) -> tuple[pd.Series, list[float]]:
    """Long/flat next-bar simulation with SL/TGT on high/low. Signal on close t, fill t+1 open."""
    idx = df.index
    o = df["open"].to_numpy(dtype="float64")
    h = df["high"].to_numpy(dtype="float64")
    l = df["low"].to_numpy(dtype="float64")
    c = df["close"].to_numpy(dtype="float64")
    e = entries.reindex(idx).fillna(False).to_numpy()
    x = exits.reindex(idx).fillna(False).to_numpy()
    n = len(idx)
    equity = np.full(n, float(cash))
    pnls: list[float] = []
    position = 0.0
    entry_px = 0.0
    cash_left = float(cash)
    pending_entry = False
    pending_exit = False
    fee = float(fees or 0.0)
    slip = float(slippage or 0.0)
    sl = float(sl_pct or 0.0)
    tgt = float(tgt_pct or 0.0)

    for i in range(n):
        px_open = o[i] if np.isfinite(o[i]) else c[i]
        px_close = c[i] if np.isfinite(c[i]) else px_open
        if not np.isfinite(px_open) or px_open <= 0:
            equity[i] = cash_left + position * (px_close if np.isfinite(px_close) else 0.0)
            continue

        if pending_exit and position > 0:
            fill = px_open * (1.0 - slip)
            proceeds = position * fill
            cost = proceeds * fee
            pnl = proceeds - cost - position * entry_px
            cash_left += proceeds - cost
            pnls.append(pnl)
            position = 0.0
            entry_px = 0.0
        pending_exit = False

        if pending_entry and position == 0 and cash_left > 0:
            fill = px_open * (1.0 + slip)
            qty = cash_left / (fill * (1.0 + fee)) if fill > 0 else 0.0
            if qty > 0:
                notional = qty * fill
                cash_left -= notional * (1.0 + fee)
                position = qty
                entry_px = fill * (1.0 + fee)
        pending_entry = False

        if position > 0:
            stop_hit = sl > 0 and np.isfinite(l[i]) and l[i] <= entry_px * (1.0 - sl)
            tgt_hit = tgt > 0 and np.isfinite(h[i]) and h[i] >= entry_px * (1.0 + tgt)
            if stop_hit or tgt_hit:
                raw = entry_px * (1.0 - sl) if stop_hit else entry_px * (1.0 + tgt)
                fill = raw * (1.0 - slip)
                proceeds = position * fill
                cost = proceeds * fee
                pnl = proceeds - cost - position * entry_px
                cash_left += proceeds - cost
                pnls.append(pnl)
                position = 0.0
                entry_px = 0.0
            elif x[i]:
                pending_exit = True
        elif e[i]:
            pending_entry = True

        mark = px_close if np.isfinite(px_close) else px_open
        equity[i] = cash_left + position * mark

    if position > 0 and n:
        fill = (c[-1] if np.isfinite(c[-1]) else o[-1]) * (1.0 - slip)
        proceeds = position * fill
        cost = proceeds * fee
        pnls.append(proceeds - cost - position * entry_px)
        cash_left += proceeds - cost
        equity[-1] = cash_left

    return pd.Series(equity, index=idx), pnls


def _run_numpy_combo(
    aligned: Mapping[str, pd.DataFrame],
    calendar: pd.DatetimeIndex,
    strategy: str,
    params: Mapping[str, Any],
    cfg: SweepConfig,
) -> tuple[dict, pd.Series]:
    n_sym = max(len(aligned), 1)
    sleeve = float(cfg.init_cash) / n_sym
    curves = []
    pnls: list[float] = []
    sl = float(params.get("sl_pct", 0.0) or 0.0)
    tgt = float(params.get("tgt_pct", 0.0) or 0.0)
    strat_params = {k: v for k, v in params.items() if k not in {"sl_pct", "tgt_pct"}}
    for name, df in aligned.items():
        local = df.dropna(subset=["close"])
        if local.empty:
            continue
        signal_frame = local.reset_index()
        if "timestamp" not in signal_frame.columns:
            signal_frame = signal_frame.rename(columns={signal_frame.columns[0]: "timestamp"})
        entries, exits = generate_signals(signal_frame, strategy, strat_params)
        entries.index = local.index
        exits.index = local.index
        eq, trades = _simulate_numpy_symbol(
            local, entries, exits,
            sl_pct=sl, tgt_pct=tgt, fees=cfg.fees, slippage=cfg.slippage, cash=sleeve,
        )
        curves.append(eq.reindex(calendar).ffill().fillna(sleeve))
        pnls.extend(trades)
    if not curves:
        equity = pd.Series(float(cfg.init_cash), index=calendar)
    else:
        equity = pd.concat(curves, axis=1).sum(axis=1)
    return _metrics_from_equity(equity, pnls), equity


def _wide_field(aligned: Mapping[str, pd.DataFrame], field: str) -> pd.DataFrame:
    return pd.DataFrame({name: df[field] for name, df in aligned.items()})


def _numpy_execution_events(
    df: pd.DataFrame,
    entries: pd.Series,
    exits: pd.Series,
    *,
    sl_pct: float,
    tgt_pct: float,
    fees: float,
    slippage: float,
) -> tuple[pd.Series, pd.Series, pd.Series]:
    """Executed entry/exit bars and fill prices using the NumPy next-bar rules.

    Signal on close t fills at t+1 open. Stops and targets use the same
    fee-adjusted entry price as ``_simulate_numpy_symbol``. vectorbt then
    runs those exact events so both backends share trade bars and fills.
    """
    idx = df.index
    o = df["open"].to_numpy(dtype="float64")
    h = df["high"].to_numpy(dtype="float64")
    l = df["low"].to_numpy(dtype="float64")
    c = df["close"].to_numpy(dtype="float64")
    e = entries.reindex(idx).fillna(False).to_numpy()
    x = exits.reindex(idx).fillna(False).to_numpy()
    n = len(idx)
    ent = np.zeros(n, dtype=bool)
    ex = np.zeros(n, dtype=bool)
    px = np.where(np.isfinite(o), o, c)
    position = 0.0
    entry_px = 0.0
    pending_entry = False
    pending_exit = False
    fee = float(fees or 0.0)
    slip = float(slippage or 0.0)
    sl = float(sl_pct or 0.0)
    tgt = float(tgt_pct or 0.0)

    for i in range(n):
        px_open = o[i] if np.isfinite(o[i]) else c[i]
        if not np.isfinite(px_open) or px_open <= 0:
            continue
        if pending_exit and position > 0:
            ex[i] = True
            px[i] = px_open
            position = 0.0
            entry_px = 0.0
        pending_exit = False
        if pending_entry and position == 0:
            fill = px_open * (1.0 + slip)
            ent[i] = True
            px[i] = px_open
            position = 1.0
            entry_px = fill * (1.0 + fee)
        pending_entry = False
        if position > 0:
            stop_hit = sl > 0 and np.isfinite(l[i]) and l[i] <= entry_px * (1.0 - sl)
            tgt_hit = tgt > 0 and np.isfinite(h[i]) and h[i] >= entry_px * (1.0 + tgt)
            if stop_hit or tgt_hit:
                raw = entry_px * (1.0 - sl) if stop_hit else entry_px * (1.0 + tgt)
                ex[i] = True
                px[i] = raw
                position = 0.0
                entry_px = 0.0
            elif x[i]:
                pending_exit = True
        elif e[i]:
            pending_entry = True

    if position > 0 and n:
        ex[-1] = True
        px[-1] = c[-1] if np.isfinite(c[-1]) else o[-1]
    return (
        pd.Series(ent, index=idx),
        pd.Series(ex, index=idx),
        pd.Series(px, index=idx),
    )


def _run_vectorbt_combo(
    aligned: Mapping[str, pd.DataFrame],
    strategy: str,
    params: Mapping[str, Any],
    cfg: SweepConfig,
) -> tuple[dict, pd.Series]:
    vbt = vectorbt_module()
    if vbt is None:
        raise RuntimeError("vectorbt is not installed")
    calendar = None
    for df in aligned.values():
        calendar = df.index if calendar is None else calendar.union(df.index)
    if calendar is None:
        calendar = pd.DatetimeIndex([])
    n_sym = max(len(aligned), 1)
    sleeve = float(cfg.init_cash) / n_sym
    sl = float(params.get("sl_pct", 0.0) or 0.0)
    tgt = float(params.get("tgt_pct", 0.0) or 0.0)
    strat_params = {k: v for k, v in params.items() if k not in {"sl_pct", "tgt_pct"}}
    curves = []
    pnls: list[float] = []
    for name, df in aligned.items():
        local = df.dropna(subset=["close"])
        if local.empty:
            continue
        signal_frame = local.reset_index()
        if "timestamp" not in signal_frame.columns:
            signal_frame = signal_frame.rename(columns={signal_frame.columns[0]: "timestamp"})
        entries, exits = generate_signals(signal_frame, strategy, strat_params)
        entries.index = local.index
        exits.index = local.index
        exec_entries, exec_exits, price = _numpy_execution_events(
            local, entries, exits,
            sl_pct=sl, tgt_pct=tgt, fees=cfg.fees, slippage=cfg.slippage,
        )
        # from_signals drops a trade when entry and exit land on the same bar
        # (same-bar SL/TP, or a last-bar entry that is force-closed). Split those
        # round trips onto a one-nanosecond exit leg, then collapse equity back.
        exp_index = []
        exp_close = []
        exp_open = []
        exp_high = []
        exp_low = []
        exp_entries = []
        exp_exits = []
        exp_price = []
        for ts in local.index:
            same_bar = bool(exec_entries.loc[ts]) and bool(exec_exits.loc[ts])
            exp_index.append(ts)
            exp_close.append(float(local.loc[ts, "close"]))
            exp_open.append(float(local.loc[ts, "open"]))
            exp_high.append(float(local.loc[ts, "high"]))
            exp_low.append(float(local.loc[ts, "low"]))
            exp_entries.append(bool(exec_entries.loc[ts]))
            exp_exits.append(bool(exec_exits.loc[ts]) and not same_bar)
            if bool(exec_entries.loc[ts]):
                exp_price.append(float(local.loc[ts, "open"]) if np.isfinite(local.loc[ts, "open"]) else float(local.loc[ts, "close"]))
            else:
                exp_price.append(float(price.loc[ts]))
            if same_bar:
                exp_index.append(ts + pd.Timedelta(nanoseconds=1))
                exp_close.append(float(local.loc[ts, "close"]))
                exp_open.append(float(local.loc[ts, "open"]))
                exp_high.append(float(local.loc[ts, "high"]))
                exp_low.append(float(local.loc[ts, "low"]))
                exp_entries.append(False)
                exp_exits.append(True)
                exp_price.append(float(price.loc[ts]))
        exp_index = pd.DatetimeIndex(exp_index)
        pf = vbt.Portfolio.from_signals(
            close=pd.Series(exp_close, index=exp_index),
            open=pd.Series(exp_open, index=exp_index),
            high=pd.Series(exp_high, index=exp_index),
            low=pd.Series(exp_low, index=exp_index),
            price=pd.Series(exp_price, index=exp_index),
            entries=pd.Series(exp_entries, index=exp_index),
            exits=pd.Series(exp_exits, index=exp_index),
            fees=float(cfg.fees or 0.0),
            slippage=float(cfg.slippage or 0.0),
            init_cash=sleeve,
            freq="1D",
        )
        raw_equity = pd.Series(pf.value()).astype("float64")
        collapsed = []
        for ts in local.index:
            exit_leg = ts + pd.Timedelta(nanoseconds=1)
            collapsed.append(float(raw_equity.loc[exit_leg] if exit_leg in raw_equity.index else raw_equity.loc[ts]))
        equity = pd.Series(collapsed, index=local.index)
        curves.append(equity.reindex(calendar).ffill().fillna(sleeve))
        trades = pf.trades.records_readable if hasattr(pf, "trades") else None
        if trades is not None and len(trades):
            col = "PnL" if "PnL" in trades.columns else ("pnl" if "pnl" in trades.columns else None)
            if col:
                pnls.extend(float(x) for x in trades[col].tolist() if pd.notna(x))
    if not curves:
        equity = pd.Series(float(cfg.init_cash), index=calendar)
    else:
        equity = pd.concat(curves, axis=1).sum(axis=1)
    return _metrics_from_equity(equity, pnls), equity


def _pair_event_bars(entries: pd.Series, exits: pd.Series) -> list[tuple[pd.Timestamp, pd.Timestamp]]:
    bars = []
    open_entry = None
    for ts in entries.index:
        if open_entry is None and bool(entries.loc[ts]):
            open_entry = pd.Timestamp(ts)
        if open_entry is not None and bool(exits.loc[ts]):
            bars.append((open_entry, pd.Timestamp(ts)))
            open_entry = None
    return bars


def _floor_trade_timestamp(value) -> pd.Timestamp:
    ts = pd.Timestamp(value)
    if ts.nanosecond:
        ts = ts - pd.Timedelta(nanoseconds=int(ts.nanosecond))
    return ts


def collect_sweep_trade_bars(
    data: DataLike,
    config: Optional[SweepConfig] = None,
) -> list[tuple[str, pd.Timestamp, pd.Timestamp]]:
    """Entry/exit bars for the selected backend, using the NumPy fill rules."""
    cfg = config or SweepConfig()
    strategy = str(cfg.strategy or "ema_crossover").strip().lower()
    frames = load_sweep_universe(data)
    _calendar, aligned = _align_universe(frames)
    backend = _choose_backend(cfg.backend)
    params = {
        **(cfg.param_grid or {}),
        "sl_pct": float(cfg.sl_pct[0] if isinstance(cfg.sl_pct, (list, tuple)) else (cfg.sl_pct or 0.0)),
        "tgt_pct": float(cfg.tgt_pct[0] if isinstance(cfg.tgt_pct, (list, tuple)) else (cfg.tgt_pct or 0.0)),
    }
    # param_grid values may be lists; callers of this helper pass scalars via a one-value grid.
    flat = {}
    for key, value in (cfg.param_grid or {}).items():
        flat[key] = value[0] if isinstance(value, (list, tuple)) else value
    flat["sl_pct"] = params["sl_pct"]
    flat["tgt_pct"] = params["tgt_pct"]
    sl = float(flat.get("sl_pct", 0.0) or 0.0)
    tgt = float(flat.get("tgt_pct", 0.0) or 0.0)
    strat_params = {k: v for k, v in flat.items() if k not in {"sl_pct", "tgt_pct"}}
    rows: list[tuple[str, pd.Timestamp, pd.Timestamp]] = []
    vbt = vectorbt_module() if backend == "vectorbt" else None
    n_sym = max(len(aligned), 1)
    sleeve = float(cfg.init_cash) / n_sym
    for name, df in aligned.items():
        local = df.dropna(subset=["close"])
        if local.empty:
            continue
        signal_frame = local.reset_index()
        if "timestamp" not in signal_frame.columns:
            signal_frame = signal_frame.rename(columns={signal_frame.columns[0]: "timestamp"})
        entries, exits = generate_signals(signal_frame, strategy, strat_params)
        entries.index = local.index
        exits.index = local.index
        exec_entries, exec_exits, price = _numpy_execution_events(
            local, entries, exits,
            sl_pct=sl, tgt_pct=tgt, fees=cfg.fees, slippage=cfg.slippage,
        )
        if backend != "vectorbt" or vbt is None:
            for entry_ts, exit_ts in _pair_event_bars(exec_entries, exec_exits):
                rows.append((str(name), entry_ts, exit_ts))
            continue
        # Reuse the same split-bar booking as the vectorbt sweep.
        exp_index = []
        payload = {k: [] for k in ("close", "open", "high", "low", "entries", "exits", "price")}
        for ts in local.index:
            same_bar = bool(exec_entries.loc[ts]) and bool(exec_exits.loc[ts])
            exp_index.append(ts)
            payload["close"].append(float(local.loc[ts, "close"]))
            payload["open"].append(float(local.loc[ts, "open"]))
            payload["high"].append(float(local.loc[ts, "high"]))
            payload["low"].append(float(local.loc[ts, "low"]))
            payload["entries"].append(bool(exec_entries.loc[ts]))
            payload["exits"].append(bool(exec_exits.loc[ts]) and not same_bar)
            if bool(exec_entries.loc[ts]):
                payload["price"].append(float(local.loc[ts, "open"]) if np.isfinite(local.loc[ts, "open"]) else float(local.loc[ts, "close"]))
            else:
                payload["price"].append(float(price.loc[ts]))
            if same_bar:
                exp_index.append(ts + pd.Timedelta(nanoseconds=1))
                payload["close"].append(float(local.loc[ts, "close"]))
                payload["open"].append(float(local.loc[ts, "open"]))
                payload["high"].append(float(local.loc[ts, "high"]))
                payload["low"].append(float(local.loc[ts, "low"]))
                payload["entries"].append(False)
                payload["exits"].append(True)
                payload["price"].append(float(price.loc[ts]))
        exp_index = pd.DatetimeIndex(exp_index)
        pf = vbt.Portfolio.from_signals(
            close=pd.Series(payload["close"], index=exp_index),
            open=pd.Series(payload["open"], index=exp_index),
            high=pd.Series(payload["high"], index=exp_index),
            low=pd.Series(payload["low"], index=exp_index),
            price=pd.Series(payload["price"], index=exp_index),
            entries=pd.Series(payload["entries"], index=exp_index),
            exits=pd.Series(payload["exits"], index=exp_index),
            fees=float(cfg.fees or 0.0),
            slippage=float(cfg.slippage or 0.0),
            init_cash=sleeve,
            freq="1D",
        )
        trades = pf.trades.records_readable
        if trades is None or not len(trades):
            continue
        for _, trade in trades.iterrows():
            rows.append((
                str(name),
                _floor_trade_timestamp(trade["Entry Timestamp"]),
                _floor_trade_timestamp(trade["Exit Timestamp"]),
            ))
    return rows


def _choose_backend(requested: Optional[str]) -> str:
    want = str(requested or "").strip().lower()
    if want in {"numpy", "numpy-vectorized", "numpy_vectorized"}:
        return "numpy-vectorized"
    if want in {"vectorbt", "vbt"}:
        return "vectorbt" if has_vectorbt() else "numpy-vectorized"
    return "vectorbt" if has_vectorbt() else "numpy-vectorized"


def _heatmap(leaderboard: pd.DataFrame, cfg: SweepConfig, strategy: str) -> pd.DataFrame:
    if leaderboard is None or leaderboard.empty:
        return pd.DataFrame()
    metric = cfg.rank_by if cfg.rank_by in leaderboard.columns else "sharpe"
    skip = set(LEADERBOARD_METRICS) | {"backend", "strategy", "end_equity", "rank"}
    param_cols = [c for c in leaderboard.columns if c not in skip]
    x = cfg.heatmap_x if cfg.heatmap_x in param_cols else (param_cols[0] if param_cols else None)
    y = cfg.heatmap_y if cfg.heatmap_y in param_cols else (param_cols[1] if len(param_cols) > 1 else None)
    if x is None:
        return pd.DataFrame()
    if y is None or y == x:
        series = leaderboard.groupby(x, dropna=False)[metric].mean()
        return series.to_frame(metric)
    table = leaderboard.pivot_table(index=y, columns=x, values=metric, aggfunc="mean")
    table.index.name = y
    table.columns.name = x
    return table


def run_parameter_sweep(
    data: DataLike,
    config: Optional[SweepConfig] = None,
    *,
    universe: Optional[str] = None,
    symbols: Optional[Sequence[str]] = None,
    start=None,
    end=None,
    adjusted: bool = True,
) -> SweepResult:
    cfg = config or SweepConfig()
    strategy = str(cfg.strategy or "ema_crossover").strip().lower()
    if strategy not in STRATEGY_TEMPLATES:
        raise ValueError(f"Unknown strategy template: {strategy}")
    frames = load_sweep_universe(
        data, universe=universe, symbols=symbols, start=start, end=end, adjusted=adjusted,
    )
    calendar, aligned = _align_universe(frames)
    backend = _choose_backend(cfg.backend)
    combos = expand_grid(strategy, cfg.param_grid or DEFAULT_GRIDS.get(strategy), cfg.sl_pct, cfg.tgt_pct)
    rows = []
    best_equity = None
    best_score = -np.inf
    rank_by = cfg.rank_by if cfg.rank_by in LEADERBOARD_METRICS else "sharpe"
    used_backend = backend

    for params in combos:
        metrics = None
        equity = None
        if backend == "vectorbt":
            try:
                metrics, equity = _run_vectorbt_combo(aligned, strategy, params, cfg)
                used_backend = "vectorbt"
            except Exception as exc:  # noqa: BLE001
                log.warning("vectorbt sweep failed (%s); falling back to numpy-vectorized", exc)
                backend = "numpy-vectorized"
                used_backend = "numpy-vectorized"
        if metrics is None:
            metrics, equity = _run_numpy_combo(aligned, calendar, strategy, params, cfg)
            used_backend = "numpy-vectorized"
        row = {"strategy": strategy, "backend": used_backend, **params, **metrics}
        rows.append(row)
        score = metrics.get(rank_by, float("-inf"))
        if rank_by == "max_drawdown":
            score = -abs(float(score or 0.0))  # less negative is better; invert so higher wins after sort
            # we'll sort later with ascending flag
        try:
            score_f = float(score)
        except (TypeError, ValueError):
            score_f = float("-inf")
        if np.isfinite(score_f) and score_f > best_score:
            best_score = score_f
            best_equity = equity

    leaderboard = pd.DataFrame(rows)
    if not leaderboard.empty:
        ascending = rank_by == "max_drawdown"
        # max_drawdown is negative; closer to zero is better → sort descending on the raw value
        if rank_by == "max_drawdown":
            leaderboard = leaderboard.sort_values(rank_by, ascending=False)
        else:
            leaderboard = leaderboard.sort_values(rank_by, ascending=False)
        leaderboard = leaderboard.reset_index(drop=True)
        leaderboard.insert(0, "rank", np.arange(1, len(leaderboard) + 1))
        _ = ascending  # kept for readability of the rank direction
    heatmap = _heatmap(leaderboard, cfg, strategy)
    best = {}
    if not leaderboard.empty:
        best = {k: (v.item() if hasattr(v, "item") else v) for k, v in leaderboard.iloc[0].to_dict().items()}
    return SweepResult(
        leaderboard=leaderboard,
        heatmap=heatmap,
        backend=used_backend if rows else _choose_backend(cfg.backend),
        best_params=best,
        strategy=strategy,
        config={
            "strategy": strategy,
            "param_grid": dict(cfg.param_grid or DEFAULT_GRIDS.get(strategy, {})),
            "sl_pct": cfg.sl_pct,
            "tgt_pct": cfg.tgt_pct,
            "fees": cfg.fees,
            "slippage": cfg.slippage,
            "init_cash": cfg.init_cash,
            "rank_by": rank_by,
            "backend": used_backend if rows else _choose_backend(cfg.backend),
        },
        equity=best_equity,
    )


def winner_to_portfolio_config(
    winner: Mapping[str, Any],
    base: Optional[PortfolioConfig] = None,
) -> PortfolioConfig:
    """Map a leaderboard row onto PortfolioConfig for the event-driven engine."""
    cfg = base or PortfolioConfig()
    strategy = str(winner.get("strategy") or cfg.strategy_template or "ema_crossover")
    skip = set(LEADERBOARD_METRICS) | {"backend", "strategy", "end_equity", "rank", "sl_pct", "tgt_pct"}
    params = {k: winner[k] for k in winner.keys() if k not in skip}
    cfg.signal_mode = "template"
    cfg.strategy_template = strategy
    cfg.template_params = params
    lookback = params.get("lookback") or params.get("slow") or params.get("period") or cfg.lookback
    try:
        cfg.lookback = int(lookback)
    except (TypeError, ValueError):
        pass
    cfg.rebalance = "signal"
    return cfg


def run_winner_on_portfolio(
    bars: pd.DataFrame,
    sweep: SweepResult,
    config: Optional[PortfolioConfig] = None,
) -> PortfolioResult:
    """Validate the sweep winner on the event-driven NSE portfolio engine."""
    winner = sweep.best_params or {}
    cfg = winner_to_portfolio_config(winner, config)
    return run_portfolio_backtest(bars, cfg)
