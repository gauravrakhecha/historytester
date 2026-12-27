"""Portfolio Backtester page — shared-capital universe runs on the data lake."""
from __future__ import annotations

import io
import os

import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots
import streamlit as st

from quantdesk.backtest.portfolio import PortfolioConfig, load_universe_bars, run_portfolio_backtest
from quantdesk.config import DATALAKE_DIR, DEFAULTS
from quantdesk.core import settings_repo
from quantdesk.costs.india import PRESET_LABELS
from quantdesk.data.lake.api import DataLake


def _equity_figure(equity: pd.Series, drawdown: pd.Series) -> go.Figure:
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.68, 0.32], vertical_spacing=0.06)
    fig.add_trace(go.Scatter(x=equity.index, y=equity.values, name="Equity", line=dict(color="#26a69a")), row=1, col=1)
    fig.add_trace(go.Scatter(x=drawdown.index, y=drawdown.values * 100.0, name="Drawdown %", fill="tozeroy",
                             line=dict(color="#ef5350")), row=2, col=1)
    fig.update_layout(template="plotly_dark", height=520, margin=dict(l=20, r=20, t=30, b=20), hovermode="x unified")
    fig.update_yaxes(title_text="Equity (₹)", row=1, col=1)
    fig.update_yaxes(title_text="Drawdown %", row=2, col=1)
    return fig


