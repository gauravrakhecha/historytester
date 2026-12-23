"""Underlying-Driven F&O Backtester — index signals, real derivative fills."""
from __future__ import annotations

import os

import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots
import streamlit as st

from quantdesk.backtest.options_premium import infer_index_symbol, make_signals, signals_from_strategy
from quantdesk.backtest.underlying_fo import (
    ModelledPremiumError,
    UnderlyingFoConfig,
    run_underlying_fo_backtest,
)
from quantdesk.core.db import get_download_history
from quantdesk.costs.instruments import listed_underlyings
from quantdesk.costs.trading_rules import option_defaults
from quantdesk.data.loader import load_ohlcv
from quantdesk.data.option_premiums import PremiumStore


def render(ctx):
    st.title("Underlying-Driven F&O Backtester")
    st.markdown(
        "Generate entries, exits, stop-loss, target, and trailing stop on the "
        "**underlying index**. Fills use **real** option or futures contract candles "
        "aligned to those timestamps. Missing contracts are skipped with a warning. "
        "Modelled or Black-Scholes premiums are rejected."
    )

    history = get_download_history()
    code = st.session_state.get("custom_strategy_code", "")
    names = list(listed_underlyings()) or ["NIFTY", "BANKNIFTY", "SENSEX"]
    symbol = st.selectbox("Index", names, key="ufo_symbol")
    instrument = st.radio("Execute on", ["options", "futures"], horizontal=True, key="ufo_inst")

    file_path = ""
    if history is not None and not history.empty:
        labels = [
            f"{row.symbol} | {row.interval} | {row.start_date} to {row.end_date}"
            for _, row in history.iterrows()
        ]
        pick = st.selectbox("Underlying dataset", range(len(labels)), format_func=lambda i: labels[i], key="ufo_file")
        file_path = history["file_path"].tolist()[pick]
    else:
        file_path = st.text_input("Underlying Parquet/CSV path", key="ufo_under_path")

    opt = option_defaults()
    premium_root = st.text_input(
        "Expired option premium folder",
        value=str(opt.get("premium_data_dir") or ""),
        key="ufo_prem_root",
        help="PremiumStore layout: SYMBOL/YYYY-MM-DD/{strike}CE.parquet",
    )
    futures_path = st.text_input("Futures contract Parquet/CSV (required for futures)", key="ufo_fut_path")

    c1, c2, c3 = st.columns(3)
    strike = c1.selectbox("Strike", ["ATM", "ITM1", "OTM1", "ITM2", "OTM2"], key="ufo_strike")
    min_days = c2.number_input("Min days to expiry", min_value=0, max_value=30, value=int(opt.get("min_days") or 1), key="ufo_mindays")
    slippage = c3.number_input("Slippage (points / side)", min_value=0.0, value=float(opt.get("slippage") or 0.0), key="ufo_slip")

    st.subheader("Underlying risk rules")
    r1, r2, r3, r4 = st.columns(4)
    sl_mode = r1.selectbox("SL mode", ["points", "pct", "atr"], key="ufo_sl_mode")
    sl_value = r2.number_input("SL value", min_value=0.0, value=50.0, key="ufo_sl")
    tgt_mode = r3.selectbox("TGT mode", ["points", "pct", "atr"], key="ufo_tgt_mode")
    tgt_value = r4.number_input("TGT value", min_value=0.0, value=80.0, key="ufo_tgt")
    t1, t2, t3, t4 = st.columns(4)
    trail_mode = t1.selectbox("Trail mode", ["points", "pct", "atr"], key="ufo_tr_mode")
    trail_value = t2.number_input("Trail value", min_value=0.0, value=0.0, key="ufo_tr")
    time_bars = t3.number_input("Time stop (bars, 0 = off)", min_value=0, max_value=375, value=0, key="ufo_time")
    dual = t4.checkbox("Dual-mode derivative hard stop", value=False, key="ufo_dual")
    deriv_stop = st.number_input(
        "Derivative hard stop % (dual-mode)", min_value=0.0, max_value=100.0, value=30.0, key="ufo_dstop"
    ) / 100.0

    signal_mode = st.radio(
        "Signal source",
        ["Compiled Strategy Builder / Pine strategy", "Manual timestamps"],
        horizontal=True,
        key="ufo_sig_mode",
    )
    manual_times = ""
    manual_dirs = ""
    if signal_mode.startswith("Compiled") and not code:
        st.warning("No strategy compiled yet. Compile one in Strategy Builder, or switch to manual timestamps.")
    if signal_mode.startswith("Manual"):
        manual_times = st.text_input("Entry timestamps (comma-separated)", key="ufo_times")
        manual_dirs = st.text_input("Directions (+1 / -1, comma-separated)", value="1", key="ufo_dirs")

    if st.button("Run underlying-driven F&O backtest", type="primary", key="ufo_run"):
        if not file_path or not os.path.isfile(file_path):
            st.error("Select a readable underlying dataset.")
            return
        try:
            underlying = load_ohlcv(file_path)
        except Exception as exc:  # noqa: BLE001
            st.error(f"Could not read underlying candles: {exc}")
            return
        inferred = infer_index_symbol(str(symbol) + " " + os.path.basename(file_path))
        run_symbol = inferred or symbol
        try:
            if signal_mode.startswith("Compiled"):
                if not code:
                    st.error("Compile a strategy first.")
                    return
                signals = signals_from_strategy(code, underlying)
            else:
                times = [t.strip() for t in manual_times.split(",") if t.strip()]
                dirs = [d.strip() for d in manual_dirs.split(",") if d.strip()]
                if len(dirs) == 1 and len(times) > 1:
                    dirs = dirs * len(times)
                signals = make_signals(times, [float(x) for x in dirs])
        except Exception as exc:  # noqa: BLE001
            st.error(f"Could not build signals: {exc}")
            return
        if signals is None or signals.empty:
            st.warning("The signal source produced no entries.")
            return

        cfg = UnderlyingFoConfig(
            symbol=run_symbol,
            instrument=instrument,
            strike=strike,
            min_days=int(min_days),
            sl_mode=sl_mode,
            sl_value=float(sl_value),
            tgt_mode=tgt_mode,
            tgt_value=float(tgt_value),
            trail_mode=trail_mode,
            trail_value=float(trail_value),
            dual_mode=bool(dual),
            derivative_stop_pct=float(deriv_stop) if dual else 0.0,
            time_bars=None if int(time_bars) <= 0 else int(time_bars),
            slippage=float(slippage),
            entry_on_next_bar=not signal_mode.startswith("Compiled"),
        )
        store = None
        futures = None
        try:
            if instrument == "options":
                if not premium_root or not os.path.isdir(premium_root):
                    st.error("Point at a folder of real expired option candles.")
                    return
                store = PremiumStore(premium_root)
            else:
                if not futures_path or not os.path.isfile(futures_path):
                    st.error("Futures execution needs a real futures candle file.")
                    return
                futures = load_ohlcv(futures_path)
            result = run_underlying_fo_backtest(
                underlying, signals, config=cfg, premium_store=store, futures_candles=futures
            )
        except ModelledPremiumError as exc:
            st.error(str(exc))
            return
        except Exception as exc:  # noqa: BLE001
            st.error(f"Backtest failed: {exc}")
            return

        for warning in result.warnings:
            st.warning(warning)
        if result.skipped:
            st.caption(f"{len(result.skipped)} signal(s) skipped.")
            st.dataframe(pd.DataFrame(result.skipped), width="stretch")
        m = result.metrics
        a, b, c, d = st.columns(4)
        a.metric("Trades", m.get("n", 0))
        b.metric("Net P&L", f"₹{m.get('net', 0):,.0f}")
        c.metric("Win rate", f"{m.get('win_rate_pct', 0):.1f}%")
        d.metric("Charges", f"₹{m.get('total_charges', 0):,.0f}")
        if result.equity is not None and not result.equity.empty:
            fig = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.68, 0.32])
            fig.add_trace(go.Scatter(x=result.equity["time"], y=result.equity["equity"], name="Equity"), row=1, col=1)
            fig.add_trace(go.Scatter(x=result.equity["time"], y=result.equity["drawdown"], name="Drawdown"), row=2, col=1)
            fig.update_layout(template="plotly_dark", height=480, margin=dict(l=20, r=20, t=30, b=20))
            st.plotly_chart(fig, width="stretch")
        if result.trades is not None and not result.trades.empty:
            st.subheader("Trade ledger")
            st.dataframe(result.trades, width="stretch")
            st.download_button(
                "Download ledger CSV",
                result.trades.to_csv(index=False).encode("utf-8"),
                file_name="underlying_fo_ledger.csv",
                mime="text/csv",
            )
        else:
            st.info("No trades filled. Check that real contract candles cover the signal timestamps.")
