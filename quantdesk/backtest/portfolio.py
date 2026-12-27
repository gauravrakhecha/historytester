"""Shared-capital multi-symbol portfolio backtester.

Runs a ranking model or QuantDesk strategy across a universe with one cash
account, max concurrent positions, Indian circuit / volume filters, and the
existing statutory cost model. Streamlit-free.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Sequence

import numpy as np
import pandas as pd

from quantdesk.backtest.allocators import (
    ALLOCATION_MODES,
    allocate_on_date,
    canonical_sizing,
    close_panel,
)
from quantdesk.backtest.portfolio_metrics import attribution, monthly_returns_table, summarize_portfolio
from quantdesk.backtest.portfolio_signals import atr, panel_scores, pine_score_series, strategy_position_series
from quantdesk.core.logging import get_logger
from quantdesk.costs.india import compute_trade_charges
from quantdesk.data.lake.api import DataLake
from quantdesk.data.loader import load_ohlcv
from quantdesk.risk.sizing import atr_risk_qty, fixed_value_qty, percent_equity_qty

log = get_logger("backtest.portfolio")


@dataclass
class PortfolioConfig:
    initial_capital: float = 1_000_000.0
    max_positions: int = 10
    sizing: str = "equal_weight"  # equal_weight | fixed_value | atr | hrp | risk_parity | min_vol
    fixed_value: float = 100_000.0
    atr_risk_pct: float = 1.0
    atr_period: int = 14
    atr_mult: float = 2.0
    rebalance: str = "weekly"  # daily | weekly | monthly | signal
    ranking_model: str = "momentum"
    lookback: int = 20
    alloc_lookback: int = 60
    top_n: Optional[int] = None
    sector_cap: float = 0.40  # max fraction of equity in one sector
    circuit_pct: float = 0.0  # 0 => lock when OHLC all equal; else % move vs prev close
    volume_participation: float = 0.05
    min_turnover: float = 0.0
    slippage: float = 0.0002
    segment: str = "Equity Delivery"
    preset: str = "zerodha"
    include_dp: bool = True
    signal_mode: str = "ranking"  # ranking | strategy | pine | template
    strategy_code: str = ""
    pine_script: str = ""
    pine_params: dict = field(default_factory=dict)
    strategy_template: str = ""
    template_params: dict = field(default_factory=dict)
    adjusted: bool = True


@dataclass
class PortfolioResult:
    equity: pd.Series
    drawdown: pd.Series
    exposure: pd.Series
    trades: pd.DataFrame
    metrics: dict
    monthly_returns: pd.DataFrame
    symbol_attribution: pd.DataFrame
    sector_attribution: pd.DataFrame
    config: dict
    allocation_weights: pd.DataFrame = field(default_factory=pd.DataFrame)
    allocation_meta: dict = field(default_factory=dict)


def _norm_bars(df: pd.DataFrame) -> pd.DataFrame:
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
        if isinstance(out.index, pd.DatetimeIndex):
            out = out.reset_index().rename(columns={out.index.name or "index": "timestamp"})
        else:
            raise ValueError("Bars need a timestamp column.")
    out["timestamp"] = pd.to_datetime(out["timestamp"])
    for col in ("open", "high", "low", "close", "volume"):
        if col not in out.columns:
            raise ValueError(f"Bars missing {col}")
        out[col] = pd.to_numeric(out[col], errors="coerce")
    if "isin" not in out.columns:
        if "symbol" in out.columns:
            out["isin"] = out["symbol"].astype(str)
        else:
            out["isin"] = "UNKNOWN"
    if "symbol" not in out.columns:
        out["symbol"] = out["isin"].astype(str)
    if "sector" not in out.columns:
        out["sector"] = "Unknown"
    if "turnover" not in out.columns:
        out["turnover"] = out["close"] * out["volume"]
    return out.dropna(subset=["timestamp", "close"]).sort_values(["timestamp", "isin"]).reset_index(drop=True)


def load_universe_bars(
    *,
    lake: Optional[DataLake] = None,
    universe: Optional[str] = None,
    files: Optional[Sequence[str]] = None,
    start=None,
    end=None,
    adjusted: bool = True,
    timeframe: str = "1d",
) -> pd.DataFrame:
    """Load a universe from the lake, falling back to a list of Parquet/CSV files."""
    frames = []
    if lake is not None and (universe or lake.store.has_bars()):
        bars = lake.load_bars(
            universe=universe,
            timeframe=timeframe,
            start=start,
            end=end,
            adjusted=adjusted,
            include_delisted=True,
        )
        if not bars.empty:
            inst = lake.instruments(include_delisted=True)
            if not inst.empty:
                bars = bars.merge(inst[["isin", "sector", "name"]], on="isin", how="left")
            frames.append(bars)
    if not frames and files:
        for path in files:
            raw = load_ohlcv(path)
            raw["symbol"] = Path(path).stem.split("_")[0].upper()
            raw["isin"] = raw["symbol"]
            raw["sector"] = "Unknown"
            frames.append(raw)
    if not frames:
        return pd.DataFrame()
    return _norm_bars(pd.concat(frames, ignore_index=True))


def _is_circuit_lock(row, prev_close: Optional[float], circuit_pct: float) -> tuple[bool, bool]:
    o, h, l, c = float(row["open"]), float(row["high"]), float(row["low"]), float(row["close"])
    locked = o == h == l == c
    upper = locked
    lower = locked
    if circuit_pct and prev_close and prev_close > 0:
        move = c / prev_close - 1.0
        if move >= circuit_pct:
            upper = True
        if move <= -circuit_pct:
            lower = True
    return upper, lower


def _rebalance_dates(index: pd.DatetimeIndex, schedule: str) -> set:
    days = pd.DatetimeIndex(sorted(pd.to_datetime(index).unique()))
    schedule = str(schedule or "weekly").lower()
    if schedule in {"daily", "signal"}:
        return set(days)
    if schedule == "monthly":
        picked = pd.Series(days, index=days).groupby([days.year, days.month]).min()
        return set(pd.to_datetime(picked.values))
    # weekly: first session of each ISO week
    iso = days.isocalendar()
    picked = pd.Series(days, index=days).groupby([iso.year.to_numpy(), iso.week.to_numpy()]).min()
    return set(pd.to_datetime(picked.values))


def _leg_charges(segment, preset, buy_value, sell_value, trade_date, include_dp) -> float:
    ch = compute_trade_charges(
        segment,
        buy_value,
        sell_value,
        preset=preset,
        trade_date=trade_date,
        include_dp=include_dp and sell_value > 0,
    )
    return float(ch.get("total") or 0.0)


class _Book:
    def __init__(self, cash: float):
        self.cash = float(cash)
        self.positions: dict[str, dict] = {}

    def market_value(self, prices: dict[str, float]) -> float:
        mv = 0.0
        for isin, pos in self.positions.items():
            px = prices.get(isin, pos["last_price"])
            mv += pos["qty"] * px
        return mv

    def equity(self, prices: dict[str, float]) -> float:
        return self.cash + self.market_value(prices)


def run_portfolio_backtest(
    bars: pd.DataFrame,
    config: Optional[PortfolioConfig] = None,
) -> PortfolioResult:
    cfg = config or PortfolioConfig()
    cfg.sizing = canonical_sizing(cfg.sizing)
    data = _norm_bars(bars)
    if data.empty:
        empty = pd.Series(dtype="float64")
        return PortfolioResult(empty, empty, empty, pd.DataFrame(), {}, pd.DataFrame(), pd.DataFrame(), pd.DataFrame(), cfg.__dict__)

    calendar = pd.DatetimeIndex(sorted(data["timestamp"].unique()))
    by_date = {ts: grp.set_index("isin") for ts, grp in data.groupby("timestamp")}
    isins = sorted(data["isin"].astype(str).unique())
    meta = (
        data.groupby("isin")
        .agg(symbol=("symbol", "last"), sector=("sector", "last"))
        .to_dict(orient="index")
    )

    scores = None
    strategy_pos: dict[str, pd.Series] = {}
    if cfg.signal_mode == "strategy" and cfg.strategy_code:
        for isin, grp in data.groupby("isin"):
            strategy_pos[str(isin)] = strategy_position_series(grp, cfg.strategy_code)
    elif cfg.signal_mode == "template" and cfg.strategy_template:
        from quantdesk.backtest.vector_sweep import template_position_series

        for isin, grp in data.groupby("isin"):
            strategy_pos[str(isin)] = template_position_series(grp, cfg.strategy_template, cfg.template_params)
    elif cfg.signal_mode == "pine" and cfg.pine_script:
        rows = []
        for isin, grp in data.groupby("isin"):
            s = pine_score_series(grp, cfg.pine_script, cfg.pine_params)
            rows.append(pd.DataFrame({"timestamp": s.index, "isin": str(isin), "score": s.to_numpy()}))
        scores = pd.concat(rows, ignore_index=True) if rows else pd.DataFrame(columns=["timestamp", "isin", "score"])
    else:
        scores = panel_scores(data, model=cfg.ranking_model, lookback=cfg.lookback)

    score_map = {}
    if scores is not None and not scores.empty:
        scores["timestamp"] = pd.to_datetime(scores["timestamp"])
        for ts, grp in scores.groupby("timestamp"):
            score_map[pd.Timestamp(ts)] = grp.set_index("isin")["score"]

    atr_map = {}
    if cfg.sizing == "atr":
        for isin, grp in data.groupby("isin"):
            g = grp.sort_values("timestamp").set_index("timestamp")
            atr_map[str(isin)] = atr(g, period=cfg.atr_period)

    rebalance_days = _rebalance_dates(calendar, cfg.rebalance)
    top_n = int(cfg.top_n or cfg.max_positions)
    book = _Book(cfg.initial_capital)
    trades = []
    equity_pts = []
    exposure_pts = []
    prev_close: dict[str, float] = {}
    turnover_notional = 0.0
    closes = close_panel(data)
    weight_rows: list[dict] = []
    last_alloc_meta: dict = {}

    for ts in calendar:
        day = by_date[ts]
        prices = {str(i): float(day.loc[i, "close"]) for i in day.index if pd.notna(day.loc[i, "close"])}
        for isin, px in prices.items():
            if isin in book.positions:
                book.positions[isin]["last_price"] = px

        # mark first so sizing uses current equity
        eq = book.equity(prices)
        do_rebalance = ts in rebalance_days or cfg.rebalance == "signal"

        target: list[str] = []
        alloc_weights = pd.Series(dtype="float64")
        if do_rebalance:
            if cfg.signal_mode in {"strategy", "template"} and strategy_pos:
                held_or_enter = []
                for isin in isins:
                    series = strategy_pos.get(isin)
                    if series is None or ts not in series.index:
                        continue
                    if int(series.loc[ts]) == 1:
                        held_or_enter.append(isin)
                # rank strategy names by momentum as a tie-break
                sc = score_map.get(ts, pd.Series(dtype="float64"))
                held_or_enter.sort(key=lambda x: float(sc.get(x, 0.0) or 0.0), reverse=True)
                target = held_or_enter[: cfg.max_positions]
            else:
                sc = score_map.get(ts, pd.Series(dtype="float64")).dropna()
                sc = sc[sc.index.isin(day.index.astype(str))]
                ranked = sc.sort_values(ascending=False)
                target = [str(x) for x in ranked.index[:top_n]]

            if cfg.sizing in ALLOCATION_MODES and target:
                sectors = {name: (meta.get(name, {}).get("sector") or "Unknown") for name in target}
                alloc_weights, alloc_info = allocate_on_date(
                    closes,
                    ts,
                    target,
                    mode=cfg.sizing,
                    lookback=cfg.alloc_lookback,
                    sectors=sectors,
                    sector_cap=cfg.sector_cap,
                )
                last_alloc_meta = dict(alloc_info)
                for name, wt in alloc_weights.items():
                    weight_rows.append(
                        {
                            "timestamp": ts,
                            "isin": str(name),
                            "symbol": meta.get(str(name), {}).get("symbol") or str(name),
                            "weight": float(wt),
                            "mode": cfg.sizing,
                            "backend": alloc_info.get("backend"),
                        }
                    )

        # exits
        if do_rebalance:
            for isin in list(book.positions):
                if isin in target:
                    continue
                if isin not in day.index:
                    continue
                row = day.loc[isin]
                upper, lower = _is_circuit_lock(row, prev_close.get(isin), cfg.circuit_pct)
                if lower:
                    trades.append(_blocked(ts, isin, meta, "SELL", "lower_circuit"))
                    continue
                _sell(book, ts, isin, row, cfg, meta, trades)
                turnover_notional += trades[-1]["notional"] if trades and trades[-1]["side"] == "SELL" and trades[-1]["isin"] == isin else 0.0

        # entries / resize
        if do_rebalance and target:
            eq = book.equity(prices)
            sector_value: dict[str, float] = {}
            for isin, pos in book.positions.items():
                sec = meta.get(isin, {}).get("sector") or "Unknown"
                sector_value[sec] = sector_value.get(sec, 0.0) + pos["qty"] * pos["last_price"]

            slots_left = cfg.max_positions - len(book.positions)
            for isin in target:
                if isin in book.positions:
                    continue
                if slots_left <= 0:
                    break
                if isin not in day.index:
                    continue
                row = day.loc[isin]
                turnover = float(row.get("turnover") or (row["close"] * row["volume"]))
                if cfg.min_turnover and turnover < cfg.min_turnover:
                    trades.append(_blocked(ts, isin, meta, "BUY", "illiquid"))
                    continue
                upper, lower = _is_circuit_lock(row, prev_close.get(isin), cfg.circuit_pct)
                if upper:
                    trades.append(_blocked(ts, isin, meta, "BUY", "upper_circuit"))
                    continue
                sec = meta.get(isin, {}).get("sector") or "Unknown"
                if cfg.sector_cap and eq > 0 and sector_value.get(sec, 0.0) / eq >= cfg.sector_cap:
                    trades.append(_blocked(ts, isin, meta, "BUY", "sector_cap"))
                    continue
                qty = _size_qty(cfg, book, prices, isin, row, ts, atr_map, slots_left, alloc_weights)
                filled = _buy(book, ts, isin, row, qty, cfg, meta, trades)
                if filled:
                    slots_left -= 1
                    sector_value[sec] = sector_value.get(sec, 0.0) + filled["notional"]
                    turnover_notional += filled["notional"]

        eq = book.equity(prices)
        invested = book.market_value(prices)
        equity_pts.append((ts, eq))
        exposure_pts.append((ts, invested / eq if eq else 0.0))
        for isin, px in prices.items():
            prev_close[isin] = px

    equity = pd.Series({ts: v for ts, v in equity_pts}).sort_index()
    equity.index = pd.to_datetime(equity.index)
    exposure = pd.Series({ts: v for ts, v in exposure_pts}).sort_index()
    exposure.index = pd.to_datetime(exposure.index)
    peak = equity.cummax()
    drawdown = equity / peak - 1.0
    ledger = pd.DataFrame(trades)
    metrics = summarize_portfolio(equity, ledger, exposure, turnover_notional)
    monthly = monthly_returns_table(equity)
    by_sym, by_sec = attribution(ledger)
    return PortfolioResult(
        equity=equity,
        drawdown=drawdown,
        exposure=exposure,
        trades=ledger,
        metrics=metrics,
        monthly_returns=monthly,
        symbol_attribution=by_sym,
        sector_attribution=by_sec,
        config={k: (v if not isinstance(v, dict) else dict(v)) for k, v in cfg.__dict__.items()},
        allocation_weights=pd.DataFrame(weight_rows),
        allocation_meta=last_alloc_meta,
    )


def _size_qty(cfg, book, prices, isin, row, ts, atr_map, slots_left, alloc_weights=None) -> int:
    px = float(row["close"])
    eq = book.equity(prices)
    if cfg.sizing == "fixed_value":
        return int(fixed_value_qty(cfg.fixed_value, px, 1))
    if cfg.sizing == "atr":
        series = atr_map.get(isin)
        atr_val = float(series.loc[ts]) if series is not None and ts in series.index and pd.notna(series.loc[ts]) else np.nan
        if np.isfinite(atr_val) and atr_val > 0:
            return int(atr_risk_qty(eq, cfg.atr_risk_pct, atr_val, cfg.atr_mult, 1))
        return int(percent_equity_qty(eq, 100.0 / max(cfg.max_positions, 1), px, 1))
    if cfg.sizing in ALLOCATION_MODES:
        weight = 0.0
        if alloc_weights is not None and isin in alloc_weights.index:
            weight = float(alloc_weights.loc[isin] or 0.0)
        if weight <= 0:
            weight = 1.0 / max(len(alloc_weights) if alloc_weights is not None and len(alloc_weights) else cfg.max_positions, 1)
        target_value = eq * weight
        return int(percent_equity_qty(target_value, 100.0, px, 1))
    # equal weight across max slots, limited by remaining cash
    target_value = eq / max(cfg.max_positions, 1)
    return int(percent_equity_qty(target_value, 100.0, px, 1))


def _participation_cap(qty: int, volume: float, participation: float) -> int:
    if participation is None or participation <= 0:
        return qty
    cap = int(max(0, np.floor(float(volume) * float(participation))))
    return max(0, min(int(qty), cap if cap > 0 else 0))


def _buy(book, ts, isin, row, qty, cfg, meta, trades) -> Optional[dict]:
    vol = float(row["volume"] or 0.0)
    qty = _participation_cap(qty, vol, cfg.volume_participation)
    if qty <= 0:
        trades.append(_blocked(ts, isin, meta, "BUY", "volume_cap"))
        return None
    px = float(row["close"]) * (1.0 + float(cfg.slippage or 0.0))
    notional = qty * px
    charges = _leg_charges(cfg.segment, cfg.preset, notional, 0.0, pd.Timestamp(ts).date(), False)
    cost = notional + charges
    if cost > book.cash:
        # shrink to affordable whole shares
        if px <= 0:
            return None
        affordable = int(max(0, np.floor((book.cash * 0.995) / px)))
        qty = _participation_cap(affordable, vol, cfg.volume_participation)
        if qty <= 0:
            trades.append(_blocked(ts, isin, meta, "BUY", "cash"))
            return None
        notional = qty * px
        charges = _leg_charges(cfg.segment, cfg.preset, notional, 0.0, pd.Timestamp(ts).date(), False)
        cost = notional + charges
        if cost > book.cash:
            trades.append(_blocked(ts, isin, meta, "BUY", "cash"))
            return None
    book.cash -= cost
    info = meta.get(isin, {})
    book.positions[isin] = {
        "qty": qty,
        "entry_price": px,
        "entry_date": ts,
        "last_price": float(row["close"]),
        "cost_basis": cost,
        "sector": info.get("sector") or "Unknown",
        "symbol": info.get("symbol") or isin,
    }
    rec = {
        "timestamp": ts,
        "isin": isin,
        "symbol": info.get("symbol") or isin,
        "sector": info.get("sector") or "Unknown",
        "side": "BUY",
        "qty": qty,
        "price": px,
        "notional": notional,
        "charges": charges,
        "pnl": 0.0,
        "reason": "entry",
        "cash_after": book.cash,
    }
    trades.append(rec)
    return rec


def _sell(book, ts, isin, row, cfg, meta, trades) -> Optional[dict]:
    pos = book.positions.get(isin)
    if not pos:
        return None
    vol = float(row["volume"] or 0.0)
    qty = _participation_cap(int(pos["qty"]), vol, cfg.volume_participation)
    if qty <= 0:
        trades.append(_blocked(ts, isin, meta, "SELL", "volume_cap"))
        return None
    px = float(row["close"]) * (1.0 - float(cfg.slippage or 0.0))
    notional = qty * px
    charges = _leg_charges(cfg.segment, cfg.preset, 0.0, notional, pd.Timestamp(ts).date(), cfg.include_dp)
    proceeds = notional - charges
    # proportional cost basis
    frac = qty / pos["qty"]
    basis = pos["cost_basis"] * frac
    pnl = proceeds - basis
    book.cash += proceeds
    info = meta.get(isin, {})
    rec = {
        "timestamp": ts,
        "isin": isin,
        "symbol": info.get("symbol") or pos.get("symbol") or isin,
        "sector": info.get("sector") or pos.get("sector") or "Unknown",
        "side": "SELL",
        "qty": qty,
        "price": px,
        "notional": notional,
        "charges": charges,
        "pnl": pnl,
        "reason": "exit",
        "cash_after": book.cash,
    }
    trades.append(rec)
    if qty >= pos["qty"]:
        del book.positions[isin]
    else:
        pos["qty"] -= qty
        pos["cost_basis"] -= basis
    return rec


def _blocked(ts, isin, meta, side, reason) -> dict:
    info = meta.get(isin, {})
    return {
        "timestamp": ts,
        "isin": isin,
        "symbol": info.get("symbol") or isin,
        "sector": info.get("sector") or "Unknown",
        "side": side,
        "qty": 0,
        "price": np.nan,
        "notional": 0.0,
        "charges": 0.0,
        "pnl": 0.0,
        "reason": reason,
        "cash_after": np.nan,
    }
