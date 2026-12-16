"""Shared "Execute on options" fields for the Strategy Builder and the Backtester.

The widgets only edit a config dict. They do not download premiums or run a backtest.
"""
from __future__ import annotations

import streamlit as st

from quantdesk.backtest.options_premium import default_options_config, normalize_options_config
from quantdesk.costs.instruments import listed_underlyings
from quantdesk.costs.trading_rules import strike_choices


def render_options_fields(prefix: str, defaults: dict | None, *, include_enable: bool) -> dict:
    """Render the options-premium controls and return a normalized config."""
    base = default_options_config()
    base.update(defaults or {})
    enabled = bool(base.get("enabled"))
    if include_enable:
        enabled = st.checkbox(
            "Execute on options",
            value=enabled,
            key=f"{prefix}_optx_enabled",
            help="Keep these rules as the signal. The Backtester fills them on expired option premiums.",
        )
    names = list(listed_underlyings())
    if base.get("symbol") and base["symbol"] not in names:
        names.append(base["symbol"])
    symbol = st.selectbox(
        "Index",
        names,
        index=names.index(base["symbol"]) if base.get("symbol") in names else 0,
        key=f"{prefix}_optx_symbol",
        help="Selects the dated lot, weekly expiry, strike step and charge row. SENSEX and BANKEX use BSE options.",
    )
    c1, c2, c3 = st.columns(3)
    min_days = c1.number_input(
        "Minimum days to expiry", min_value=0, max_value=30,
        value=int(base.get("min_days", 1)), step=1, key=f"{prefix}_optx_mindays",
        help="Nearest weekly expiry that still has at least this many calendar days left.",
    )
    strike_now = str(base.get("strike") or "ATM")
    choices = strike_choices()
    if strike_now not in choices:
        choices.append(strike_now)
    strike = c2.selectbox(
        "Strike", choices, index=choices.index(strike_now), key=f"{prefix}_optx_strike",
        help="ATM, or whole strike steps in or out of the money. Calls and puts flip ITM/OTM.",
    )
    slippage = c3.number_input(
        "Slippage (points / side)", min_value=0.0, value=float(base.get("slippage") or 0.0),
        step=0.5, key=f"{prefix}_optx_slip",
        help="Added to the option buy and subtracted from the option sell. Not the index spread.",
    )
    c4, c5, c6, c7 = st.columns(4)
    time_bars = c4.number_input(
        "Time stop (bars, 0 = off)", min_value=0, max_value=375,
        value=int(base["time_bars"]) if base.get("time_bars") not in (None, "") else 0,
        step=1, key=f"{prefix}_optx_time",
        help="Exit at that bar's close. 0 turns the time stop off. The square-off in Settings (default 15:15) still flattens the trade.",
    )
    target = c5.number_input(
        "Target %", min_value=0.0, value=float(base.get("target_pct") or 0.0) * 100.0,
        step=1.0, key=f"{prefix}_optx_tp",
    )
    stop = c6.number_input(
        "Stop %", min_value=0.0, value=float(base.get("stop_pct") or 0.0) * 100.0,
        step=1.0, key=f"{prefix}_optx_sl",
    )
    trail = c7.number_input(
        "Trail %", min_value=0.0, value=float(base.get("trail_pct") or 0.0) * 100.0,
        step=1.0, key=f"{prefix}_optx_trail",
        help="Give-back from the highest option high seen on earlier bars.",
    )
    use_signal = st.checkbox(
        "Signal exit",
        value=bool(base.get("use_signal", True)),
        key=f"{prefix}_optx_signal",
        help="Exit at the option open when the index strategy exits, if no stop or target hit first.",
    )
    max_positions = st.number_input(
        "Max open positions", min_value=1, max_value=20,
        value=int(base.get("max_positions") or 1), step=1, key=f"{prefix}_optx_pos",
        help="1 keeps a single option open. Raise it to allow the next signal to overlap.",
    )
    premium_root = st.text_input(
        "Premium parquet folder",
        value=str(base.get("premium_root") or ""),
        key=f"{prefix}_optx_root",
        help="Folder written by Sync, laid out as SYMBOL/expiry/strikeCE.parquet.",
    )
    compare = st.checkbox(
        "Compare an exit grid on the same premiums",
        value=bool(base.get("compare_grid", False)),
        key=f"{prefix}_optx_grid",
        help="Builds the premium paths once, then scores time, target/stop, trail and signal exits.",
    )
    draft = {
        "enabled": enabled,
        "symbol": symbol,
        "min_days": int(min_days),
        "strike": strike,
        "slippage": float(slippage),
        "max_positions": int(max_positions),
        "premium_root": premium_root,
        "time_bars": None if int(time_bars) == 0 else int(time_bars),
        "target_pct": float(target) / 100.0,
        "stop_pct": float(stop) / 100.0,
        "trail_pct": float(trail) / 100.0,
        "use_signal": bool(use_signal),
        "compare_grid": bool(compare),
    }
    try:
        return normalize_options_config(draft)
    except ValueError as exc:
        st.error(str(exc))
        fallback = default_options_config()
        fallback["enabled"] = enabled
        return fallback
