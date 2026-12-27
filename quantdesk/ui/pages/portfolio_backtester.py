"""Portfolio Backtester page — shared-capital universe runs on the data lake."""
from __future__ import annotations

import io
import os

import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots
import streamlit as st

from quantdesk.backtest.allocators import SIZING_MODES
from quantdesk.backtest.optional_deps import has_pypfopt, has_vectorbt
from quantdesk.backtest.portfolio import PortfolioConfig, load_universe_bars, run_portfolio_backtest
from quantdesk.backtest.vector_sweep import (
    DEFAULT_GRIDS,
    STRATEGY_TEMPLATES,
    SweepConfig,
    run_parameter_sweep,
    run_winner_on_portfolio,
    winner_to_portfolio_config,
)
from quantdesk.config import DATALAKE_DIR, DEFAULTS
from quantdesk.core import settings_repo
from quantdesk.costs.india import PRESET_LABELS
from quantdesk.data.lake.api import DataLake

SIZING_LABELS = {
    "equal_weight": "Equal weight",
    "fixed_value": "Fixed ₹ per slot",
    "atr": "ATR risk",
    "hrp": "HRP",
    "risk_parity": "Risk Parity",
    "min_vol": "Min Volatility",
}


def _equity_figure(equity: pd.Series, drawdown: pd.Series) -> go.Figure:
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.68, 0.32], vertical_spacing=0.06)
    fig.add_trace(go.Scatter(x=equity.index, y=equity.values, name="Equity", line=dict(color="#26a69a")), row=1, col=1)
    fig.add_trace(go.Scatter(x=drawdown.index, y=drawdown.values * 100.0, name="Drawdown %", fill="tozeroy",
                             line=dict(color="#ef5350")), row=2, col=1)
    fig.update_layout(template="plotly_dark", height=520, margin=dict(l=20, r=20, t=30, b=20), hovermode="x unified")
    fig.update_yaxes(title_text="Equity (₹)", row=1, col=1)
    fig.update_yaxes(title_text="Drawdown %", row=2, col=1)
    return fig


def _weight_figure(weights: pd.DataFrame) -> go.Figure:
    latest = weights.sort_values("timestamp").groupby("isin", as_index=False).tail(1)
    fig = go.Figure(go.Bar(x=latest["symbol"].astype(str), y=latest["weight"] * 100.0, marker_color="#26a69a"))
    fig.update_layout(template="plotly_dark", height=320, margin=dict(l=20, r=20, t=30, b=20),
                      yaxis_title="Weight %", xaxis_title="Symbol")
    return fig


def _heatmap_figure(heatmap: pd.DataFrame) -> go.Figure:
    fig = go.Figure(
        go.Heatmap(
            z=heatmap.to_numpy(dtype="float64"),
            x=[str(c) for c in heatmap.columns],
            y=[str(i) for i in heatmap.index],
            colorscale="Tealgrn",
            colorbar=dict(title="metric"),
        )
    )
    fig.update_layout(template="plotly_dark", height=380, margin=dict(l=20, r=20, t=30, b=20))
    return fig


def _parse_grid_text(text: str, fallback: list) -> list:
    parts = [p.strip() for p in str(text or "").split(",") if p.strip()]
    if not parts:
        return list(fallback)
    out = []
    for part in parts:
        try:
            num = float(part)
            out.append(int(num) if num.is_integer() else num)
        except ValueError:
            continue
    return out or list(fallback)


def _collect_files(folder: str) -> list[str]:
    files: list[str] = []
    if folder and os.path.isdir(folder):
        for dirpath, _dirs, names in os.walk(folder):
            for name in names:
                if name.endswith((".csv", ".parquet")):
                    files.append(os.path.join(dirpath, name))
    return files


