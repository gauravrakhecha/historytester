"""Underlying-driven index F&O backtests on real option and futures candles.

Signals and risk rules (SL / TGT / trailing SL) are evaluated on the underlying
index. Fills use real historical option or futures contract candles aligned
timestamp-for-timestamp. Modelled, synthetic, or Black-Scholes premiums are
rejected. Missing contract data skips the trade with an explicit warning.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Optional, Protocol

import numpy as np
import pandas as pd

from quantdesk.backtest.options_premium import (
    FLAT_MINUTE,
    make_signals,
    select_expiry,
    select_strike,
    signals_from_strategy,
)
from quantdesk.costs.india import compute_trade_charges
from quantdesk.costs.instruments import charge_segment_for, square_off_minute
from quantdesk.costs.reference import lot_size, normalize_symbol, strike_step
from quantdesk.data.option_premiums import PremiumStore
from quantdesk.research.ohlcv import as_ohlcv, atr

__all__ = [
    "ModelledPremiumError",
    "UnderlyingFoConfig",
    "UnderlyingFoResult",
    "reject_modelled_source",
    "run_underlying_fo_backtest",
    "signals_from_strategy",
    "make_signals",
]


class ModelledPremiumError(ValueError):
    """Raised when a caller tries to fill derivatives with modelled premiums."""


class CandleSource(Protocol):
    def read_contract(self, symbol: str, expiry, strike: int, right: str) -> Optional[pd.DataFrame]:
        ...


_MODELLED_TOKENS = (
    "black", "scholes", "blackscholes", "synthetic", "modelled", "modeled", "bsm",
)


@dataclass
class UnderlyingFoConfig:
    symbol: str = "NIFTY"
    instrument: str = "options"  # options | futures
    strike: str = "ATM"
    min_days: int = 1
    expiry_series: str = "weekly"
    sl_mode: str = "points"  # points | pct | atr
    sl_value: float = 0.0
    tgt_mode: str = "points"
    tgt_value: float = 0.0
    trail_mode: str = "points"
    trail_value: float = 0.0
    atr_period: int = 14
    dual_mode: bool = False
    derivative_stop_pct: float = 0.0
    time_bars: Optional[int] = None
    use_signal_exit: bool = True
    slippage: float = 0.0
    max_positions: int = 1
    initial_capital: float = 500_000.0
    preset: str = "zerodha"
    entry_on_next_bar: bool = True
    horizon: int = 375


@dataclass
class UnderlyingFoResult:
    trades: pd.DataFrame
    equity: pd.DataFrame
    metrics: dict
    skipped: list = field(default_factory=list)
    warnings: list = field(default_factory=list)


def reject_modelled_source(source, *, use_modelled: bool = False) -> None:
    """Refuse Black-Scholes / synthetic premium sources."""
    if use_modelled:
        raise ModelledPremiumError(
            "Modelled or synthetic option premiums are not allowed. "
            "Pass real historical contract candles."
        )
    if source is None:
        return
    name = type(source).__name__.lower()
    text = f"{name} {source!r}".lower()
    if any(token in text for token in _MODELLED_TOKENS):
        raise ModelledPremiumError(
            "Refusing modelled / synthetic / Black-Scholes premiums. "
            "Execution requires real historical contract candles."
        )
    if getattr(source, "modelled", False) or getattr(source, "synthetic", False):
        raise ModelledPremiumError(
            "Refusing a premium source marked modelled or synthetic."
        )


def run_underlying_fo_backtest(
    underlying: pd.DataFrame,
    signals: pd.DataFrame,
    *,
    config: Optional[UnderlyingFoConfig] = None,
    premium_store: Optional[PremiumStore] = None,
    futures_candles: Optional[pd.DataFrame] = None,
    futures_expiry: Optional[date] = None,
    modelled_source=None,
    use_modelled: bool = False,
) -> UnderlyingFoResult:
    """Run an underlying-driven F&O backtest on real derivative candles."""
    cfg = config or UnderlyingFoConfig()
    reject_modelled_source(modelled_source, use_modelled=use_modelled)
    reject_modelled_source(premium_store, use_modelled=False)
    name = normalize_symbol(cfg.symbol)
    under = as_ohlcv(underlying)
    if under.empty:
        raise ValueError("Underlying candles are required.")
    sig = _normalize_signals(signals)
    atr_s = atr(under, cfg.atr_period)
    instrument = str(cfg.instrument or "options").strip().lower()
    if instrument not in {"options", "futures"}:
        raise ValueError("instrument must be 'options' or 'futures'.")
    if instrument == "options" and premium_store is None:
        raise ModelledPremiumError(
            "Options execution requires a PremiumStore of real expired-contract candles."
        )
    if instrument == "futures" and (futures_candles is None or futures_candles.empty):
        raise ModelledPremiumError(
            "Futures execution requires real historical futures contract candles."
        )

    skipped: list[dict] = []
    warnings: list[str] = []
    trades: list[dict] = []
    fut = as_ohlcv(futures_candles) if instrument == "futures" else None
    flat = int(square_off_minute(name) if _has_square_off() else FLAT_MINUTE)
    active_until: list[pd.Timestamp] = []

    for rec in sig.itertuples(index=False):
        fill_pos = _locate(under.index, rec.time, cfg.entry_on_next_bar)
        if fill_pos is None:
            skipped.append(_skip(rec.time, "no_fill_bar", "No underlying bar for the fill."))
            continue
        fill_time = pd.Timestamp(under.index[fill_pos])
        if _clock_minute(fill_time) >= flat:
            skipped.append(_skip(fill_time, "after_flat", "Fill is at or after the session square-off."))
            continue
        active_until = [t for t in active_until if fill_time < t]
        if len(active_until) >= max(int(cfg.max_positions), 1):
            skipped.append(_skip(fill_time, "max_positions", "Position cap reached."))
            continue

        side = 1 if float(rec.direction) > 0 else -1
        spot_open = float(under["open"].iloc[fill_pos])
        try:
            lots = int(lot_size(name, fill_time.date(), expiry=futures_expiry or fill_time.date()))
        except (LookupError, ValueError) as exc:
            skipped.append(_skip(fill_time, "no_lot", str(exc)))
            continue

        contract_meta = {"option_type": "", "strike": None, "expiry": futures_expiry}
        if instrument == "options":
            loaded = _load_option_path(
                premium_store, name, under, fill_pos, side, cfg, lots
            )
            if loaded is None:
                reason = "missing_option_contract"
                msg = (
                    f"Real option candles missing for {name} {fill_time} "
                    f"strike offset {cfg.strike}; trade skipped."
                )
                skipped.append(_skip(fill_time, reason, msg))
                warnings.append(msg)
                continue
            deriv, contract_meta, lots = loaded
        else:
            deriv = _align_series(fut, under.index[fill_pos:])
            if deriv is None or not _has_bar(deriv, fill_time):
                msg = f"Real futures candles missing at {fill_time}; trade skipped."
                skipped.append(_skip(fill_time, "missing_futures_bar", msg))
                warnings.append(msg)
                continue
            contract_meta["expiry"] = futures_expiry

        path = _walk_trade(
            under, deriv, fill_pos, side, cfg, atr_s, rec, flat, instrument
        )
        if path is None:
            msg = f"Could not align real derivative candles through the hold for {fill_time}."
            skipped.append(_skip(fill_time, "unaligned_derivative", msg))
            warnings.append(msg)
            continue

        slip = float(cfg.slippage)
        if instrument == "options":
            buy_px = path["deriv_entry"] + slip
            sell_px = max(path["deriv_exit"] - slip, 0.0)
            buy_value = buy_px * lots
            sell_value = sell_px * lots
            segment = charge_segment_for(name, fill_time.date(), derivative="options")
        else:
            if side > 0:
                buy_px = path["deriv_entry"] + slip
                sell_px = path["deriv_exit"] - slip
            else:
                sell_px = path["deriv_entry"] - slip
                buy_px = path["deriv_exit"] + slip
            buy_value = buy_px * lots
            sell_value = sell_px * lots
            segment = charge_segment_for(name, fill_time.date(), derivative="futures")
        charges = compute_trade_charges(
            segment, buy_value, sell_value, preset=cfg.preset, trade_date=fill_time.date()
        )["total"]
        gross = sell_value - buy_value
        pnl = gross - charges
        trade = {
            "signal_time": pd.Timestamp(rec.time),
            "entry_time": fill_time,
            "exit_time": path["exit_time"],
            "symbol": name,
            "instrument": instrument,
            "direction": side,
            "option_type": contract_meta.get("option_type") or "",
            "strike": contract_meta.get("strike"),
            "expiry": contract_meta.get("expiry"),
            "lot": lots,
            "underlying_entry": path["under_entry"],
            "underlying_exit": path["under_exit"],
            "derivative_entry": path["deriv_entry"],
            "derivative_exit": path["deriv_exit"],
            "slippage": slip,
            "buy_value": buy_value,
            "sell_value": sell_value,
            "charges": charges,
            "gross": gross,
            "pnl": pnl,
            "bars_held": path["bars_held"],
            "exit_reason": path["reason"],
            "charge_segment": segment,
        }
        trades.append(trade)
        active_until.append(pd.Timestamp(path["exit_time"]))

    trade_df = pd.DataFrame(trades)
    equity = _equity_curve(trade_df, cfg.initial_capital)
    metrics = _metrics(trade_df, equity, cfg.initial_capital)
    metrics["skipped"] = len(skipped)
    metrics["warnings"] = list(warnings)
    return UnderlyingFoResult(
        trades=trade_df, equity=equity, metrics=metrics, skipped=skipped, warnings=warnings
    )


def _load_option_path(store, name, under, fill_pos, side, cfg, lots):
    fill_time = pd.Timestamp(under.index[fill_pos])
    spot = float(under["open"].iloc[fill_pos])
    try:
        expiries = store.expiries(name)
        expiry = select_expiry(
            expiries, fill_time.date(), cfg.min_days, symbol=name, series=cfg.expiry_series
        )
        step = int(strike_step(name, fill_time.date()))
        lots = int(lot_size(name, fill_time.date(), expiry=expiry))
    except (LookupError, ValueError):
        return None
    if expiry is None:
        return None
    strike = select_strike(spot, side, cfg.strike, step)
    right = "CE" if side > 0 else "PE"
    frame = store.read_contract(name, expiry, strike, right)
    if frame is None or frame.empty:
        return None
    aligned = _align_series(as_ohlcv(frame), under.index[fill_pos:])
    if aligned is None or not _has_bar(aligned, fill_time):
        return None
    return aligned, {"option_type": right, "strike": int(strike), "expiry": expiry}, lots


def _walk_trade(under, deriv, fill_pos, side, cfg, atr_s, rec, flat, instrument):
    fill_time = pd.Timestamp(under.index[fill_pos])
    under_entry = float(under["open"].iloc[fill_pos])
    if not _has_bar(deriv, fill_time):
        return None
    deriv_entry = float(deriv.loc[fill_time, "open"])
    if not np.isfinite(under_entry) or not np.isfinite(deriv_entry) or deriv_entry <= 0:
        return None
    atr_ref = float(atr_s.iloc[fill_pos - 1]) if fill_pos > 0 and np.isfinite(atr_s.iloc[fill_pos - 1]) else float("nan")
    sl_dist = _distance(cfg.sl_mode, cfg.sl_value, under_entry, atr_ref)
    tgt_dist = _distance(cfg.tgt_mode, cfg.tgt_value, under_entry, atr_ref)
    trail_dist = _distance(cfg.trail_mode, cfg.trail_value, under_entry, atr_ref)
    peak = under_entry
    trough = under_entry
    signal_exit = None
    exit_raw = getattr(rec, "exit_time", None)
    if cfg.use_signal_exit and exit_raw is not None and not pd.isna(exit_raw):
        signal_exit = pd.Timestamp(exit_raw)

    horizon = max(int(cfg.horizon), 1)
    last_pos = min(len(under) - 1, fill_pos + horizon)
    for pos in range(fill_pos, last_pos + 1):
        ts = pd.Timestamp(under.index[pos])
        if not _has_bar(deriv, ts):
            return None
        u_open = float(under["open"].iloc[pos])
        u_high = float(under["high"].iloc[pos])
        u_low = float(under["low"].iloc[pos])
        u_close = float(under["close"].iloc[pos])
        d_open = float(deriv.loc[ts, "open"])
        d_high = float(deriv.loc[ts, "high"])
        d_low = float(deriv.loc[ts, "low"])
        d_close = float(deriv.loc[ts, "close"])
        clock = _clock_minute(ts)
        held = pos - fill_pos

        # Session flat.
        if clock >= flat:
            return _exit(ts, u_close, deriv_entry, d_close, held, "flat", under_entry)

        # Dual-mode derivative hard stop on real contract prices.
        if cfg.dual_mode and cfg.derivative_stop_pct and cfg.derivative_stop_pct > 0:
            stop_px = _derivative_stop(deriv_entry, side, instrument, float(cfg.derivative_stop_pct))
            hit, px = _derivative_stop_hit(d_open, d_high, d_low, stop_px, side, instrument)
            if hit:
                return _exit(ts, u_open if pos > fill_pos else u_close, deriv_entry, px, held, "derivative_stop", under_entry)

        # Underlying SL / TGT / trail. Evaluated on the index, filled on the derivative.
        if sl_dist:
            hit, u_px = _underlying_stop_hit(u_open, u_high, u_low, under_entry, sl_dist, side, kind="sl")
            if hit:
                d_px = d_open if (pos > fill_pos and ((side > 0 and u_open <= under_entry - sl_dist) or (side < 0 and u_open >= under_entry + sl_dist))) else d_close
                return _exit(ts, u_px, deriv_entry, d_px, held, "underlying_sl", under_entry)
        if tgt_dist:
            hit, u_px = _underlying_stop_hit(u_open, u_high, u_low, under_entry, tgt_dist, side, kind="tgt")
            if hit:
                d_px = d_open if (pos > fill_pos and ((side > 0 and u_open >= under_entry + tgt_dist) or (side < 0 and u_open <= under_entry - tgt_dist))) else d_close
                return _exit(ts, u_px, deriv_entry, d_px, held, "underlying_tgt", under_entry)
        if trail_dist and held > 0:
            if side > 0:
                line = peak - trail_dist
                if u_low <= line:
                    u_px = u_open if u_open <= line else line
                    d_px = d_open if u_open <= line else d_close
                    return _exit(ts, u_px, deriv_entry, d_px, held, "underlying_trail", under_entry)
            else:
                line = trough + trail_dist
                if u_high >= line:
                    u_px = u_open if u_open >= line else line
                    d_px = d_open if u_open >= line else d_close
                    return _exit(ts, u_px, deriv_entry, d_px, held, "underlying_trail", under_entry)

        if signal_exit is not None and ts >= signal_exit and held > 0:
            return _exit(ts, u_open, deriv_entry, d_open, held, "signal", under_entry)

        if cfg.time_bars is not None and held >= int(cfg.time_bars) and held > 0:
            return _exit(ts, u_close, deriv_entry, d_close, held, "time", under_entry)

        peak = max(peak, u_high)
        trough = min(trough, u_low)

        if pos == last_pos:
            return _exit(ts, u_close, deriv_entry, d_close, held, "data", under_entry)
    return None


def _underlying_stop_hit(u_open, u_high, u_low, entry, dist, side, *, kind: str):
    if kind == "sl":
        if side > 0:
            level = entry - dist
            if u_open <= level:
                return True, u_open
            if u_low <= level:
                return True, level
        else:
            level = entry + dist
            if u_open >= level:
                return True, u_open
            if u_high >= level:
                return True, level
        return False, None
    # target
    if side > 0:
        level = entry + dist
        if u_open >= level:
            return True, u_open
        if u_high >= level:
            return True, level
    else:
        level = entry - dist
        if u_open <= level:
            return True, u_open
        if u_low <= level:
            return True, level
    return False, None


def _derivative_stop(entry, side, instrument, pct):
    # Long premium or long futures: stop is below entry. Short futures: stop is above.
    if instrument == "options" or side > 0:
        return entry * (1.0 - pct)
    return entry * (1.0 + pct)


def _derivative_stop_hit(d_open, d_high, d_low, stop_px, side, instrument):
    long_like = instrument == "options" or side > 0
    if long_like:
        if d_open <= stop_px:
            return True, d_open
        if d_low <= stop_px:
            return True, stop_px
    else:
        if d_open >= stop_px:
            return True, d_open
        if d_high >= stop_px:
            return True, stop_px
    return False, None


def _distance(mode, value, price, atr_ref) -> Optional[float]:
    value = float(value or 0.0)
    if value <= 0:
        return None
    mode = str(mode or "points").lower()
    if mode in {"pct", "percent", "%"}:
        return abs(price) * (value / 100.0 if value > 1 else value)
    if mode == "atr":
        if not np.isfinite(atr_ref) or atr_ref <= 0:
            return None
        return value * atr_ref
    return value


def _align_series(contract: pd.DataFrame, index: pd.DatetimeIndex) -> Optional[pd.DataFrame]:
    if contract is None or contract.empty:
        return None
    frame = contract.copy()
    frame.index = pd.to_datetime(frame.index).floor("min")
    frame = frame[~frame.index.duplicated(keep="last")]
    want = pd.DatetimeIndex(pd.to_datetime(index).floor("min"))
    aligned = frame.reindex(want)
    aligned.index = pd.DatetimeIndex(pd.to_datetime(index))
    return aligned


def _has_bar(frame: pd.DataFrame, ts) -> bool:
    stamp = pd.Timestamp(ts)
    if frame is None or frame.empty or stamp not in frame.index:
        # Fall back to minute-floor match.
        if frame is None or frame.empty:
            return False
        floored = pd.DatetimeIndex(frame.index).floor("min")
        hits = np.where(floored == stamp.floor("min"))[0]
        if len(hits) == 0:
            return False
        row = frame.iloc[int(hits[0])]
    else:
        row = frame.loc[stamp]
        if isinstance(row, pd.DataFrame):
            row = row.iloc[-1]
    return bool(np.isfinite(row.get("open", np.nan)) and np.isfinite(row.get("close", np.nan)))


def _normalize_signals(signals: pd.DataFrame) -> pd.DataFrame:
    frame = signals.copy()
    if "time" not in frame.columns:
        frame = frame.reset_index()
        frame = frame.rename(columns={frame.columns[0]: "time"})
    if "direction" not in frame.columns:
        raise ValueError("signals need a direction column (+1 long/call, -1 short/put).")
    frame["time"] = pd.to_datetime(frame["time"])
    frame["direction"] = pd.to_numeric(frame["direction"], errors="coerce")
    frame = frame.dropna(subset=["time", "direction"])
    frame = frame[frame["direction"] != 0]
    if "exit_time" in frame.columns:
        frame["exit_time"] = pd.to_datetime(frame["exit_time"])
    else:
        frame["exit_time"] = pd.NaT
    return frame.sort_values("time").reset_index(drop=True)


def _locate(index: pd.DatetimeIndex, when, shift_next: bool) -> Optional[int]:
    stamp = pd.Timestamp(when)
    if pd.isna(stamp):
        return None
    stamp = stamp.floor("min")
    idx = pd.DatetimeIndex(index).floor("min")
    if shift_next:
        pos = int(idx.searchsorted(stamp, side="right"))
    else:
        pos = int(idx.searchsorted(stamp, side="left"))
        if pos >= len(idx) or pd.Timestamp(idx[pos]) != stamp:
            # Allow exact match even if floor differs by seconds.
            matches = np.where(idx == stamp)[0]
            if len(matches) == 0:
                return None
            pos = int(matches[0])
    if pos < 0 or pos >= len(idx):
        return None
    return pos


def _clock_minute(ts: pd.Timestamp) -> int:
    stamp = pd.Timestamp(ts)
    return int(stamp.hour) * 60 + int(stamp.minute)


def _skip(when, reason, message) -> dict:
    return {"time": pd.Timestamp(when) if when is not None else pd.NaT, "reason": reason, "message": message}


def _exit(ts, under_px, deriv_entry, deriv_px, held, reason, under_entry) -> dict:
    return {
        "exit_time": pd.Timestamp(ts),
        "under_entry": float(under_entry),
        "under_exit": float(under_px),
        "deriv_entry": float(deriv_entry),
        "deriv_exit": float(deriv_px),
        "bars_held": int(held),
        "reason": reason,
    }


def _equity_curve(trades: pd.DataFrame, initial: float) -> pd.DataFrame:
    if trades is None or trades.empty:
        return pd.DataFrame({"time": pd.to_datetime([]), "equity": [], "drawdown": []})
    ordered = trades.sort_values(["exit_time", "entry_time"], kind="mergesort")
    pnl = ordered["pnl"].to_numpy(dtype=float)
    cash = initial + np.cumsum(pnl)
    start = pd.Timestamp(ordered["entry_time"].iloc[0])
    times = pd.to_datetime(np.r_[start.to_datetime64(), pd.to_datetime(ordered["exit_time"]).to_numpy()])
    equity = np.r_[initial, cash]
    peak = np.maximum.accumulate(equity)
    return pd.DataFrame({"time": times, "equity": equity, "drawdown": peak - equity})


def _metrics(trades: pd.DataFrame, equity: pd.DataFrame, initial: float) -> dict:
    if trades is None or trades.empty:
        return {
            "n": 0, "win_rate_pct": 0.0, "profit_factor": 0.0, "net": 0.0,
            "max_drawdown": 0.0, "ending_equity": float(initial), "return_pct": 0.0,
            "total_charges": 0.0,
        }
    pnl = trades["pnl"].to_numpy(dtype=float)
    wins = pnl[pnl > 0]
    losses = pnl[pnl < 0]
    net = float(pnl.sum())
    ending = float(equity["equity"].iloc[-1]) if len(equity) else initial
    max_dd = float(equity["drawdown"].max()) if len(equity) else 0.0
    if losses.size and losses.sum() < 0:
        pf = float(wins.sum() / -losses.sum()) if wins.size else 0.0
    else:
        pf = float("inf") if wins.size else 0.0
    return {
        "n": int(len(pnl)),
        "win_rate_pct": float(100.0 * len(wins) / len(pnl)),
        "profit_factor": pf,
        "net": net,
        "max_drawdown": max_dd,
        "ending_equity": ending,
        "return_pct": float(100.0 * (ending - initial) / initial) if initial else 0.0,
        "total_charges": float(trades["charges"].sum()),
    }


def _has_square_off() -> bool:
    try:
        square_off_minute("NIFTY")
        return True
    except Exception:  # noqa: BLE001
        return False
