"""Options-premium backtest: index or futures signals, expired-option fills.

Signals are times and a direction on the underlying. Each fill buys the call
(direction > 0) or the put (direction < 0) of the nearest weekly expiry that
still has ``min_days`` left, at a strike ``ATM`` / ``ITM±n`` / ``OTM±n`` steps
of :func:`quantdesk.costs.reference.strike_step`. The fill price is that
contract's open on the next underlying bar.

Exits are the first of: a time stop, a target percent, a stop percent, a
trailing percent, a signal, and a forced flat so the position is out by 15:15.
Slippage is points per side. Quantity is :func:`quantdesk.costs.reference.lot_size`.
Charges are :func:`quantdesk.costs.india.compute_trade_charges`. ``SENSEX`` and
``BANKEX`` select the BSE option row; the NSE indexes select ``Options``.

Premium paths are built once. Exit variants scan those arrays with NumPy, so a
grid does not re-read parquet. One position is the default; ``max_positions``
allows more.

This module does not download data and does not read credentials.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Optional, Sequence

import numpy as np
import pandas as pd

from quantdesk.costs.india import compute_trade_charges
from quantdesk.costs.reference import expiry_weekday, lot_size, normalize_symbol, strike_step
from quantdesk.data.option_premiums import PremiumStore

__all__ = [
    "FLAT_MINUTE",
    "ExitSpec",
    "PremiumPaths",
    "OptionsResult",
    "charges_segment",
    "infer_index_symbol",
    "parse_strike_offset",
    "select_strike",
    "select_expiry",
    "make_signals",
    "signals_from_strategy",
    "default_options_config",
    "normalize_options_config",
    "exit_spec_from_config",
    "default_exit_grid",
    "build_premium_paths",
    "resolve_exits",
    "simulate_paths",
    "evaluate_exit_grid",
    "run_options_backtest",
    "metrics_table",
]

FLAT_MINUTE = 15 * 60 + 15
_WEEKDAY = {
    "Monday": 0,
    "Tuesday": 1,
    "Wednesday": 2,
    "Thursday": 3,
    "Friday": 4,
}
_REASON = {1: "stop", 2: "target", 3: "trail", 4: "signal", 5: "time", 6: "flat", 7: "data"}


def charges_segment(symbol: str) -> str:
    """Charge-model segment for an option on ``symbol``.

    Reads the instrument table in Settings. With the seeded table, ``SENSEX`` and
    ``BANKEX`` are passed through so :func:`compute_trade_charges` selects BSE
    Options, and every other supported index uses the NSE ``Options`` row. A saved
    ``charge_segment`` that is not the seed value is used as written.
    """
    from quantdesk.costs.instruments import charge_segment_for
    return charge_segment_for(symbol, derivative="options")


def infer_index_symbol(label: str) -> Optional[str]:
    """Index name embedded in a dataset label, or ``None``."""
    text = str(label or "").upper()
    for name in ("BANKNIFTY", "FINNIFTY", "NIFTY", "SENSEX", "BANKEX"):
        if name in text:
            return name
    return None


def parse_strike_offset(offset) -> tuple[str, int]:
    """``("ATM"|"ITM"|"OTM", n)``.

    ``ATM`` and ``0`` are at the money. ``ITM2`` / ``ITM+2`` is two steps in the
    money. ``OTM1`` is one step out. A negative ITM or OTM count flips to the
    other side. A bare integer is OTM steps when positive and ITM steps when
    negative.
    """
    if isinstance(offset, bool):
        raise ValueError(f"Strike offset {offset!r} is not ATM, ITM±n or OTM±n.")
    if isinstance(offset, (int, np.integer)):
        n = int(offset)
        if n == 0:
            return "ATM", 0
        return ("OTM", n) if n > 0 else ("ITM", -n)
    text = str(offset or "").strip().upper().replace(" ", "")
    if text in {"", "ATM", "0", "+0", "-0"}:
        return "ATM", 0
    sign = 1
    if text[0] in "+-" and text[1:].isdigit():
        n = int(text)
        return parse_strike_offset(n)
    kind = ""
    rest = text
    for name in ("ITM", "OTM", "ATM"):
        if text.startswith(name):
            kind = name
            rest = text[len(name):]
            break
    if not kind:
        raise ValueError(f"Strike offset {offset!r} is not ATM, ITM±n or OTM±n.")
    if rest in {"", "+", "-"}:
        n = 0 if kind == "ATM" else 1
        if rest == "-":
            n = -1 if kind != "ATM" else 0
    else:
        try:
            n = int(rest)
        except ValueError as exc:
            raise ValueError(f"Strike offset {offset!r} is not ATM, ITM±n or OTM±n.") from exc
    if kind == "ATM" or n == 0:
        return "ATM", 0
    if n < 0:
        kind = "OTM" if kind == "ITM" else "ITM"
        n = -n
    return kind, n


def select_strike(spot: float, side: int, offset, step: int) -> int:
    """Strike for ``spot``. ``side`` > 0 is a call, ``side`` < 0 is a put.

    ATM is the nearest strike, half-steps rounding away from zero toward the
    higher strike. Calls: ITM is below ATM, OTM is above. Puts: the opposite.
    ``step`` is the index's :func:`strike_step` for that date.
    """
    step_i = int(step)
    if step_i <= 0:
        raise ValueError("strike step must be a positive number of index points.")
    kind, n = parse_strike_offset(offset)
    atm = int((float(spot) + step_i / 2.0) // step_i) * step_i
    if kind == "ATM" or n == 0:
        return int(atm)
    toward_otm = 1 if int(side) >= 0 else -1
    signed = toward_otm if kind == "OTM" else -toward_otm
    return int(atm + signed * n * step_i)


def select_expiry(expiries, on, min_days: int = 1, *, symbol: Optional[str] = None, series: str = "weekly"):
    """Nearest expiry on or after ``on`` with at least ``min_days`` calendar days left.

    When ``symbol`` is set, expiries on :func:`expiry_weekday` for that series
    are preferred. A discontinued weekly (the weekday lookup is ``None``) returns
    ``None``. Holiday-shifted expiries that actually exist in ``expiries``
    (typically the previous session) are accepted when no standard-weekday date
    is available on or after ``on``.
    """
    day = _as_date(on)
    if int(min_days) < 0:
        raise ValueError("min_days must be zero or more.")
    weekday = None
    if symbol is not None:
        weekday = expiry_weekday(symbol, day, series=series)
        if weekday is None:
            return None
    eligible: list[date] = []
    weekday_hits: list[date] = []
    target = _WEEKDAY[weekday] if weekday is not None else None
    for item in expiries or []:
        try:
            expiry = _as_date(item)
        except ValueError:
            continue
        if (expiry - day).days < int(min_days):
            continue
        eligible.append(expiry)
        if target is None or expiry.weekday() == target:
            weekday_hits.append(expiry)
    if weekday_hits:
        return min(weekday_hits)
    if not eligible:
        return None
    # Actual folders/dates win: pick the nearest upcoming expiry, including
    # holiday-shifted weekly/monthly dates that left the standard weekday.
    return min(eligible)


def make_signals(times, directions, exit_times=None) -> pd.DataFrame:
    """Signal frame with columns ``time``, ``direction`` and optional ``exit_time``."""
    frame = pd.DataFrame({
        "time": pd.to_datetime(list(times)),
        "direction": np.asarray(list(directions), dtype=float),
    })
    if exit_times is not None:
        frame["exit_time"] = pd.to_datetime(list(exit_times))
    return frame


def signals_from_strategy(code: str, underlying: pd.DataFrame) -> pd.DataFrame:
    """Entry and exit times from one compiled strategy run on ``underlying``.

    Long index trades become call signals and short trades become put signals.
    ``time`` and ``exit_time`` are the strategy's fill timestamps (already the
    next bar), so pass ``entry_on_next_bar=False`` when filling options from
    this frame. The run uses no commission; option charges are applied later.
    """
    from backtesting import Backtest

    from quantdesk.strategy.compiler import compile_strategy

    frame = _underlying_frame(underlying)
    view = frame.rename(columns={"open": "Open", "high": "High", "low": "Low", "close": "Close"})
    if "Volume" not in view.columns:
        view["Volume"] = 0.0
    cls = compile_strategy(code)
    stats = Backtest(
        view, cls, cash=1_000_000, commission=0.0, margin=1.0, finalize_trades=True,
    ).run()
    trades = stats.get("_trades")
    if trades is None or len(trades) == 0:
        return pd.DataFrame(columns=["time", "direction", "exit_time"])
    size = pd.to_numeric(trades["Size"])
    return pd.DataFrame({
        "time": pd.to_datetime(trades["EntryTime"]),
        "direction": np.where(size.to_numpy() >= 0, 1, -1),
        "exit_time": pd.to_datetime(trades["ExitTime"]),
    }).reset_index(drop=True)


@dataclass(frozen=True)
class ExitSpec:
    """One exit recipe. Percents are fractions (``0.20`` is 20 percent).

    ``time_bars`` is the number of bars after the fill bar; the exit is that
    bar's close. ``None`` means no time stop. The session flat still applies.
    A target, stop or trail of ``None`` or ``0`` is off. ``use_signal`` exits
    at the open of the signalled bar when ``exit_time`` is on the path.
    """

    name: str = "time"
    time_bars: Optional[int] = 15
    target_pct: Optional[float] = None
    stop_pct: Optional[float] = None
    trail_pct: Optional[float] = None
    use_signal: bool = False


@dataclass
class PremiumPaths:
    """Precomputed option paths. Column 0 is the fill bar. Later columns follow it."""

    entries: pd.DataFrame
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    valid: np.ndarray
    times: np.ndarray
    signal_at: np.ndarray
    skipped: dict = field(default_factory=dict)
    flat_minute: int = FLAT_MINUTE


@dataclass
class OptionsResult:
    trades: pd.DataFrame
    equity: pd.DataFrame
    metrics: dict
    spec: ExitSpec


def _option_settings() -> dict:
    try:
        from quantdesk.costs.trading_rules import option_defaults
        return option_defaults()
    except Exception:  # noqa: BLE001
        return {
            "min_days": 1,
            "strike": "ATM",
            "slippage": 0.0,
            "max_positions": 1,
            "time_bars": 15,
            "expiry_series": "weekly",
            "max_strike_steps": 3,
            "premium_data_dir": "",
        }


def default_options_config() -> dict:
    """Builder and Backtester defaults. ``enabled`` starts off.

    Numeric defaults come from Settings (trading rules). They match the old
    literals until those rules are edited.
    """
    opt = _option_settings()
    return {
        "enabled": False,
        "symbol": "NIFTY",
        "min_days": int(opt["min_days"]),
        "strike": str(opt["strike"] or "ATM"),
        "slippage": float(opt["slippage"]),
        "max_positions": int(opt["max_positions"]),
        "premium_root": str(opt.get("premium_data_dir") or ""),
        "time_bars": int(opt["time_bars"]),
        "target_pct": 0.0,
        "stop_pct": 0.0,
        "trail_pct": 0.0,
        "use_signal": True,
        "compare_grid": False,
    }


def normalize_options_config(raw: Optional[dict]) -> dict:
    """Copy ``raw`` onto :func:`default_options_config` with coerced fields."""
    cfg = default_options_config()
    if not raw:
        return cfg
    if "enabled" in raw:
        cfg["enabled"] = bool(raw.get("enabled"))
    if raw.get("symbol"):
        cfg["symbol"] = normalize_symbol(str(raw["symbol"]))
    cfg["min_days"] = max(0, int(raw.get("min_days", cfg["min_days"])))
    cfg["strike"] = str(raw.get("strike", cfg["strike"]) or "ATM").strip() or "ATM"
    parse_strike_offset(cfg["strike"])
    cfg["slippage"] = float(raw.get("slippage", cfg["slippage"]) or 0.0)
    if cfg["slippage"] < 0:
        raise ValueError("slippage is points per side and cannot be negative.")
    cfg["max_positions"] = max(1, int(raw.get("max_positions", cfg["max_positions"])))
    cfg["premium_root"] = str(raw.get("premium_root", cfg["premium_root"]) or "").strip()
    if not cfg["premium_root"]:
        cfg["premium_root"] = str(_option_settings().get("premium_data_dir") or "").strip()
    time_bars = raw.get("time_bars", cfg["time_bars"])
    cfg["time_bars"] = None if time_bars in (None, "", "none") else max(0, int(time_bars))
    for key in ("target_pct", "stop_pct", "trail_pct"):
        cfg[key] = max(0.0, float(raw.get(key, cfg[key]) or 0.0))
    cfg["use_signal"] = bool(raw.get("use_signal", cfg["use_signal"]))
    cfg["compare_grid"] = bool(raw.get("compare_grid", cfg["compare_grid"]))
    return cfg


def exit_spec_from_config(cfg: dict, *, name: str = "selected") -> ExitSpec:
    """Exit spec from a normalized config. Zero percents are turned off."""
    data = normalize_options_config(cfg)

    def _pct(value: float) -> Optional[float]:
        if value <= 0:
            return None
        return value

    return ExitSpec(
        name=name,
        time_bars=data["time_bars"],
        target_pct=_pct(data["target_pct"]),
        stop_pct=_pct(data["stop_pct"]),
        trail_pct=_pct(data["trail_pct"]),
        use_signal=bool(data["use_signal"]),
    )


def default_exit_grid() -> list[ExitSpec]:
    """A small exit grid that shares one premium-path build."""
    return [
        ExitSpec("time_15", time_bars=15),
        ExitSpec("time_30", time_bars=30),
        ExitSpec("tp20_sl10", time_bars=60, target_pct=0.20, stop_pct=0.10),
        ExitSpec("tp30_sl15", time_bars=45, target_pct=0.30, stop_pct=0.15),
        ExitSpec("trail_15", time_bars=60, trail_pct=0.15),
        ExitSpec("signal", time_bars=None, use_signal=True),
    ]


def build_premium_paths(
    symbol: str,
    underlying: pd.DataFrame,
    signals: pd.DataFrame,
    store: PremiumStore,
    *,
    min_days: int = 1,
    strike: str | int = "ATM",
    horizon: int = 375,
    entry_on_next_bar: bool = True,
    series: str | None = None,
) -> PremiumPaths:
    """Align each signal to an option path.

    ``entry_on_next_bar`` moves the fill from the signal bar to the next
    underlying bar and reads that bar's option open. Strike selection uses the
    underlying open at the fill and :func:`strike_step` on the fill date.
    Paths stop before 15:15. Missing expiries, contracts or bars are counted
    in ``skipped`` and left out of the arrays.
    """
    name = normalize_symbol(symbol)
    horizon = max(1, int(horizon))
    from quantdesk.costs.instruments import square_off_minute
    flat = int(square_off_minute(name))
    if not series:
        series = str(_option_settings().get("expiry_series") or "weekly")
    under = _underlying_frame(underlying)
    sig = _normalize_signals(signals)
    known_expiries = store.expiries(name)
    skipped: dict[str, int] = {}
    rows: list[dict] = []
    blocks: list[dict] = []
    cache: dict[tuple, Optional[dict]] = {}
    index = under.index

    def skip(reason: str) -> None:
        skipped[reason] = skipped.get(reason, 0) + 1

    for record in sig.itertuples(index=False):
        pos = _locate(index, record.time, entry_on_next_bar)
        if pos is None:
            skip("no_next_bar")
            continue
        fill_time = pd.Timestamp(index[pos])
        if _clock_minute(fill_time) >= flat:
            skip("after_flat")
            continue
        spot = float(under["open"].iloc[pos])
        if not np.isfinite(spot) or spot <= 0:
            skip("bad_spot")
            continue
        try:
            expiry = select_expiry(known_expiries, fill_time.date(), min_days, symbol=name, series=series)
        except (LookupError, ValueError):
            skip("no_expiry")
            continue
        if expiry is None:
            skip("no_expiry")
            continue
        try:
            step = int(strike_step(name, fill_time.date()))
        except (LookupError, ValueError):
            skip("no_step")
            continue
        side = 1 if float(record.direction) > 0 else -1
        chosen = select_strike(spot, side, strike, step)
        right = "CE" if side > 0 else "PE"
        arrays = _load_contract(store, cache, name, expiry, chosen, right)
        if arrays is None:
            skip("no_contract")
            continue
        window = _window(arrays, fill_time, horizon, flat)
        if window is None:
            skip("no_bar")
            continue
        signal_at = -1
        exit_raw = getattr(record, "exit_time", None)
        if exit_raw is not None and not pd.isna(exit_raw):
            exit_pos = _locate(index, exit_raw, entry_on_next_bar)
            if exit_pos is not None:
                signal_at = _offset_of(window["times"], pd.Timestamp(index[exit_pos]))
        try:
            lots = int(lot_size(name, fill_time.date(), expiry=expiry))
        except (LookupError, ValueError):
            skip("no_lot")
            continue
        rows.append({
            "signal_time": pd.Timestamp(record.time),
            "fill_time": fill_time,
            "direction": side,
            "option_type": right,
            "expiry": expiry,
            "strike": int(chosen),
            "lot": lots,
            "spot": spot,
            "step": step,
        })
        blocks.append({**window, "signal_at": signal_at})

    if not rows:
        return _empty_paths(skipped)
    width = horizon + 1
    n = len(rows)
    out = {key: np.full((n, width), np.nan) for key in ("open", "high", "low", "close")}
    valid = np.zeros((n, width), dtype=bool)
    times = np.full((n, width), np.datetime64("NaT"), dtype="datetime64[ns]")
    signal_at = np.full(n, -1, dtype=int)
    for i, block in enumerate(blocks):
        taken = len(block["open"])
        for key in ("open", "high", "low", "close"):
            out[key][i, :taken] = block[key]
        valid[i, :taken] = True
        times[i, :taken] = block["times"]
        signal_at[i] = int(block["signal_at"])
    return PremiumPaths(
        entries=pd.DataFrame(rows),
        open=out["open"],
        high=out["high"],
        low=out["low"],
        close=out["close"],
        valid=valid,
        times=times,
        signal_at=signal_at,
        skipped=skipped,
        flat_minute=flat,
    )


def resolve_exits(paths: PremiumPaths, spec: ExitSpec) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """First exit column, price and reason code for every path.

    Same-bar order: a gap through the stop or target at the open, then a
    signal at the open, then an intrabar stop or trail, then an intrabar
    target, then a time stop at the close, then the session flat. The trail
    uses the highest high of earlier bars only.
    """
    n, width = paths.close.shape
    entry = paths.open[:, 0].astype(float)
    flat = int(getattr(paths, "flat_minute", FLAT_MINUTE) or FLAT_MINUTE)
    tradable = np.zeros((n, width), dtype=bool)
    for col in range(width):
        clock = _clock_minutes(paths.times[:, col])
        tradable[:, col] = paths.valid[:, col] & (clock < flat)
    last = np.where(tradable, np.arange(width), -1).max(axis=1)
    exit_k = np.full(n, -1, dtype=int)
    exit_px = np.full(n, np.nan)
    reason = np.zeros(n, dtype=np.int8)
    alive = np.ones(n, dtype=bool)

    stop_level = entry * (1.0 - float(spec.stop_pct)) if spec.stop_pct else None
    target_level = entry * (1.0 + float(spec.target_pct)) if spec.target_pct else None
    trail = float(spec.trail_pct) if spec.trail_pct else None
    time_bars = None if spec.time_bars is None else int(spec.time_bars)
    running_peak = entry.copy()

    for k in range(width):
        if not alive.any():
            break
        here = alive & tradable[:, k]
        if not here.any():
            continue
        opened = paths.open[:, k]
        high = paths.high[:, k]
        low = paths.low[:, k]
        closed = paths.close[:, k]
        chosen = np.zeros(n, dtype=np.int8)
        price = np.full(n, np.nan)

        if stop_level is not None:
            gap = here & (opened <= stop_level)
            chosen = np.where(gap, 1, chosen)
            price = np.where(gap, opened, price)
        if target_level is not None:
            gap = here & (chosen == 0) & (opened >= target_level)
            chosen = np.where(gap, 2, chosen)
            price = np.where(gap, opened, price)
        if spec.use_signal:
            sig = here & (chosen == 0) & (paths.signal_at == k)
            chosen = np.where(sig, 4, chosen)
            price = np.where(sig, opened, price)
        if stop_level is not None:
            hit = here & (chosen == 0) & (low <= stop_level)
            chosen = np.where(hit, 1, chosen)
            price = np.where(hit, stop_level, price)
        if trail is not None and k > 0:
            line = running_peak * (1.0 - trail)
            hit = here & (chosen == 0) & (low <= line)
            trailed = np.where(opened <= line, opened, line)
            chosen = np.where(hit, 3, chosen)
            price = np.where(hit, trailed, price)
        if target_level is not None:
            hit = here & (chosen == 0) & (high >= target_level)
            chosen = np.where(hit, 2, chosen)
            price = np.where(hit, target_level, price)
        if time_bars is not None and k == time_bars:
            hit = here & (chosen == 0)
            chosen = np.where(hit, 5, chosen)
            price = np.where(hit, closed, price)
        clock = _clock_minutes(paths.times[:, k])
        session_end = here & (chosen == 0) & (k == last) & (clock >= flat - 1)
        data_end = here & (chosen == 0) & (k == last) & ~session_end
        chosen = np.where(session_end, 6, chosen)
        price = np.where(session_end, closed, price)
        chosen = np.where(data_end, 7, chosen)
        price = np.where(data_end, closed, price)

        take = here & (chosen > 0) & np.isfinite(price)
        exit_k[take] = k
        exit_px[take] = price[take]
        reason[take] = chosen[take]
        alive[take] = False
        running_peak = np.maximum(running_peak, np.where(np.isfinite(high), high, running_peak))

    return exit_k, exit_px, reason


def simulate_paths(
    symbol: str,
    paths: PremiumPaths,
    spec: ExitSpec,
    *,
    slippage: float = 0.0,
    preset: str = "zerodha",
    max_positions: int = 1,
    initial_capital: float = 500_000.0,
) -> OptionsResult:
    """Apply ``spec`` to ``paths``, then lots, slippage, charges and the position cap."""
    name = normalize_symbol(symbol)
    if paths.entries.empty:
        return _empty_result(spec, initial_capital)
    slip = float(slippage)
    if slip < 0:
        raise ValueError("slippage is points per side and cannot be negative.")
    cap = max(1, int(max_positions))
    exit_k, exit_px, reason = resolve_exits(paths, spec)
    entries = paths.entries.reset_index(drop=True)
    fill_times = pd.to_datetime(entries["fill_time"]).to_numpy()
    exit_times = paths.times[np.arange(len(entries)), np.clip(exit_k, 0, paths.times.shape[1] - 1)]
    ok = (exit_k >= 0) & np.isfinite(exit_px)
    order = [i for i in range(len(entries)) if ok[i]]
    active: list[np.datetime64] = []
    keep: list[int] = []
    for i in order:
        started = fill_times[i]
        active = [until for until in active if started < until]
        if len(active) >= cap:
            continue
        active.append(exit_times[i])
        keep.append(i)
    if not keep:
        return _empty_result(spec, initial_capital)

    idx = np.asarray(keep, dtype=int)
    entry_px = paths.open[idx, 0]
    sold_px = exit_px[idx]
    lots = entries.loc[idx, "lot"].to_numpy(dtype=float)
    buy_value = (entry_px + slip) * lots
    sell_value = np.maximum(sold_px - slip, 0.0) * lots
    trade_days = pd.to_datetime(entries.loc[idx, "fill_time"]).dt.date.to_numpy()
    charges = _charge_totals(name, buy_value, sell_value, trade_days, preset)
    gross = sell_value - buy_value
    pnl = gross - charges
    held = exit_k[idx]
    trades = pd.DataFrame({
        "signal_time": entries.loc[idx, "signal_time"].to_numpy(),
        "entry_time": entries.loc[idx, "fill_time"].to_numpy(),
        "exit_time": pd.to_datetime(exit_times[idx]),
        "symbol": name,
        "direction": entries.loc[idx, "direction"].to_numpy(),
        "option_type": entries.loc[idx, "option_type"].to_numpy(),
        "expiry": entries.loc[idx, "expiry"].to_numpy(),
        "strike": entries.loc[idx, "strike"].to_numpy(),
        "step": entries.loc[idx, "step"].to_numpy(),
        "lot": lots.astype(int),
        "spot": entries.loc[idx, "spot"].to_numpy(),
        "entry_premium": entry_px,
        "exit_premium": sold_px,
        "slippage": slip,
        "buy_value": buy_value,
        "sell_value": sell_value,
        "charges": charges,
        "gross": gross,
        "pnl": pnl,
        "points": sold_px - entry_px - 2.0 * slip,
        "bars_held": held,
        "exit_reason": [_REASON.get(int(code), "") for code in reason[idx]],
    }).reset_index(drop=True)
    equity = _equity_curve(trades, float(initial_capital))
    metrics = _metrics(trades, equity, float(initial_capital))
    metrics["spec"] = spec.name
    metrics["skipped"] = dict(paths.skipped)
    return OptionsResult(trades=trades, equity=equity, metrics=metrics, spec=spec)


def evaluate_exit_grid(
    symbol: str,
    paths: PremiumPaths,
    specs: Sequence[ExitSpec],
    *,
    slippage: float = 0.0,
    preset: str = "zerodha",
    max_positions: int = 1,
    initial_capital: float = 500_000.0,
) -> list[OptionsResult]:
    """Run each exit spec on the same paths. Parquet is not read again."""
    return [
        simulate_paths(
            symbol, paths, spec,
            slippage=slippage, preset=preset,
            max_positions=max_positions, initial_capital=initial_capital,
        )
        for spec in specs
    ]


def run_options_backtest(
    symbol: str,
    underlying: pd.DataFrame,
    signals: pd.DataFrame,
    store: PremiumStore,
    spec: Optional[ExitSpec] = None,
    *,
    min_days: int = 1,
    strike: str | int = "ATM",
    horizon: int = 375,
    entry_on_next_bar: bool = True,
    slippage: float = 0.0,
    preset: str = "zerodha",
    max_positions: int = 1,
    initial_capital: float = 500_000.0,
) -> OptionsResult:
    """Build premium paths and simulate one exit spec."""
    paths = build_premium_paths(
        symbol, underlying, signals, store,
        min_days=min_days, strike=strike, horizon=horizon,
        entry_on_next_bar=entry_on_next_bar,
    )
    return simulate_paths(
        symbol, paths, spec or ExitSpec(),
        slippage=slippage, preset=preset,
        max_positions=max_positions, initial_capital=initial_capital,
    )


def metrics_table(results: Sequence[OptionsResult]) -> pd.DataFrame:
    """One row of headline metrics per exit spec."""
    rows = []
    for result in results:
        row = {"spec": result.spec.name, **result.metrics}
        row.pop("skipped", None)
        rows.append(row)
    return pd.DataFrame(rows)


def _charge_totals(symbol: str, buy_values, sell_values, trade_days, preset: str) -> np.ndarray:
    """Per-trade totals from :func:`compute_trade_charges` (the editable India model)."""
    segment = charges_segment(symbol)
    buy_values = np.asarray(buy_values, dtype=float)
    sell_values = np.asarray(sell_values, dtype=float)
    out = np.empty(len(buy_values), dtype=float)
    for i, day in enumerate(trade_days):
        out[i] = compute_trade_charges(
            segment, float(buy_values[i]), float(sell_values[i]),
            preset=preset, trade_date=_as_date(day),
        )["total"]
    return out


def _equity_curve(trades: pd.DataFrame, initial: float) -> pd.DataFrame:
    ordered = trades.sort_values(["exit_time", "entry_time"], kind="mergesort")
    pnl = ordered["pnl"].to_numpy(dtype=float)
    cash = initial + np.cumsum(pnl)
    start = pd.Timestamp(ordered["entry_time"].iloc[0])
    times = pd.to_datetime(np.r_[start.to_datetime64(), pd.to_datetime(ordered["exit_time"]).to_numpy()])
    equity = np.r_[initial, cash]
    peak = np.maximum.accumulate(equity)
    frame = pd.DataFrame({
        "time": times,
        "equity": equity,
        "drawdown": peak - equity,
    })
    return frame


def _metrics(trades: pd.DataFrame, equity: pd.DataFrame, initial: float) -> dict:
    pnl = trades["pnl"].to_numpy(dtype=float)
    wins = pnl[pnl > 0]
    losses = pnl[pnl < 0]
    net = float(pnl.sum())
    ending = float(equity["equity"].iloc[-1]) if len(equity) else initial
    max_dd = float(equity["drawdown"].max()) if len(equity) else 0.0
    if losses.size and losses.sum() < 0:
        profit_factor = float(wins.sum() / -losses.sum()) if wins.size else 0.0
    else:
        profit_factor = float("inf") if wins.size else 0.0
    return {
        "n": int(len(pnl)),
        "win_rate_pct": float(100.0 * len(wins) / len(pnl)) if len(pnl) else 0.0,
        "profit_factor": profit_factor,
        "net": net,
        "avg_win": float(wins.mean()) if wins.size else 0.0,
        "avg_loss": float(losses.mean()) if losses.size else 0.0,
        "expectancy": float(pnl.mean()) if len(pnl) else 0.0,
        "max_drawdown": max_dd,
        "max_drawdown_pct": float(100.0 * max_dd / initial) if initial else 0.0,
        "avg_points": float(trades["points"].mean()) if len(trades) else 0.0,
        "avg_hold_bars": float(trades["bars_held"].mean()) if len(trades) else 0.0,
        "total_charges": float(trades["charges"].sum()) if len(trades) else 0.0,
        "ending_equity": ending,
        "return_pct": float(100.0 * (ending - initial) / initial) if initial else 0.0,
    }


def _empty_result(spec: ExitSpec, initial: float) -> OptionsResult:
    equity = pd.DataFrame({"time": pd.to_datetime([]), "equity": [], "drawdown": []})
    metrics = {
        "n": 0, "win_rate_pct": 0.0, "profit_factor": 0.0, "net": 0.0,
        "avg_win": 0.0, "avg_loss": 0.0, "expectancy": 0.0,
        "max_drawdown": 0.0, "max_drawdown_pct": 0.0, "avg_points": 0.0,
        "avg_hold_bars": 0.0, "total_charges": 0.0,
        "ending_equity": float(initial), "return_pct": 0.0, "spec": spec.name,
    }
    return OptionsResult(pd.DataFrame(), equity, metrics, spec)


def _empty_paths(skipped: dict) -> PremiumPaths:
    z = np.zeros((0, 1))
    return PremiumPaths(
        entries=pd.DataFrame(),
        open=z, high=z, low=z, close=z,
        valid=np.zeros((0, 1), dtype=bool),
        times=np.zeros((0, 1), dtype="datetime64[ns]"),
        signal_at=np.zeros(0, dtype=int),
        skipped=skipped,
    )


def _as_date(value) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, pd.Timestamp):
        return value.date()
    text = str(value).strip()
    return date.fromisoformat(text[:10])


def _clock_minute(ts: pd.Timestamp) -> int:
    stamp = pd.Timestamp(ts)
    return int(stamp.hour) * 60 + int(stamp.minute)


def _clock_minutes(values: np.ndarray) -> np.ndarray:
    stamped = values.astype("datetime64[m]")
    day = values.astype("datetime64[D]")
    minutes = (stamped - day) / np.timedelta64(1, "m")
    out = np.zeros(len(values), dtype=int)
    finite = ~np.isnat(values)
    out[finite] = minutes[finite].astype(int)
    return out


def _underlying_frame(df: pd.DataFrame) -> pd.DataFrame:
    frame = df.copy()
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
    lookup = {str(col).lower(): col for col in frame.columns}
    out = pd.DataFrame(index=frame.index)
    for name in ("open", "high", "low", "close"):
        if name not in lookup:
            raise ValueError(f"underlying is missing {name}.")
        out[name] = pd.to_numeric(frame[lookup[name]], errors="coerce")
    out = out[~out.index.isna()].sort_index()
    out = out[~out.index.duplicated(keep="last")]
    return out


def _normalize_signals(signals: pd.DataFrame) -> pd.DataFrame:
    frame = signals.copy()
    if "time" not in frame.columns:
        frame = frame.reset_index()
        frame = frame.rename(columns={frame.columns[0]: "time"})
    if "direction" not in frame.columns:
        for alt in ("dir", "side", "signal"):
            if alt in frame.columns:
                frame = frame.rename(columns={alt: "direction"})
                break
    if "direction" not in frame.columns:
        raise ValueError("signals need a direction column (+1 call, -1 put).")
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
    idx = index.floor("min")
    if shift_next:
        pos = int(idx.searchsorted(stamp, side="right"))
    else:
        pos = int(idx.searchsorted(stamp, side="left"))
        if pos >= len(idx) or pd.Timestamp(idx[pos]) != stamp:
            return None
    if pos < 0 or pos >= len(idx):
        return None
    return pos


def _load_contract(store, cache, symbol, expiry, strike, right):
    key = (symbol, expiry.isoformat(), int(strike), right)
    if key in cache:
        return cache[key]
    frame = store.read_contract(symbol, expiry, strike, right)
    if frame is None or frame.empty:
        cache[key] = None
        return None
    times = pd.DatetimeIndex(frame.index).floor("min").to_numpy(dtype="datetime64[ns]")
    order = np.argsort(times, kind="mergesort")
    times = times[order]
    packed = {
        "times": times,
        "open": frame["open"].to_numpy(dtype=float)[order],
        "high": frame["high"].to_numpy(dtype=float)[order],
        "low": frame["low"].to_numpy(dtype=float)[order],
        "close": frame["close"].to_numpy(dtype=float)[order],
    }
    cache[key] = packed
    return packed


def _window(arrays: dict, fill_time: pd.Timestamp, horizon: int, flat_minute: int = FLAT_MINUTE) -> Optional[dict]:
    fill = np.datetime64(pd.Timestamp(fill_time).floor("min"), "ns")
    times = arrays["times"]
    loc = int(np.searchsorted(times, fill))
    if loc >= len(times) or times[loc] != fill:
        return None
    flat = int(flat_minute)
    if _clock_minute(pd.Timestamp(fill)) >= flat:
        return None
    end = min(len(times), loc + horizon + 1)
    clock = _clock_minutes(times[loc:end])
    keep = int(np.argmax(clock >= flat)) if np.any(clock >= flat) else len(clock)
    if keep <= 0:
        return None
    sl = slice(loc, loc + keep)
    return {
        "times": times[sl],
        "open": arrays["open"][sl],
        "high": arrays["high"][sl],
        "low": arrays["low"][sl],
        "close": arrays["close"][sl],
    }


def _offset_of(times: np.ndarray, when: pd.Timestamp) -> int:
    fill = np.datetime64(pd.Timestamp(when).floor("min"), "ns")
    loc = int(np.searchsorted(times, fill))
    if loc >= len(times):
        return -1
    if times[loc] != fill:
        return -1
    return loc