def _universe_controls(ctx, lake, key_prefix: str):
    universes = lake.list_universes()
    source = st.radio("Universe source", ["Data Lake universe", "Parquet/CSV files"], horizontal=True, key=f"{key_prefix}_source")
    universe_name = None
    files: list[str] = []
    if source == "Data Lake universe":
        names = universes["name"].tolist() if not universes.empty else []
        if not names:
            st.info("No universes yet. Seed them on the Data Lake page, or switch to file selection.")
        else:
            universe_name = st.selectbox("Universe", names, key=f"{key_prefix}_univ")
    else:
        folder = st.text_input("Folder of Parquet/CSV files", value=ctx.default_parquet_dir, key=f"{key_prefix}_folder")
        found = _collect_files(folder)
        st.caption(f"{len(found)} file(s) found.")
        folder_key = str(folder or "")
        # Scope the Files widget to the active folder so a folder switch cannot
        # reuse a stale multiselect and leave the picker empty.
        if key_prefix == "pf":
            files = st.multiselect(
                "Files",
                found,
                default=found[: min(10, len(found))],
                key=f"pf_files::{folder_key}",
            )
        else:
            files = st.multiselect(
                "Files",
                found,
                default=found[: min(10, len(found))],
                key=f"{key_prefix}_files::{folder_key}",
            )
    return source, universe_name, files


def _render_results(result):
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

    weights = getattr(result, "allocation_weights", None)
    if weights is not None and not weights.empty:
        st.subheader("Allocation weights")
        meta = getattr(result, "allocation_meta", {}) or {}
        st.caption(
            f"Mode `{meta.get('mode', result.config.get('sizing'))}` · backend `{meta.get('backend', 'n/a')}`"
            + (f" · fallback `{meta.get('fallback')}`" if meta.get("fallback") else "")
        )
        latest_ts = weights["timestamp"].max()
        latest = weights[weights["timestamp"] == latest_ts].sort_values("weight", ascending=False)
        c1, c2 = st.columns(2)
        with c1:
            st.dataframe(latest, width="stretch")
        with c2:
            st.plotly_chart(_weight_figure(weights), width="stretch")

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


def _portfolio_tab(ctx, lake):
    source, universe_name, files = _universe_controls(ctx, lake, "pf")

    loaded = st.session_state.get("pf_loaded_sweep")
    if loaded:
        st.success(
            f"Loaded sweep winner `{loaded.get('strategy')}` "
            f"(backend `{loaded.get('backend')}`). Signal mode is set to template."
        )

    c1, c2, c3 = st.columns(3)
    capital = c1.number_input("Initial capital (₹)", min_value=10_000.0, value=float(settings_repo.get("initial_capital", DEFAULTS["initial_capital"])), step=10_000.0, key="pf_cap")
    max_pos = c2.number_input("Max concurrent positions", min_value=1, max_value=100, value=10, key="pf_maxpos")
    top_n = c3.number_input("Top N names", min_value=1, max_value=100, value=10, key="pf_topn")

    sizing_options = ["equal_weight", "fixed_value", "atr", "hrp", "risk_parity", "min_vol"]
    s1, s2, s3, s4 = st.columns(4)
    sizing = s1.selectbox(
        "Position sizing",
        sizing_options,
        format_func=lambda k: SIZING_LABELS.get(k, k),
        key="pf_sizing",
    )
    fixed_value = s2.number_input("Fixed ₹ per slot", min_value=1000.0, value=100_000.0, key="pf_fixed")
    atr_risk = s3.number_input("ATR risk % of equity", min_value=0.1, max_value=10.0, value=1.0, key="pf_atr_risk")
    alloc_lookback = s4.number_input(
        "Allocation lookback (bars)",
        min_value=10,
        max_value=252,
        value=int(float(settings_repo.get("alloc_lookback", DEFAULTS["alloc_lookback"]))),
        key="pf_alloc_lb",
        help="HRP / Risk Parity / Min Volatility use returns strictly prior to each rebalance date.",
    )

    r1, r2, r3 = st.columns(3)
    rebalance = r1.selectbox("Rebalance", ["daily", "weekly", "monthly", "signal"], index=1, key="pf_rebal")
    mode_options = ["ranking", "strategy", "pine", "template"]
    default_mode = "template" if loaded else "ranking"
    if "pf_mode" not in st.session_state:
        st.session_state["pf_mode"] = default_mode
    signal_mode = r2.selectbox("Signal mode", mode_options, key="pf_mode")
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
    strategy_template = ""
    template_params: dict = {}
    if signal_mode == "strategy":
        if strategy_code:
            st.success("Using the compiled Strategy Builder strategy from this session.")
        else:
            st.warning("Compile a strategy in Strategy Builder first, or switch to ranking mode.")
    elif signal_mode == "pine":
        pine_script = st.text_area("Pine Script indicator (first plot is the rank score)", height=160, key="pf_pine")
    elif signal_mode == "template":
        strategy_template = (loaded or {}).get("strategy") or st.selectbox("Strategy template", list(STRATEGY_TEMPLATES), key="pf_tmpl")
        template_params = dict((loaded or {}).get("params") or {})
        if template_params:
            st.json(template_params)
        else:
            st.caption("Load a winner from Fast Multi-Asset Sweep, or pick a template and run with its default lookbacks.")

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
            rebalance=rebalance if signal_mode != "template" else "signal",
            ranking_model=ranking,
            lookback=int(lookback),
            alloc_lookback=int(alloc_lookback),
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
            strategy_template=strategy_template,
            template_params=template_params,
            adjusted=adjusted,
        )
        try:
            with st.spinner("Running portfolio backtest…"):
                result = run_portfolio_backtest(bars, cfg)
            st.session_state["portfolio_result"] = result
            st.session_state["portfolio_bars"] = bars
        except Exception as exc:  # noqa: BLE001 — Pine/strategy errors must not crash the page
            st.session_state.pop("portfolio_result", None)
            st.error(f"Portfolio backtest failed: {exc}")
            return

    result = st.session_state.get("portfolio_result")
    if result is None:
        return
    _render_results(result)