def render(ctx):
    st.title("📚 Portfolio Backtester")
    st.markdown(
        "Run a ranking model or compiled strategy across a universe with **shared cash**, "
        "position caps, sector limits, circuit filters, volume participation, and India charges."
    )

    lake_root = st.text_input("Data lake directory", value=str(DATALAKE_DIR), key="pf_lake_root")
    lake = DataLake(lake_root)
    universes = lake.list_universes()
    source = st.radio("Universe source", ["Data Lake universe", "Parquet/CSV files"], horizontal=True, key="pf_source")

    universe_name = None
    files: list[str] = []
    if source == "Data Lake universe":
        names = universes["name"].tolist() if not universes.empty else []
        if not names:
            st.info("No universes yet. Seed them on the Data Lake page, or switch to file selection.")
        else:
            universe_name = st.selectbox("Universe", names, key="pf_univ")
    else:
        folder = st.text_input("Folder of Parquet/CSV files", value=ctx.default_parquet_dir, key="pf_folder")
        if folder and os.path.isdir(folder):
            for dirpath, _dirs, names in os.walk(folder):
                for name in names:
                    if name.endswith((".csv", ".parquet")):
                        files.append(os.path.join(dirpath, name))
            st.caption(f"{len(files)} file(s) found.")
        folder_key = str(folder or "")
        picked = st.multiselect(
            "Files",
            files,
            default=files[: min(10, len(files))],
            key=f"pf_files::{folder_key}",
        )
        files = picked

    c1, c2, c3 = st.columns(3)
    capital = c1.number_input("Initial capital (₹)", min_value=10_000.0, value=float(settings_repo.get("initial_capital", DEFAULTS["initial_capital"])), step=10_000.0, key="pf_cap")
    max_pos = c2.number_input("Max concurrent positions", min_value=1, max_value=100, value=10, key="pf_maxpos")
    top_n = c3.number_input("Top N names", min_value=1, max_value=100, value=10, key="pf_topn")

    s1, s2, s3 = st.columns(3)
    sizing = s1.selectbox("Position sizing", ["equal_weight", "fixed_value", "atr"], key="pf_sizing")
    fixed_value = s2.number_input("Fixed ₹ per slot", min_value=1000.0, value=100_000.0, key="pf_fixed")
    atr_risk = s3.number_input("ATR risk % of equity", min_value=0.1, max_value=10.0, value=1.0, key="pf_atr_risk")

    r1, r2, r3 = st.columns(3)
    rebalance = r1.selectbox("Rebalance", ["daily", "weekly", "monthly", "signal"], index=1, key="pf_rebal")
    signal_mode = r2.selectbox("Signal mode", ["ranking", "strategy", "pine"], key="pf_mode")
    ranking = r3.selectbox("Ranking model", ["momentum", "rsi", "ma_trend", "rsi_momentum"], key="pf_rank")
    lookback = st.slider("Lookback (bars)", min_value=5, max_value=120, value=20, key="pf_lb")

    e1, e2, e3 = st.columns(3)
    sector_cap = e1.slider("Sector cap (fraction of equity)", min_value=0.05, max_value=1.0, value=0.40, key="pf_sec")
    participation = e2.slider("Volume participation cap", min_value=0.01, max_value=1.0, value=0.05, key="pf_part")
    min_turnover = e3.number_input("Min daily turnover (₹)", min_value=0.0, value=0.0, step=100_000.0, key="pf_to")

    f1, f2, f3 = st.columns(3)
    circuit_pct = f1.number_input("Circuit % lock (0 = OHLC equal)", min_value=0.0, max_value=0.2, value=0.0, step=0.01, key="pf_ckt")
    slippage = f2.number_input("Slippage fraction", min_value=0.0, max_value=0.02, value=float(settings_repo.get("slippage", DEFAULTS["slippage"])), format="%.4f", key="pf_slip")
    preset_label = f3.selectbox("Broker preset", PRESET_LABELS, key="pf_preset")
    adjusted = st.checkbox("Use corporate-action-adjusted lake prices", value=True, key="pf_adj")

    strategy_code = st.session_state.get("custom_strategy_code", "")
    pine_script = ""
    if signal_mode == "strategy":
        if strategy_code:
            st.success("Using the compiled Strategy Builder strategy from this session.")
        else:
            st.warning("Compile a strategy in Strategy Builder first, or switch to ranking mode.")
    elif signal_mode == "pine":
        pine_script = st.text_area("Pine Script indicator (first plot is the rank score)", height=160, key="pf_pine")

    start = st.date_input("Start", value=pd.Timestamp("2018-01-01").date(), key="pf_start")
    end = st.date_input("End", value=pd.Timestamp.today().date(), key="pf_end")

    if st.button("Run Portfolio Backtest", type="primary", key="pf_run"):
        bars = load_universe_bars(
            lake=lake if source == "Data Lake universe" else None,
            universe=universe_name,
            files=files if source != "Data Lake universe" else None,
            start=start,
            end=end,
            adjusted=adjusted,
        )
        if bars.empty:
            st.error("No bars loaded. Ingest data into the lake or select files.")
            return
        cfg = PortfolioConfig(
            initial_capital=float(capital),
            max_positions=int(max_pos),
            sizing=sizing,
            fixed_value=float(fixed_value),
            atr_risk_pct=float(atr_risk),
            rebalance=rebalance,
            ranking_model=ranking,
            lookback=int(lookback),
            top_n=int(top_n),
            sector_cap=float(sector_cap),
            circuit_pct=float(circuit_pct),
            volume_participation=float(participation),
            min_turnover=float(min_turnover),
            slippage=float(slippage),
            preset=str(preset_label).lower(),
            signal_mode=signal_mode,
            strategy_code=strategy_code,
            pine_script=pine_script,
            adjusted=adjusted,
        )
        try:
            with st.spinner("Running portfolio backtest…"):
                result = run_portfolio_backtest(bars, cfg)
            st.session_state["portfolio_result"] = result
        except Exception as exc:  # noqa: BLE001 — Pine/strategy errors must not crash the page
            st.session_state.pop("portfolio_result", None)
            st.error(f"Portfolio backtest failed: {exc}")
            return

    result = st.session_state.get("portfolio_result")
    if result is None:
        return

    m = result.metrics
    k1, k2, k3, k4, k5, k6 = st.columns(6)
    k1.metric("CAGR %", f"{m.get('cagr_pct', 0):.2f}")
    k2.metric("Sharpe", f"{m.get('sharpe', 0):.2f}")
    k3.metric("Sortino", f"{m.get('sortino', 0):.2f}")
    k4.metric("Calmar", f"{m.get('calmar', 0):.2f}")
    k5.metric("Win Rate %", f"{m.get('win_rate_pct', 0):.1f}")
    k6.metric("Max DD %", f"{m.get('max_drawdown_pct', 0):.2f}")
    k7, k8, k9 = st.columns(3)
    k7.metric("Turnover", f"{m.get('turnover', 0):.2f}")
    k8.metric("Avg Exposure %", f"{m.get('avg_exposure_pct', 0):.1f}")
    k9.metric("Closed trades", f"{m.get('trades', 0)}")

    if result.equity is not None and len(result.equity):
        st.plotly_chart(_equity_figure(result.equity, result.drawdown), width="stretch")

    st.subheader("Monthly returns (%)")
    if result.monthly_returns is not None and not result.monthly_returns.empty:
        st.dataframe(result.monthly_returns, width="stretch")
    else:
        st.caption("Not enough history for a monthly table.")

    a, b = st.columns(2)
    with a:
        st.subheader("Per-symbol P&L")
        st.dataframe(result.symbol_attribution, width="stretch")
    with b:
        st.subheader("Per-sector P&L")
        st.dataframe(result.sector_attribution, width="stretch")

    st.subheader("Trade ledger")
    st.dataframe(result.trades, width="stretch")
    if result.trades is not None and not result.trades.empty:
        buf = io.StringIO()
        result.trades.to_csv(buf, index=False)
        st.download_button(
            "Download trade ledger CSV",
            data=buf.getvalue(),
            file_name="portfolio_trades.csv",
            mime="text/csv",
            key="pf_dl",
        )
