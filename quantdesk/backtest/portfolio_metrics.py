"""Portfolio-level performance metrics and attribution."""
from __future__ import annotations

import math
from typing import Optional

import numpy as np
import pandas as pd


def _safe_div(n, d, default=0.0) -> float:
    try:
        if d is None or not math.isfinite(float(d)) or float(d) == 0:
            return default
        v = float(n) / float(d)
        return v if math.isfinite(v) else default
    except (TypeError, ValueError):
        return default


def max_drawdown(equity: pd.Series) -> float:
    if equity is None or len(equity) == 0:
        return 0.0
    peak = equity.cummax()
    dd = equity / peak - 1.0
    return float(dd.min()) if len(dd) else 0.0


def cagr(equity: pd.Series) -> float:
    if equity is None or len(equity) < 2:
        return 0.0
    start, end = float(equity.iloc[0]), float(equity.iloc[-1])
    if start <= 0 or end <= 0:
        return 0.0
    days = (pd.Timestamp(equity.index[-1]) - pd.Timestamp(equity.index[0])).days
    if days <= 0:
        return 0.0
    return (end / start) ** (365.25 / days) - 1.0


def sharpe(returns: pd.Series, periods: int = 252) -> float:
    r = pd.to_numeric(returns, errors="coerce").dropna()
    if len(r) < 2:
        return 0.0
    sd = float(r.std(ddof=1))
    if sd == 0 or not math.isfinite(sd):
        return 0.0
    return float(r.mean() / sd * math.sqrt(periods))


def sortino(returns: pd.Series, periods: int = 252) -> float:
    r = pd.to_numeric(returns, errors="coerce").dropna()
    if len(r) < 2:
        return 0.0
    downside = r[r < 0]
    if downside.empty:
        return 0.0
    dd = float(np.sqrt((downside ** 2).mean()))
    if dd == 0 or not math.isfinite(dd):
        return 0.0
    return float(r.mean() / dd * math.sqrt(periods))


def monthly_returns_table(equity: pd.Series) -> pd.DataFrame:
    if equity is None or equity.empty:
        return pd.DataFrame()
    s = equity.copy()
    s.index = pd.to_datetime(s.index)
    monthly = s.resample("ME").last().pct_change().dropna()
    if monthly.empty:
        return pd.DataFrame()
    frame = monthly.to_frame("ret")
    frame["Year"] = frame.index.year
    frame["Month"] = frame.index.month
    table = frame.pivot(index="Year", columns="Month", values="ret") * 100.0
    table.columns = [pd.Timestamp(year=2000, month=int(m), day=1).strftime("%b") for m in table.columns]
    year_map = {}
    for year, group in s.groupby(s.index.year):
        if len(group) < 2 or float(group.iloc[0]) == 0:
            continue
        year_map[int(year)] = (float(group.iloc[-1]) / float(group.iloc[0]) - 1.0) * 100.0
    table["Year %"] = [year_map.get(int(y), np.nan) for y in table.index]
    return table.round(2)


def summarize_portfolio(
    equity: pd.Series,
    trades: pd.DataFrame,
    exposure: pd.Series,
    turnover_notional: float,
) -> dict:
    eq = equity.dropna()
    rets = eq.pct_change().dropna()
    wins = 0
    n_trades = 0
    if trades is not None and not trades.empty and "pnl" in trades.columns:
        closed = trades[trades["side"].astype(str).str.upper() == "SELL"] if "side" in trades.columns else trades
        n_trades = int(len(closed))
        wins = int((closed["pnl"] > 0).sum()) if n_trades else 0
    avg_eq = float(eq.mean()) if len(eq) else 0.0
    mdd = max_drawdown(eq)
    cg = cagr(eq)
    return {
        "start_equity": float(eq.iloc[0]) if len(eq) else 0.0,
        "end_equity": float(eq.iloc[-1]) if len(eq) else 0.0,
        "total_return_pct": (_safe_div(eq.iloc[-1], eq.iloc[0], 1.0) - 1.0) * 100.0 if len(eq) else 0.0,
        "cagr_pct": cg * 100.0,
        "sharpe": sharpe(rets),
        "sortino": sortino(rets),
        "calmar": _safe_div(cg, abs(mdd), 0.0) if mdd < 0 else 0.0,
        "max_drawdown_pct": mdd * 100.0,
        "win_rate_pct": _safe_div(wins, n_trades, 0.0) * 100.0,
        "trades": n_trades,
        "turnover": _safe_div(turnover_notional, avg_eq, 0.0),
        "avg_exposure_pct": float(exposure.mean() * 100.0) if exposure is not None and len(exposure) else 0.0,
    }


def attribution(trades: pd.DataFrame, positions_mark: Optional[pd.DataFrame] = None) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Per-symbol and per-sector realized P&L from the trade ledger."""
    if trades is None or trades.empty:
        empty_sym = pd.DataFrame(columns=["isin", "symbol", "sector", "pnl", "trades"])
        empty_sec = pd.DataFrame(columns=["sector", "pnl", "trades"])
        return empty_sym, empty_sec
    sells = trades[trades["side"].astype(str).str.upper() == "SELL"].copy() if "side" in trades.columns else trades.copy()
    if sells.empty:
        sells = trades.copy()
    by_sym = (
        sells.groupby(["isin", "symbol", "sector"], dropna=False)
        .agg(pnl=("pnl", "sum"), trades=("pnl", "count"))
        .reset_index()
        .sort_values("pnl", ascending=False)
    )
    by_sec = (
        sells.groupby(["sector"], dropna=False)
        .agg(pnl=("pnl", "sum"), trades=("pnl", "count"))
        .reset_index()
        .sort_values("pnl", ascending=False)
    )
    return by_sym, by_sec