def _sweep_tab(ctx, lake):
    st.markdown(
        "Vectorized parameter-grid sweep across a universe. Uses **vectorbt** when that extra "
        f"is installed (`{'available' if has_vectorbt() else 'not installed — NumPy fallback'}`)."
    )
    source, universe_name, files = _universe_controls(ctx, lake, "sw")
    strategy = st.selectbox("Strategy template", list(STRATEGY_TEMPLATES), key="sw_strategy")
    defaults = DEFAULT_GRIDS.get(strategy, {})
    grid = {}
    cols = st.columns(max(len(defaults), 1))
    for i, (key, values) in enumerate(defaults.items()):
        text = cols[i % len(cols)].text_input(
            f"{key} grid (comma-separated)",
            value=", ".join(str(v) for v in values),
            key=f"sw_grid_{strategy}_{key}",
        )
        grid[key] = _parse_grid_text(text, values)

    g1, g2, g3, g4 = st.columns(4)
    sl_pct = g1.number_input("Stop-loss fraction", min_value=0.0, max_value=0.5, value=float(settings_repo.get("sweep_sl_pct", DEFAULTS["sweep_sl_pct"])), format="%.4f", key="sw_sl")
    tgt_pct = g2.number_input("Target fraction", min_value=0.0, max_value=1.0, value=float(settings_repo.get("sweep_tgt_pct", DEFAULTS["sweep_tgt_pct"])), format="%.4f", key="sw_tgt")
    fees = g3.number_input("Fees fraction", min_value=0.0, max_value=0.02, value=float(settings_repo.get("sweep_fees", DEFAULTS["sweep_fees"])), format="%.4f", key="sw_fees")
    slippage = g4.number_input("Sweep slippage", min_value=0.0, max_value=0.02, value=float(settings_repo.get("sweep_slippage", DEFAULTS["sweep_slippage"])), format="%.4f", key="sw_slip")
    r1, r2, r3 = st.columns(3)
    rank_choices = ["sharpe", "sortino", "cagr", "calmar", "win_rate", "profit_factor"]
    saved_rank = str(settings_repo.get("sweep_rank_by", DEFAULTS["sweep_rank_by"]))
    rank_by = r1.selectbox("Rank by", rank_choices, index=rank_choices.index(saved_rank) if saved_rank in rank_choices else 0, key="sw_rank")
    init_cash = r2.number_input("Sweep cash (₹)", min_value=10_000.0, value=float(settings_repo.get("sweep_init_cash", DEFAULTS["sweep_init_cash"])), step=10_000.0, key="sw_cash")
    backend_choice = r3.selectbox("Backend", ["auto", "vectorbt", "numpy-vectorized"], key="sw_backend")
    adjusted = st.checkbox("Adjusted lake prices", value=True, key="sw_adj")
    start = st.date_input("Sweep start", value=pd.Timestamp("2018-01-01").date(), key="sw_start")
    end = st.date_input("Sweep end", value=pd.Timestamp.today().date(), key="sw_end")

    if st.button("Run Fast Multi-Asset Sweep", type="primary", key="sw_run"):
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
        cfg = SweepConfig(
            strategy=strategy,
            param_grid=grid,
            sl_pct=float(sl_pct),
            tgt_pct=float(tgt_pct),
            fees=float(fees),
            slippage=float(slippage),
            init_cash=float(init_cash),
            rank_by=rank_by,
            backend=None if backend_choice == "auto" else backend_choice,
        )
        with st.spinner("Running parameter sweep…"):
            sweep = run_parameter_sweep(bars, cfg)
        st.session_state["sweep_result"] = sweep
        st.session_state["sweep_bars"] = bars

    sweep = st.session_state.get("sweep_result")
    if sweep is None:
        return
    st.info(f"Backend that ran: **{sweep.backend}**")
    st.subheader("Ranked leaderboard")
    st.dataframe(sweep.leaderboard, width="stretch")
    if sweep.heatmap is not None and not sweep.heatmap.empty:
        st.subheader("Parameter heatmap")
        st.plotly_chart(_heatmap_figure(sweep.heatmap), width="stretch")
        st.dataframe(sweep.heatmap, width="stretch")

    if st.button("Load top config into Portfolio Backtester", key="sw_load"):
        winner = dict(sweep.best_params or {})
        skip = {"rank", "backend", "strategy", "sharpe", "sortino", "cagr", "max_drawdown", "calmar",
                "win_rate", "profit_factor", "trade_count", "end_equity", "sl_pct", "tgt_pct"}
        params = {k: winner[k] for k in winner if k not in skip}
        st.session_state["pf_loaded_sweep"] = {
            "strategy": sweep.strategy,
            "backend": sweep.backend,
            "params": params,
            "winner": winner,
        }
        st.session_state["pf_mode"] = "template"
        st.success("Top config loaded. Open the Portfolio Backtest tab and click Run Portfolio Backtest.")

    if st.button("Validate winner on event-driven engine", key="sw_validate"):
        bars = st.session_state.get("sweep_bars")
        if bars is None or getattr(bars, "empty", True):
            st.error("Run a sweep first.")
            return
        base = PortfolioConfig(
            initial_capital=float(st.session_state.get("pf_cap", 1_000_000.0) or 1_000_000.0),
            max_positions=int(st.session_state.get("pf_maxpos", 10) or 10),
            sizing=str(st.session_state.get("pf_sizing", "equal_weight")),
            alloc_lookback=int(st.session_state.get("pf_alloc_lb", 60) or 60),
            volume_participation=1.0,
            sector_cap=1.0,
            include_dp=False,
        )
        with st.spinner("Running event-driven portfolio validation…"):
            result = run_winner_on_portfolio(bars, sweep, winner_to_portfolio_config(sweep.best_params, base))
        st.session_state["portfolio_result"] = result
        st.success("Winner validated with NSE charges, lot/circuit, and liquidity filters.")
        _render_results(result)


def render(ctx):
    st.title("📚 Portfolio Backtester")
    st.markdown(
        "Run a ranking model or compiled strategy across a universe with **shared cash**, "
        "position caps, sector limits, circuit filters, volume participation, and India charges. "
        "HRP, Risk Parity, and Min Volatility sizing are available, plus a fast multi-asset sweep."
    )
    extras = []
    extras.append("vectorbt ready" if has_vectorbt() else "vectorbt extra not installed")
    extras.append("PyPortfolioOpt ready" if has_pypfopt() else "PyPortfolioOpt extra not installed")
    st.caption("Optional extras: " + " · ".join(extras) + ". Core installs keep working on NumPy/SciPy fallbacks.")

    lake_root = st.text_input("Data lake directory", value=str(DATALAKE_DIR), key="pf_lake_root")
    lake = DataLake(lake_root)

    tab_bt, tab_sw = st.tabs(["Portfolio Backtest", "Fast Multi-Asset Sweep"])
    with tab_bt:
        _portfolio_tab(ctx, lake)
    with tab_sw:
        _sweep_tab(ctx, lake)

    _ = SIZING_MODES  # imported for UI completeness / tests that inspect the page module
