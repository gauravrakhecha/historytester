"""
Backtester & Optimizer page (upstox_app.py:2380-2907).

Single-file + folder-batch modes, grid/Optuna optimisation, full metrics, year-wise table,
enriched trade log, Plotly chart, and DB persistence. Wired to the verified backend
(engine/optimizer/batch/metrics/viz). Local — no broker auth required.
"""
from __future__ import annotations

import json
import os
import re
import traceback

import numpy as np
import pandas as pd
import streamlit as st

import streamlit.components.v1 as components

from quantdesk.backtest import batch as batch_mod
from quantdesk.backtest import engine, metrics, wfo
from quantdesk.backtest.options_premium import (
    build_premium_paths,
    charges_segment,
    default_exit_grid,
    evaluate_exit_grid,
    exit_spec_from_config,
    infer_index_symbol,
    metrics_table,
    run_options_backtest,
    signals_from_strategy,
)
from quantdesk.data.option_premiums import PremiumStore, UpstoxExpiredSource, sync_premiums
from quantdesk.backtest.optimizer import PSR_OBJECTIVE
from quantdesk.costs.trading_rules import (
    OPTIMIZER_TRIALS_MAX,
    OPTIMIZER_TRIALS_MIN,
    WFO_OOS_MAX,
    WFO_OOS_MIN,
    WFO_WINDOWS_MAX,
    WFO_WINDOWS_MIN,
    clip_float,
    clip_int,
    optimizer_trials,
    quality_block_threshold,
    quality_warn_threshold,
    wfo_oos_fraction,
    wfo_windows,
)
from quantdesk.core import db, settings_repo
from quantdesk.core import reproducibility as repro
from quantdesk.core.db import get_download_history
from quantdesk.costs import india
from quantdesk.data.loader import load_indexed
from quantdesk.data.quality import validate as validate_quality
from quantdesk.strategy.models import OHLCV, classify_columns, safe_name, selectable_columns
from quantdesk.ui.options_form import render_options_fields
from quantdesk.viz import charts
from quantdesk.viz.charts import render_openalgo_backtest, render_plotly_backtest


def _openalgo_chart_height(indicators) -> int:
    if not indicators:
        return 700
    panels = {
        info["group"]
        for info in classify_columns(indicators).values()
        if info.get("placement") == "panel"
    }
    return min(1060, 700 + 120 * len(panels))

# Optimiser "maximize" choices -> backtesting.py stat keys (₹ label maps to the $ key).
# "Probabilistic Sharpe (PSR)" is a v7 Phase-C objective: Optuna maximizes PSR per trial; grid mode
# falls back to Sharpe (DSR of the winner is reported afterwards either way).
_MAXIMIZE_MAP = {
    "Return [%]": "Return [%]",
    "Sharpe Ratio": "Sharpe Ratio",
    "Probabilistic Sharpe (PSR)": PSR_OBJECTIVE,
    "Sortino Ratio": "Sortino Ratio",
    "Calmar Ratio": "Calmar Ratio",
    "Win Rate [%]": "Win Rate [%]",
    "Equity Final [₹]": "Equity Final [$]",
}


def _quality_gate(df) -> tuple[bool, dict]:
    """Run the data-quality gate (#3). Returns (ok_to_run, report). Blocks below the threshold."""
    q = validate_quality(df.reset_index() if df.index.name == "Timestamp" else df)
    score = q["quality_score"]
    block_at = quality_block_threshold()
    warn_at = quality_warn_threshold()
    if score < block_at:
        st.error(f"⛔ Data quality {score}/100 is below the block threshold ({block_at}). "
                 f"Issues: {', '.join(q['issues']) or 'n/a'}. Fix/redownload the data before backtesting.")
        return False, q
    if score < warn_at:
        st.warning(f"⚠️ Data quality {score}/100 (below {warn_at}). "
                   f"Results may be unreliable. Issues: {', '.join(q['issues']) or 'n/a'}.")
    else:
        st.caption(f"✅ Data quality: {score}/100")
    return True, q


def _render_isoos(info: dict) -> None:
    """Show the In-Sample vs Out-of-Sample comparison for an optimized run (#1)."""
    if not info or info.get("no_oos") or "is_stats" not in info:
        if info and info.get("no_oos"):
            st.info(f"✨ Optimizer best params: {info.get('best_params')} "
                    "(dataset too short for an out-of-sample split — results are in-sample).")
        return
    is_s, oos_s = info["is_stats"], info["oos_stats"]
    st.warning("⚠️ **Optimized run** — the headline metrics below are the honest **out-of-sample** "
               "result on data the optimizer never saw. Compare against in-sample to judge overfitting.")
    st.success(f"✨ Best parameters (tuned on in-sample only): {info['best_params']}")

    def _row(label, key, fmt="{:.2f}"):
        a, b = is_s.get(key), oos_s.get(key)
        deg = ""
        try:
            if a not in (None, 0) and not pd.isna(a):
                deg = f"{(float(b) - float(a)) / abs(float(a)) * 100:+.0f}%"
        except Exception:
            deg = ""
        return {"Metric": label, "In-Sample": fmt.format(float(a)) if a is not None and not pd.isna(a) else "–",
                "Out-of-Sample": fmt.format(float(b)) if b is not None and not pd.isna(b) else "–",
                "Δ (OOS vs IS)": deg}

    rows = [
        _row("Return [%]", "Return [%]"),
        _row("Sharpe Ratio", "Sharpe Ratio"),
        _row("Max Drawdown [%]", "Max. Drawdown [%]"),
        _row("Win Rate [%]", "Win Rate [%]"),
        _row("# Trades", "# Trades", "{:.0f}"),
    ]
    st.markdown("##### In-Sample vs Out-of-Sample (overfitting check)")
    st.dataframe(pd.DataFrame(rows).set_index("Metric"), width="stretch")


def _fmt_prob(p) -> str:
    return "N/A" if p is None or pd.isna(p) else f"{p * 100:.1f}%"


def _render_validation(stats, info) -> None:
    """Statistical-significance panel (#C): PSR always; DSR + parameter-stability for optimized runs."""
    meta = (info or {}).get("opt_meta")
    n_trials = (meta or {}).get("n_trials") or 1
    trial_sharpes = (meta or {}).get("trial_sharpes")
    vs = metrics.validation_stats(stats, n_trials=n_trials, trial_sharpes=trial_sharpes)

    st.markdown("##### 🎯 Statistical significance")
    c1, c2, c3 = st.columns(3)
    c1.metric("Sharpe (per-period)", f"{vs['sr']:.3f}" if not pd.isna(vs["sr"]) else "N/A",
              help="Daily Sharpe behind PSR/DSR (not annualized).")
    c2.metric("Probabilistic Sharpe", _fmt_prob(vs["psr"]),
              help="P(true Sharpe > 0) given sample length, skew and fat tails. ≥95% is strong.")
    rob_dsr = ((meta or {}).get("robustness") or {}).get("deflated_sharpe") or {}
    if meta is not None and rob_dsr.get("value") is not None and not pd.isna(rob_dsr.get("value")):
        c3.metric("Deflated Sharpe", _fmt_prob(rob_dsr["value"]),
                  help=rob_dsr.get("detail") or (
                      f"PSR deflated for the {rob_dsr.get('n_trials', n_trials)} configurations "
                      "evaluated — corrects best-of-N selection bias. ≥95% = the edge likely survives the search."
                  ))
    elif meta is not None and rob_dsr.get("reason"):
        c3.metric("Deflated Sharpe", "Unavailable", help=rob_dsr["reason"])
    elif meta is not None and not pd.isna(vs["dsr"]):
        c3.metric("Deflated Sharpe", _fmt_prob(vs["dsr"]),
                  help=f"PSR deflated for the {n_trials} configurations tried — corrects best-of-N "
                       "selection bias. ≥95% = the edge likely survives the search.")
    elif meta is not None:
        c3.metric("Deflated Sharpe", "Unavailable",
                  help="Deflated Sharpe needs a Sharpe for at least two evaluated configurations.")
    if not pd.isna(vs["psr"]) and vs["psr"] < 0.90:
        st.caption("⚠️ PSR below 90% — this Sharpe isn't yet statistically convincing (short/noisy sample).")

    if meta is not None:
        hm, trials = meta.get("heatmap"), meta.get("trials")
        with st.expander("📈 Parameter stability (robust plateau vs fragile spike?)", expanded=False):
            if hm is not None and len(hm) > 1:
                st.plotly_chart(charts.parameter_stability_heatmap(hm, meta.get("maximize", "Objective")),
                                width="stretch")
                st.caption("A broad bright region = robust optimum; a lone peak in a sea of poor values = overfit.")
            elif trials is not None and not trials.empty:
                st.caption("Optuna trials (objective per configuration):")
                st.dataframe(trials.sort_values("objective", ascending=False).round(4),
                             width="stretch")
            else:
                st.info("No parameter-stability surface available for this run.")


def _fmt_money(value) -> str:
    if value is None or pd.isna(value):
        return "—"
    return f"₹{float(value):,.2f}"


def _fmt_pf(value) -> str:
    if value is None or pd.isna(value):
        return "—"
    return f"{float(value):.3f}"


def _render_robustness(info) -> None:
    """Robustness panel for every optimiser run (grid and Optuna)."""
    meta = (info or {}).get("opt_meta") or {}
    rob = meta.get("robustness")
    if not rob:
        return
    st.markdown("##### Robustness panel")
    if rob.get("error") and "pbo" not in rob:
        st.info(rob["error"])
        return
    st.caption(
        "Measured on the sample the optimiser searched (the in-sample window when a split is used). "
        "The per-point table also scores every grid point on the existing out-of-sample tail. "
        "A metric that cannot be computed states why, instead of a stand-in number. "
        "Pass and fail use the robustness thresholds saved in Settings."
    )
    gates = rob.get("gates") if isinstance(rob.get("gates"), dict) else None
    if not gates or not gates.get("checks"):
        try:
            from quantdesk.backtest.robustness import judge
            gates = judge(rob)
        except Exception:  # noqa: BLE001 — the metric tables still render
            gates = None
    if gates and gates.get("checks"):
        st.markdown("**Settings thresholds**")
        gate_rows = []
        for check in gates["checks"]:
            actual = check.get("actual")
            if check.get("passed") is True:
                result = "pass"
            elif check.get("passed") is False:
                result = "fail"
            else:
                result = check.get("reason") or "unavailable"
            gate_rows.append({
                "Check": check.get("name"),
                "Threshold": check.get("threshold"),
                "Actual": "—" if actual is None else actual,
                "Result": result,
            })
        st.dataframe(pd.DataFrame(gate_rows).set_index("Check"), width="stretch")
    pbo = rob.get("pbo") or {}
    dsr = rob.get("deflated_sharpe") or {}
    plateau = rob.get("plateau") or {}
    c1, c2, c3 = st.columns(3)

    def _prob_metric(col, label, payload, help_ok):
        if payload.get("value") is None or pd.isna(payload.get("value")):
            col.metric(label, "Unavailable", help=payload.get("reason") or "Unavailable")
        else:
            col.metric(label, _fmt_prob(payload["value"]), help=help_ok)

    _prob_metric(
        c1, "PBO (CSCV)", pbo,
        "Probability of backtest overfitting (Bailey, López de Prado). "
        "Higher means the in-sample winner usually ranks below the median out of sample.",
    )
    _prob_metric(
        c2, "Deflated Sharpe", dsr,
        dsr.get("detail") or "Deflated Sharpe of the selected configuration.",
    )
    if plateau.get("value") is None or pd.isna(plateau.get("value")):
        c3.metric("Plateau score", "Unavailable", help=plateau.get("reason") or "Unavailable")
    else:
        c3.metric(
            "Plateau score",
            f"{float(plateau['value']):.2f}",
            help=f"{plateau.get('close_neighbours', 0)} of {plateau.get('adjacent_neighbours', 0)} "
                 "adjacent neighbours stay within 10% of the chosen objective.",
        )
    for label, payload in (
        ("Probability of backtest overfitting", pbo),
        ("Deflated Sharpe", dsr),
        ("Plateau score", plateau),
    ):
        if payload.get("value") is None or (isinstance(payload.get("value"), float) and pd.isna(payload.get("value"))):
            if payload.get("reason"):
                st.info(f"{label}: {payload['reason']}")
    if plateau.get("formula"):
        st.caption(f"Plateau formula: {plateau['formula']}")

    ex = rob.get("ex_top_trades") or {}
    st.markdown("**Net profit and profit factor without the top trades**")
    if ex.get("reason") and not ex.get("by_n"):
        st.info(ex["reason"])
    else:
        rows = []
        base_pf = ex.get("baseline_profit_factor")
        rows.append({
            "Excluded": "none",
            "Net profit": _fmt_money(ex.get("baseline_net")),
            "Profit factor": _fmt_pf(base_pf) if base_pf is not None else (ex.get("baseline_profit_factor_reason") or "—"),
        })
        for n in ("1", "3", "5"):
            row = (ex.get("by_n") or {}).get(n) or {}
            if row.get("net_profit") is None:
                rows.append({
                    "Excluded": f"top {n} by PnL",
                    "Net profit": row.get("reason") or "Unavailable",
                    "Profit factor": row.get("reason") or "Unavailable",
                })
            else:
                rows.append({
                    "Excluded": f"top {n} by PnL",
                    "Net profit": _fmt_money(row.get("net_profit")),
                    "Profit factor": _fmt_pf(row.get("profit_factor")) if row.get("profit_factor") is not None else (row.get("reason") or "—"),
                })
        st.dataframe(pd.DataFrame(rows).set_index("Excluded"), width="stretch")

    slip = rob.get("slippage_stress") or {}
    st.markdown("**Slippage stress (0, 1 and 2 points per side)**")
    if slip.get("reason"):
        st.info(slip["reason"])
    else:
        if slip.get("unit"):
            st.caption(
                f"{slip['unit']}. Reference price (median close) ₹{float(slip.get('reference_price') or 0):,.4f}."
            )
        slip_rows = []
        for row in slip.get("rows") or []:
            if row.get("net_profit") is None and row.get("reason"):
                slip_rows.append({
                    "Points per side": row.get("points_per_side"),
                    "Spread": row.get("spread"),
                    "Net profit": row.get("reason"),
                    "Profit factor": row.get("reason"),
                    "Return [%]": "—",
                    "Trades": "—",
                })
            else:
                slip_rows.append({
                    "Points per side": row.get("points_per_side"),
                    "Spread": None if row.get("spread") is None else round(float(row["spread"]), 8),
                    "Net profit": _fmt_money(row.get("net_profit")),
                    "Profit factor": _fmt_pf(row.get("profit_factor")) if row.get("profit_factor") is not None else (row.get("reason") or "—"),
                    "Return [%]": "—" if row.get("return_pct") is None else round(float(row["return_pct"]), 3),
                    "Trades": row.get("num_trades"),
                })
        st.dataframe(pd.DataFrame(slip_rows).set_index("Points per side"), width="stretch")

    iso = rob.get("is_oos") or {}
    metric_name = iso.get("metric") or "Objective"
    st.markdown(f"**In-sample vs out-of-sample ({metric_name}) for every grid point**")
    if iso.get("reason"):
        st.info(iso["reason"])
    else:
        table_rows = []
        for row in iso.get("rows") or []:
            params = row.get("params") or {}
            item = {k: v for k, v in params.items()}
            item["In-sample"] = row.get("in_sample") if row.get("in_sample") is not None else (row.get("reason") or "—")
            item["Out-of-sample"] = row.get("out_of_sample") if row.get("out_of_sample") is not None else (row.get("reason") or "—")
            table_rows.append(item)
        table = pd.DataFrame(table_rows)
        st.dataframe(table, width="stretch")
        both = [
            r for r in (iso.get("rows") or [])
            if r.get("in_sample") is not None and r.get("out_of_sample") is not None
        ]
        if len(both) >= 2:
            import plotly.graph_objects as go
            fig = go.Figure(go.Scatter(
                x=[r["in_sample"] for r in both],
                y=[r["out_of_sample"] for r in both],
                mode="markers",
                text=[str(r.get("params")) for r in both],
                hovertemplate="IS %{x:.4g}<br>OOS %{y:.4g}<br>%{text}<extra></extra>",
            ))
            fig.update_layout(
                xaxis_title=f"In-sample {metric_name}",
                yaxis_title=f"Out-of-sample {metric_name}",
                height=360,
                margin=dict(l=40, r=20, t=30, b=40),
            )
            st.plotly_chart(fig, width="stretch")


def _apply_robustness_export(stats, info) -> None:
    """Add robustness fields onto the stats series the existing JSON export already saves."""
    rob = ((info or {}).get("opt_meta") or {}).get("robustness")
    if not rob:
        return
    from quantdesk.backtest.robustness import export_fields
    for key, value in export_fields(rob).items():
        stats[key] = value


def _render_monte_carlo(trades, init_cash: float) -> None:
    """Monte-Carlo bootstrap of the trade sequence (#C) — distribution of outcomes by luck of order."""
    with st.expander("🎲 Monte-Carlo robustness (bootstrap of trade order)", expanded=False):
        if trades is None or trades.empty or "ReturnPct" not in trades.columns:
            st.info("Need a completed trade log with per-trade returns to run a bootstrap.")
            return
        n_sims = st.slider("Simulations", 200, 5000, 1000, step=200, key="mc_sims")
        mc = metrics.monte_carlo_bootstrap(trades["ReturnPct"], init_cash=init_cash, n_sims=int(n_sims))
        if mc.get("error"):
            st.info(mc["error"])
            return
        c1, c2, c3 = st.columns(3)
        c1.metric("Median final equity", f"₹{mc['final_p50']:,.0f}",
                  help=f"P5 ₹{mc['final_p5']:,.0f} · P95 ₹{mc['final_p95']:,.0f}")
        c2.metric("Return P5–P95", f"{mc['ret_p5']:.1f}% … {mc['ret_p95']:.1f}%",
                  help="5th–95th percentile of total return across reshuffled trade orders.")
        c3.metric("Worst drawdown (P5)", f"{mc['mdd_p5']:.1f}%",
                  help=f"Median {mc['mdd_p50']:.1f}% — how bad luck-of-ordering could get.")
        st.plotly_chart(charts.monte_carlo_fan(mc["bands"]), width="stretch")
        st.caption(f"{mc['n_sims']:,} bootstraps over {mc['n_trades']} trades. The realized curve should "
                   "sit inside the band; hugging an edge = the result leaned on trade ordering / luck.")


def _option_walk_forward_specs(options_cfg: dict):
    """The selected exit, then the shared exit grid, so each window can re-pick one."""
    selected = exit_spec_from_config(options_cfg, name="selected")
    specs = [selected]
    seen = {selected.name}
    for spec in default_exit_grid():
        if spec.name not in seen:
            specs.append(spec)
            seen.add(spec.name)
    return specs


def _render_walk_forward(selected_file, code, opt_kwargs, maximize_key, opt_mode, n_trials, params, segment, preset="Zerodha", options_cfg=None) -> None:
    """Walk-forward analysis section (#C) — re-optimize per IS window, trade frozen params OOS.

    With ``options_cfg`` set (Execute on options), the same anchored/rolling control
    re-scores option exits on each in-sample window and fills the frozen exit out of sample.
    """
    st.divider()
    st.subheader("🔁 Walk-Forward Analysis")
    options_mode = options_cfg is not None
    if not options_mode and not opt_kwargs:
        st.info("Tick at least one parameter to optimize (above) to enable walk-forward.")
        return
    w1, w2, w3 = st.columns(3)
    n_windows = w1.number_input(
        "Windows",
        min_value=WFO_WINDOWS_MIN,
        max_value=WFO_WINDOWS_MAX,
        value=clip_int(wfo_windows(), WFO_WINDOWS_MIN, WFO_WINDOWS_MAX),
        step=1,
        key="wf_windows",
    )
    oos_frac = w2.number_input(
        "OOS fraction (total)",
        min_value=WFO_OOS_MIN,
        max_value=WFO_OOS_MAX,
        value=clip_float(wfo_oos_fraction(), WFO_OOS_MIN, WFO_OOS_MAX),
        step=0.01,
        format="%.2f",
        key="wf_oos",
    )
    anchored = w3.selectbox("Window type", ["Anchored", "Rolling"], key="wf_anchor") == "Anchored"
    if options_mode:
        st.caption(
            "Anchored windows grow from the first bar. Rolling windows keep a fixed in-sample length. "
            "Each window re-picks the option exit on its in-sample premiums and trades that exit on the "
            "next unseen slice. The purge gap is the longer of the exit time stop and the square-off in Settings (default 15:15)."
        )
    if not st.button("Run Walk-Forward (slower)", width="stretch"):
        return
    if not os.path.exists(selected_file):
        st.error("Data file not found on disk.")
        return
    pbar = st.progress(0, text="Walk-forward…")
    try:
        df = load_indexed(selected_file)
        if options_mode:
            root = str(options_cfg.get("premium_root") or "")
            if not root or not os.path.isdir(root):
                st.error("Set a premium parquet folder that exists, or sync expired contracts into one.")
                return
            signals = signals_from_strategy(code, df)
            if signals.empty:
                st.warning("The strategy produced no trades on this dataset, so there is nothing to walk forward on options.")
                return
            res = wfo.walk_forward_options(
                df, signals, PremiumStore(root), _option_walk_forward_specs(options_cfg),
                symbol=options_cfg["symbol"],
                min_days=int(options_cfg["min_days"]),
                strike=options_cfg["strike"],
                slippage=float(options_cfg["slippage"]),
                preset=preset,
                max_positions=int(options_cfg["max_positions"]),
                initial_capital=float(params["initial_capital"]),
                n_windows=int(n_windows),
                oos_frac=float(oos_frac),
                anchored=anchored,
                entry_on_next_bar=False,
                progress_cb=lambda p, t: pbar.progress(min(1.0, p), text=t),
            )
        else:
            res = wfo.walk_forward(
                df, code, params["initial_capital"], params["total_commission"], params["margin"],
                opt_kwargs=opt_kwargs, maximize=maximize_key, mode=opt_mode,
                n_windows=int(n_windows), oos_frac=float(oos_frac), anchored=anchored,
                n_trials=int(n_trials), segment=segment, slippage=params["slippage"], preset=preset,
                progress_cb=lambda p, t: pbar.progress(min(1.0, p), text=t),
            )
    except Exception as e:  # noqa: BLE001
        st.warning(f"Walk-forward could not run: {e}")
        return
    m1, m2, m3 = st.columns(3)
    wfe = res["wfe_median"]
    m1.metric("Walk-Forward Efficiency", f"{wfe:.2f}" if not pd.isna(wfe) else "N/A",
              help="Median (OOS return ÷ IS return) per window. ~1.0 = edge holds; <0.5 = overfit.")
    cor = res["combined_oos_return_pct"]
    m2.metric("Combined OOS Return", f"{cor:.1f}%" if not pd.isna(cor) else "N/A")
    m3.metric("Windows", res["n_windows"])
    if len(res["stitched_equity"]):
        st.plotly_chart(charts.walk_forward_equity(res["stitched_equity"]), width="stretch")
    st.dataframe(res["windows"], width="stretch")
    if options_mode:
        st.caption(
            f"Purge gap: {res.get('purge_bars', 0)} bars, the longer of the exit time stop and the "
            "session flat at 15:15, so no option trade spans an in-sample/out-of-sample split. "
            + ("Window type: Anchored." if anchored else "Window type: Rolling.")
        )
    else:
        st.caption("Each window re-optimizes on its in-sample slice, then trades those frozen params on the "
                   "next unseen slice. Consistent OOS results across windows is the real robustness test.")


def _render_charges_panel(stats, trades, segment: str, init_cash: float, preset: str = "Zerodha") -> dict:
    """Reconcile the real India statutory charges now applied INSIDE the simulation (#C, v7.1).

    The engine runs with ``costs.india.make_fee_model(segment)``, so ``trades['PnL']`` is already NET
    of the per-leg India charges — every headline / optimizer / WFO / Monte-Carlo metric is
    charge-accurate. This panel is the exact per-trade reconciliation: it itemises the charges and
    shows the charge-free Gross (= engine Net + charges) beside the engine's Net.
    """
    st.subheader("💸 Real India Charges (applied inside the backtest)")
    if trades is None or trades.empty:
        st.info("No trades to charge.")
        return {}
    ch = india.charges_for_trades(trades, segment, preset=preset)
    net_pnl = float(trades["PnL"].sum()) if "PnL" in trades.columns else 0.0  # engine PnL — already net
    gross_pnl = net_pnl + ch["total"]  # add statutory charges back to show the charge-free gross
    gross_ret = gross_pnl / init_cash * 100
    net_ret = net_pnl / init_cash * 100
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Gross P&L (before charges)", f"₹{gross_pnl:,.0f}")
    c2.metric("Real India Charges", f"₹{ch['total']:,.0f}", help="STT + stamp + exchange + SEBI + brokerage + 18% GST")
    c3.metric("Net P&L (after charges)", f"₹{net_pnl:,.0f}", delta=f"{net_ret-gross_ret:.2f}% vs gross")
    c4.metric("Net Return", f"{net_ret:.2f}%")
    bd = pd.DataFrame(
        [{"Charge": k.replace("_", " ").title(), "₹": ch[k]}
         for k in ["stt", "stamp_duty", "exchange", "sebi", "brokerage", "dp", "gst", "total"]]
    ).set_index("Charge")
    st.dataframe(bd, width="stretch")
    st.caption(f"Segment: **{segment}** · preset **{preset}** · {ch['num_trades']} trades · Decimal per-leg charges. These are "
               "applied **inside the simulation**, so the Return / Sharpe / Drawdown and every optimizer, "
               "walk-forward and Monte-Carlo metric above is already net of them. (One-sided STT/stamp are "
               "split evenly across the two legs in-engine; this table is the exact per-trade reconciliation.)")
    ch["gross_pnl"], ch["net_pnl"], ch["net_return_pct"] = gross_pnl, net_pnl, net_ret
    return ch


def _render_quantstats(stats) -> None:
    """QuantStats tearsheet + curated risk block behind an Advanced expander (#4)."""
    with st.expander("📑 Advanced — QuantStats tearsheet & risk analytics", expanded=False):
        if not charts.quantstats_available():
            st.info("QuantStats is not installed. `pip install quantstats` to enable the tearsheet.")
            return
        rets = metrics.equity_returns(stats, resample_daily=True)
        if len(rets) < 3:
            st.info("Not enough daily data points for a tearsheet.")
            return
        qm = charts.quantstats_metrics(rets)
        if qm:
            cols = st.columns(len(qm))
            for col, (k, v) in zip(cols, qm.items()):
                col.metric(k, v)
        html = charts.quantstats_tearsheet_html(rets)
        if html:
            components.html(html, height=600, scrolling=True)
            st.download_button("📥 Download tearsheet (HTML)", data=html.encode("utf-8"),
                               file_name="quantstats_tearsheet.html", mime="text/html")
        else:
            st.warning("Could not render the QuantStats tearsheet for this run.")


def _lot_override(code: str) -> str:
    parsed_lot = 1
    m = re.search(r"(?m)^[ \t]*lot_size\s*=\s*(\d+)", code)
    if m:
        parsed_lot = int(m.group(1))
    new_lot = st.number_input("Override Lot Size", value=parsed_lot, min_value=1, step=1, help="Change lot size for this backtest without recompiling.")
    if new_lot != parsed_lot:
        code = re.sub(r"(?m)^([ \t]*lot_size\s*=\s*)\d+", rf"\g<1>{new_lot}", code, count=1)
    return code


def _build_optimizable():
    optimizable = []
    for ind in st.session_state.get("indicators", []):
        name = "".join([c if c.isalnum() else "_" for c in ind["name"]])
        if name and name[0].isdigit():
            name = "_" + name
        for k, v in ind.get("params", {}).items():
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                continue
            pk = "".join([c if c.isalnum() else "_" for c in str(k)])
            optimizable.append({"label": f"{ind['name']} - {str(k).capitalize()}", "var": f"{name}_{pk}", "val": v})
    for i, r in enumerate(st.session_state.get("buy_rules", [])):
        if r.get("is_num"):
            optimizable.append({"label": f"Buy Rule {i+1} Threshold", "var": f"buy_rule_{i}_val", "val": r["var2"]})
    for i, r in enumerate(st.session_state.get("sell_rules", [])):
        if r.get("is_num"):
            optimizable.append({"label": f"Sell Rule {i+1} Threshold", "var": f"sell_rule_{i}_val", "val": r["var2"]})
    for i, r in enumerate(st.session_state.get("no_trade_rules", [])):
        if r.get("is_num"):
            optimizable.append({"label": f"No-Trade Rule {i+1} Threshold", "var": f"no_trade_rule_{i}_val", "val": r["var2"]})
    for i, z in enumerate(st.session_state.get("range_zones", [])):
        optimizable.append({"label": f"Zone {i+1} Min", "var": f"zone_{i}_min", "val": z["min_val"]})
        optimizable.append({"label": f"Zone {i+1} Max", "var": f"zone_{i}_max", "val": z["max_val"]})
        if z["action"] == "Tighten Trailing Stop":
            optimizable.append({"label": f"Zone {i+1} Tight SL %", "var": f"zone_{i}_tight_pct", "val": z.get("tight_pct", 1.0)})
    return optimizable


def _jsonable_metrics(metrics: dict) -> dict:
    out = {}
    for key, value in metrics.items():
        if key == "skipped":
            continue
        if isinstance(value, float) and (value != value or value in (float("inf"), float("-inf"))):
            out[key] = None
        else:
            out[key] = value
    return out


def _render_options_sync(ctx, cfg: dict) -> None:
    """Download expired premiums only when the user clicks Sync."""
    root = str(cfg.get("premium_root") or "")
    with st.expander("Sync Upstox expired premiums into this folder"):
        st.caption("Uses the Upstox login already open in the sidebar. Nothing is requested until you click Sync.")
        instrument_key = st.text_input(
            "Underlying instrument key",
            key="bt_optx_ikey",
            help="For example NSE_INDEX|Nifty 50 or BSE_INDEX|SENSEX.",
        )
        left, right = st.columns(2)
        start = left.date_input("Expiry from", key="bt_optx_from")
        end = right.date_input("Expiry to", key="bt_optx_to")
        cap = st.number_input("Max contracts", min_value=1, value=40, step=1, key="bt_optx_cap")
        if not st.button("Sync expired premiums", key="bt_optx_sync"):
            return
        authenticated = bool(getattr(ctx, "is_authenticated", False)) and getattr(ctx, "broker", "") == "Upstox"
        token = str((getattr(ctx, "auth_dict", None) or {}).get("access_token") or "")
        if not authenticated or not token:
            st.error("Log in with Upstox in the sidebar before syncing.")
            return
        if not root:
            st.error("Set a premium parquet folder first.")
            return
        if not instrument_key.strip():
            st.error("Enter the underlying instrument key.")
            return
        try:
            stats = sync_premiums(
                PremiumStore(root),
                symbol=cfg["symbol"],
                instrument_key=instrument_key.strip(),
                source=UpstoxExpiredSource(token),
                expiry_from=start,
                expiry_to=end,
                max_contracts=int(cap),
            )
        except Exception as exc:  # noqa: BLE001 — the token must not reach the page
            st.error(str(exc).replace(token, "***"))
            return
        st.success(
            f"Wrote {stats['written']} contracts ({stats['empty']} empty) "
            f"across {stats['expiries']} expiries."
        )


def _options_trades_to_json(trades) -> str | None:
    """Store options-premium trades in the backtesting.py column layout used by tax_breakdown."""
    try:
        if trades is None or trades.empty:
            return None
        lots = pd.to_numeric(trades.get("lot"), errors="coerce").fillna(1).abs()
        direction = trades.get("direction")
        sign = pd.Series(1.0, index=trades.index)
        if direction is not None:
            d = direction.astype(str).str.lower()
            sign = sign.where(~d.isin(["short", "sell", "-1"]), -1.0)
        mapped = pd.DataFrame({
            "EntryTime": trades["entry_time"].astype(str),
            "ExitTime": trades["exit_time"].astype(str),
            "Size": lots * sign,
            "EntryPrice": pd.to_numeric(trades["entry_premium"], errors="coerce"),
            "ExitPrice": pd.to_numeric(trades["exit_premium"], errors="coerce"),
            "PnL": pd.to_numeric(trades["pnl"], errors="coerce"),
        })
        return db.trades_to_json(mapped)
    except Exception:  # noqa: BLE001
        return None


def _options_equity_to_json(equity) -> str | None:
    try:
        if equity is None or equity.empty:
            return None
        eq = equity.copy()
        eq["time"] = pd.to_datetime(eq["time"])
        daily = eq.set_index("time")["equity"].resample("1D").last().dropna()
        return json.dumps([[str(d.date()), round(float(v), 2)] for d, v in daily.items()])
    except Exception:  # noqa: BLE001
        return None


def _run_options_ui(selected_file, selected_row, code: str, options_cfg: dict, preset: str) -> None:
    """Fill the compiled strategy's signals on expired option premiums."""
    root = str(options_cfg.get("premium_root") or "")
    if not root or not os.path.isdir(root):
        st.error("Set a premium parquet folder that exists, or sync expired contracts into one.")
        return
    df = load_indexed(selected_file)
    ok, _report = _quality_gate(df)
    if not ok:
        return
    params = settings_repo.backtest_params()
    init_cash = float(params["initial_capital"])
    with st.spinner("Reading option premiums and simulating exits..."):
        signals = signals_from_strategy(code, df)
        if signals.empty:
            st.warning("The strategy produced no trades on this dataset, so there is nothing to fill on options.")
            return
        spec = exit_spec_from_config(options_cfg, name="selected")
        store = PremiumStore(root)
        symbol = options_cfg["symbol"]
        shared = dict(
            slippage=float(options_cfg["slippage"]),
            preset=preset,
            max_positions=int(options_cfg["max_positions"]),
            initial_capital=init_cash,
        )
        grid = None
        if options_cfg.get("compare_grid"):
            paths = build_premium_paths(
                symbol, df, signals, store,
                min_days=int(options_cfg["min_days"]),
                strike=options_cfg["strike"],
                entry_on_next_bar=False,
            )
            specs = [spec] + [item for item in default_exit_grid() if item.name != spec.name]
            results = evaluate_exit_grid(symbol, paths, specs, **shared)
            grid = metrics_table(results)
            result = results[0]
        else:
            result = run_options_backtest(
                symbol, df, signals, store, spec,
                min_days=int(options_cfg["min_days"]),
                strike=options_cfg["strike"],
                entry_on_next_bar=False,
                **shared,
            )
    st.subheader("Options premium result")
    st.caption(
        f"Charges segment **{charges_segment(symbol)}** · preset **{preset}** · "
        f"slippage {options_cfg['slippage']} points per side · "
        f"max positions {options_cfg['max_positions']}."
    )
    skipped = (result.metrics.get("skipped") or {})
    if skipped:
        st.caption("Skipped signals: " + ", ".join(f"{key} {value}" for key, value in sorted(skipped.items())))
    if grid is not None and not grid.empty:
        st.markdown("##### Exit grid on the same premium paths")
        st.dataframe(grid, width="stretch")
    stats = result.metrics
    a, b, c, d = st.columns(4)
    a.metric("Trades", int(stats.get("n") or 0))
    b.metric("Net", f"₹{float(stats.get('net') or 0):,.0f}")
    c.metric("Win rate", f"{float(stats.get('win_rate_pct') or 0):.1f}%")
    d.metric("Max drawdown", f"₹{float(stats.get('max_drawdown') or 0):,.0f}")
    e, f, g, h = st.columns(4)
    factor = stats.get("profit_factor", 0)
    e.metric("Profit factor", "inf" if factor == float("inf") else round(float(factor), 2))
    f.metric("Charges", f"₹{float(stats.get('total_charges') or 0):,.2f}")
    g.metric("Return", f"{float(stats.get('return_pct') or 0):.2f}%")
    h.metric("Avg points", f"{float(stats.get('avg_points') or 0):.2f}")
    if result.trades.empty:
        st.info("No option trades. Check the premium folder, the weekly expiry and the strike.")
        return
    view = result.trades.copy()
    for col in view.select_dtypes(include=["float"]).columns:
        view[col] = view[col].round(4)
    st.dataframe(view, width="stretch")
    st.download_button(
        "Trade log (CSV)",
        data=result.trades.to_csv(index=False).encode("utf-8"),
        file_name="options_premium_trades.csv",
        mime="text/csv",
    )
    if result.equity is not None and not result.equity.empty:
        st.line_chart(result.equity.set_index("time")[["equity"]])
    try:
        db.insert_backtest({
            "strategy_name": (st.session_state.get("strategy_label") or "Options") + " (options)",
            "symbol": symbol,
            "timeframe": str(getattr(selected_row, "interval", "")),
            "start_date": str(getattr(selected_row, "start_date", "")),
            "end_date": str(getattr(selected_row, "end_date", "")),
            "parameters": json.dumps({"options": options_cfg, "preset": preset}),
            # options return_pct is net of charges; store the charge-free gross alongside it
            "return_pct": db.gross_return_before_charges(
                stats.get("return_pct"), stats.get("total_charges"),
                init_cash,
            ),
            "max_drawdown_pct": stats.get("max_drawdown_pct"),
            "win_rate_pct": stats.get("win_rate_pct"),
            "num_trades": stats.get("n"),
            "plot_file": "options_premium",
            "full_stats": json.dumps(_jsonable_metrics(stats)),
            "strategy_config": json.dumps(options_cfg),
            "profit_factor": None if factor == float("inf") else factor,
            "expectancy_pct": stats.get("expectancy"),
            "segment": charges_segment(symbol),
            "total_charges": stats.get("total_charges"),
            "net_return_pct": stats.get("return_pct"),
            "trades_json": _options_trades_to_json(result.trades),
            "equity_curve_json": _options_equity_to_json(result.equity),
        })
        st.success("Options backtest saved to the database.")
    except Exception as exc:  # noqa: BLE001
        st.caption(f"The result is above. Saving it failed: {exc}")


def _render_single(ctx, history):
    if history.empty:
        st.warning("No downloaded data found. Please download data first.")
        return
    options = history["file_path"].tolist()
    labels = [f"{row.symbol} | {row.interval} | {row.start_date} to {row.end_date}" for _, row in history.iterrows()]
    selected_idx = st.selectbox("Select Dataset", range(len(options)), format_func=lambda x: labels[x])
    selected_file = options[selected_idx]
    selected_row = history.iloc[selected_idx]
    st.write(f"**Selected File:** `{selected_file}`")

    code = st.session_state.get("custom_strategy_code", "")
    if not code:
        st.warning("No strategy compiled yet. Go to Strategy Builder first.")
        return
    with st.expander("View Active Compiled Strategy"):
        st.code(code, language="python")

    st.subheader("Runtime Overrides")
    code = _lot_override(code)
    segment = st.selectbox(
        "Charges segment (for real India cost breakdown)", india.SEGMENTS, index=0,
        help="Equity intraday, delivery, futures, or options. STT, stamp and exchange rates follow the trade date.",
    )
    preset = st.selectbox(
        "Brokerage preset", india.preset_labels(), index=0, key="bt_broker_preset",
        help="Zerodha: delivery ₹0, intraday/futures min(₹20, 0.03%), options ₹20. "
             "Upstox: delivery ₹20 (2.5% ceiling), intraday min(₹20, 0.1%), "
             "futures min(₹20, 0.05%), options ₹20, DP ₹20+GST per scrip on a delivery sell.",
    )

    st.subheader("Optimizer Settings")
    enable_optimizer = st.checkbox("Enable Grid Search Optimizer")
    opt_kwargs_dynamic, opt_maximize, opt_mode, n_trials = {}, "", "", int(optimizer_trials())

    if enable_optimizer:
        st.info("Select parameters to optimize. The backtester simulates combinations to find the most profitable settings.")
        opt_mode = st.radio("Optimization Engine", ["Optuna (AI Bayesian Search - Recommended)", "Grid Search (Exhaustive)"], horizontal=True)
        if opt_mode.startswith("Optuna"):
            st.caption("Optuna uses ML to find profitable parameters in a fraction of the time.")
            n_trials = st.number_input(
                "Number of AI Trials (Guesses)",
                min_value=OPTIMIZER_TRIALS_MIN,
                max_value=OPTIMIZER_TRIALS_MAX,
                value=clip_int(optimizer_trials(), OPTIMIZER_TRIALS_MIN, OPTIMIZER_TRIALS_MAX),
                step=1,
            )

        optimizable = _build_optimizable()
        st.markdown("### Select Parameters to Optimize")
        if not optimizable:
            st.warning("No optimizable parameters found. Add indicators with numeric params or rules with static numbers.")
        else:
            for opt in optimizable:
                col1, col2 = st.columns([1, 2])
                do_opt = col1.checkbox(f"Optimize {opt['label']} (Current: {opt['val']})", key=f"opt_cb_{opt['var']}")
                if do_opt:
                    c1, c2, c3 = col2.columns(3)
                    start = c1.number_input("Start", value=float(opt["val"]), key=f"s_{opt['var']}")
                    end = c2.number_input("End", value=float(opt["val"]) * 1.5, key=f"e_{opt['var']}")
                    step = c3.number_input("Step", value=1.0 if isinstance(opt["val"], int) else 0.5, key=f"step_{opt['var']}")
                    if isinstance(opt["val"], int) and start.is_integer() and end.is_integer() and step.is_integer():
                        opt_kwargs_dynamic[opt["var"]] = range(int(start), int(end), int(step))
                    else:
                        opt_kwargs_dynamic[opt["var"]] = np.arange(float(start), float(end), float(step)).tolist()
        opt_maximize = st.selectbox("Maximize Metric", list(_MAXIMIZE_MAP.keys()))

    chart_engine = st.radio(
        "Chart Engine",
        ["OpenAlgo Interactive (Default)", "Plotly"],
        index=0,
        horizontal=True,
        key="backtester_chart_engine",
        help="OpenAlgo Interactive renders fast offline canvas candlesticks, overlays, sub-panels, and trade markers.",
    )

    saved_options = dict(st.session_state.get("options_execution") or {})
    if "symbol" not in (st.session_state.get("options_execution") or {}):
        guessed = infer_index_symbol(str(getattr(selected_row, "symbol", "") or ""))
        if guessed:
            saved_options["symbol"] = guessed
    execute_on_options = st.checkbox(
        "Execute on options",
        value=bool(saved_options.get("enabled")),
        key="bt_execute_on_options",
        help="Signals stay on this dataset. Fills, lots and charges are the expired option's.",
    )
    options_cfg = None
    if execute_on_options:
        st.caption(
            "The compiled strategy only supplies entry and exit times. "
            "Premium paths are built once; an exit grid reuses them. "
            "The index optimizer is not applied in this mode. "
            "Walk-forward below uses the same anchored and rolling windows on these premiums."
        )
        options_cfg = render_options_fields("bt", {**saved_options, "enabled": True}, include_enable=False)
        options_cfg["enabled"] = True
        st.session_state["options_execution"] = options_cfg
        _render_options_sync(ctx, options_cfg)

    if st.button("Run Backtest", width="stretch"):
        if not os.path.exists(selected_file):
            st.error("Data file not found on disk.")
            return
        if options_cfg is not None:
            try:
                _run_options_ui(selected_file, selected_row, code, options_cfg, preset)
            except Exception as exc:  # noqa: BLE001 — show the failure on the page
                st.error(f"Options backtest failed: {exc}")
                st.code(traceback.format_exc(), language="text")
        else:
            with st.spinner("Running Backtest..."):
                try:
                    df = load_indexed(selected_file)
                    params = settings_repo.backtest_params()
                    init_cash = params["initial_capital"]

                    # #3 data-quality gate — block clearly-broken data, warn on marginal.
                    ok, qreport = _quality_gate(df)
                    if not ok:
                        return

                    optimize_mode = opt_mode if (enable_optimizer and opt_kwargs_dynamic) else None
                    maximize_key = _MAXIMIZE_MAP.get(opt_maximize, "Return [%]")
                    pbar = st.progress(0, text="Running...") if optimize_mode else None

                    def _cb(p, t):
                        if pbar:
                            pbar.progress(min(1.0, p), text=t)

                    stats, info = engine.run_single(
                        df, code, init_cash, params["total_commission"], params["margin"],
                        segment=segment, slippage=params["slippage"], preset=preset,
                        optimize_mode=optimize_mode, opt_kwargs=opt_kwargs_dynamic,
                        maximize=maximize_key, n_trials=int(n_trials), progress_cb=_cb if optimize_mode else None,
                    )
                    _render_isoos(info)  # #1 IS/OOS comparison for optimized runs
                    _render_validation(stats, info)  # #C PSR/DSR + parameter stability
                    _render_robustness(info)  # PBO, grid DSR, ex-top trades, slippage, per-point IS/OOS, plateau

                    st.subheader("Performance Metrics")
                    stats["Return (Ann.) [%]"] = metrics.annualized_return(stats)
                    _apply_robustness_export(stats, info)
                    strat_instance = stats["_strategy"]
                    clean_stats = metrics.clean_stats_series(stats, init_cash, strat_instance)
                    sm = metrics.extract_scalar_metrics(stats)  # #5 incl. buried metrics

                    st.markdown("##### Key Metrics")
                    m1, m2, m3, m4 = st.columns(4)
                    m1.metric("Initial Capital", f"₹{init_cash:,.2f}")
                    m2.metric("Return (Ann.)", f"{round(stats.get('Return (Ann.) [%]', 0), 2)}%")
                    m3.metric("Max Drawdown", f"{round(stats.get('Max. Drawdown [%]', 0), 2)}%")
                    m4.metric("Win Rate", f"{round(stats.get('Win Rate [%]', 0), 2)}%")
                    m5, m6, m7, m8 = st.columns(4)
                    m5.metric("Total Trades", int(stats.get("# Trades", 0)))
                    sharpe = stats.get("Sharpe Ratio", 0)
                    m6.metric("Sharpe Ratio", round(sharpe, 2) if not pd.isna(sharpe) else "N/A")
                    m7.metric("Sortino", sm["sortino"])
                    m8.metric("Calmar", sm["calmar"])
                    # #5 previously-buried metrics, now surfaced
                    b1, b2, b3, b4 = st.columns(4)
                    b1.metric("Profit Factor", sm["profit_factor"], help=">1 means winners outweigh losers")
                    b2.metric("Expectancy [%]", sm["expectancy_pct"], help="Avg % return per trade")
                    b3.metric("SQN", sm["sqn"], help="System Quality Number (>2.5 good, >3 excellent)")
                    b4.metric("Buy & Hold [%]", sm["buy_hold_return_pct"], help="Benchmark: holding the asset")
                    if int(stats.get("# Trades", 0)) < 30:
                        st.caption("⚠️ Fewer than 30 trades — metrics are small-sample and noisy; treat with caution.")
                    st.divider()

                    # Cast to str for display: the stats Series mixes floats with Timedelta
                    # (Duration, Max Drawdown Duration) which Arrow can't serialise directly.
                    st.dataframe(pd.DataFrame(clean_stats.astype(str), columns=["Value"]), width="stretch")

                    st.subheader("Year-wise Performance")
                    try:
                        yearly_df = metrics.yearly_performance(stats["_equity_curve"])
                        if not yearly_df.empty:
                            st.dataframe(yearly_df, width="stretch")
                    except Exception:
                        st.warning("Could not compute year-wise performance.")

                    st.subheader("Detailed Trade Log (with Indicator Snapshots)")
                    trades = stats["_trades"].copy()
                    if not trades.empty:
                        variables = selectable_columns(st.session_state.get("indicators", []))
                        trades = metrics.enrich_trades(trades, strat_instance, variables)
                        trades = metrics.enrich_trade_analytics(trades, strat_instance)  # MAE/MFE/R
                        # trade-level analytics summary (Kelly + expectancy from this run's trades)
                        k = metrics.trade_kelly(trades)
                        ka, kb, kc, kd = st.columns(4)
                        ka.metric("Win rate", f"{k['win_rate']:.1f}%")
                        kb.metric("Payoff (avg win / avg loss)", f"{k['payoff_ratio']:.2f}")
                        kc.metric("Expectancy / trade", f"{k['expectancy_pct']:.3f}%")
                        kd.metric("Half-Kelly size", f"{k['half_kelly'] * 100:.1f}%",
                                  help="Fraction of capital Kelly would risk per trade from THIS run's "
                                       "win-rate × payoff. Half-Kelly is the conservative default; a "
                                       "non-positive edge sizes at zero.")
                        for col in trades.select_dtypes(include=["float"]).columns:
                            trades[col] = trades[col].round(3)
                        st.dataframe(trades, width="stretch")
                        st.caption("MAE_pct / MFE_pct = worst / best unrealised move during each trade; "
                                   "R_multiple = return ÷ worst adverse excursion.")
                        dl1, dl2 = st.columns(2)
                        dl1.download_button(
                            label="📥 Trade Log (CSV)",
                            data=trades.to_csv(index=False).encode("utf-8"),
                            file_name="enriched_trade_log.csv",
                            mime="text/csv",
                            width="stretch",
                        )
                        try:  # per-trade India tax-format breakdown (statutory charges per trade)
                            tax_df = metrics.tax_breakdown(trades, segment)
                            dl2.download_button(
                                label="🧾 India Tax Format (CSV)",
                                data=tax_df.to_csv(index=False).encode("utf-8"),
                                file_name="india_tax_breakdown.csv",
                                mime="text/csv",
                                width="stretch",
                                help="Per-trade STT / stamp / exchange / SEBI / brokerage / GST with "
                                     "gross vs net P&L — for your tax records.",
                            )
                        except Exception as _e:  # pragma: no cover - export must never crash the page
                            dl2.caption(f"Tax export unavailable: {_e}")
                    else:
                        st.info("No trades executed.")

                    try:
                        out_df = df.copy()
                        out_df["Buy_Signal"] = 0
                        out_df["Sell_Signal"] = 0
                        if not trades.empty:
                            for _, t in trades.iterrows():
                                if t["EntryBar"] < len(out_df):
                                    out_df.iloc[t["EntryBar"], out_df.columns.get_loc("Buy_Signal")] = 1
                                if t["ExitBar"] < len(out_df):
                                    out_df.iloc[t["ExitBar"], out_df.columns.get_loc("Sell_Signal")] = 1
                        indicators = st.session_state.get("indicators", [])
                        for var_name in [c for c in selectable_columns(indicators) if c not in OHLCV]:
                            attr = safe_name(var_name)
                            if hasattr(strat_instance, attr):
                                arr = getattr(strat_instance, attr)
                                if hasattr(arr, "__len__") and len(arr) == len(out_df):
                                    out_df[var_name] = list(arr)
                        if chart_engine == "Plotly":
                            st.subheader("Interactive Strategy Chart (Plotly)")
                            st.plotly_chart(
                                render_plotly_backtest(out_df, trades, indicators),
                                width="stretch",
                            )
                        else:
                            st.subheader("Interactive Strategy Chart (OpenAlgo)")
                            chart_height = _openalgo_chart_height(indicators)
                            html = render_openalgo_backtest(out_df, trades, indicators, height=chart_height)
                            components.html(html, height=chart_height, scrolling=False)
                    except Exception as plot_e:
                        st.warning(f"Could not generate interactive chart: {plot_e}")

                    # #C Real India charges — now applied inside the sim; this is the reconciliation
                    charges = _render_charges_panel(stats, trades, segment, init_cash, preset)

                    # #4 QuantStats tearsheet + risk analytics
                    _render_quantstats(stats)

                    # #C Monte-Carlo robustness (bootstrap of the trade sequence)
                    _render_monte_carlo(trades, init_cash)

                    # --- Save to DB (with buried metrics #5, charges #2, repro hashes #9, equity #6) ---
                    strat_label = st.session_state.get("strategy_label", "Custom")
                    config_dict = {
                        "indicators": st.session_state.get("indicators", []),
                        "buy_rules": st.session_state.get("buy_rules", []),
                        "sell_rules": st.session_state.get("sell_rules", []),
                        "no_trade_rules": st.session_state.get("no_trade_rules", []),
                        "range_zones": st.session_state.get("range_zones", []),
                        "risk_management": {
                            "mode": st.session_state.get("rm_mode", "None (Use Sell Rules Only)"),
                            "sl_pct": st.session_state.get("sl_pct", 2.0),
                            "tp_pct": st.session_state.get("tp_pct", 5.0),
                            "trail_pct": st.session_state.get("trail_pct", 2.0),
                            "strat_dir": st.session_state.get("strat_dir", "Long Only"),
                            "risk_pct": st.session_state.get("risk_pct", 1.0),
                            "max_dd_halt_pct": st.session_state.get("max_dd_halt_pct", 0.0),
                            "atr_period": st.session_state.get("atr_period", 14),
                            "atr_stop_mult": st.session_state.get("atr_stop_mult", 2.0),
                            "max_bars_in_trade": st.session_state.get("max_bars_in_trade", 0),
                            "breakeven_trigger_pct": st.session_state.get("breakeven_trigger_pct", 0.0),
                            "partial_exit_pct": st.session_state.get("partial_exit_pct", 0.0),
                            "partial_trigger_pct": st.session_state.get("partial_trigger_pct", 0.0),
                            "htf_bias": st.session_state.get("htf_bias", False),
                            "htf_minutes": st.session_state.get("htf_minutes", 60),
                            "htf_ema_period": st.session_state.get("htf_ema_period", 50),
                            "intraday_square_off": st.session_state.get("intraday_square_off", False),
                        },
                        "pos_size_type": st.session_state.get("pos_size_type", "Fixed Value per Trade (₹) (Default)"),
                        "fixed_pos_value": st.session_state.get("fixed_pos_value", 50000.0),
                        "lot_size": st.session_state.get("lot_size", 1),
                    }
                    try:
                        eqd = metrics.equity_curve_daily(stats)
                        equity_json = json.dumps([[str(d.date()), round(float(v), 2)] for d, v in eqd.items()])
                    except Exception:
                        equity_json = "[]"
                    db.insert_backtest({
                        "strategy_name": strat_label,
                        "symbol": selected_row.symbol, "timeframe": selected_row.interval,
                        "start_date": str(selected_row.start_date), "end_date": str(selected_row.end_date),
                        "parameters": json.dumps(info.get("best_params", {}) if info else {}),
                        # return_pct stores the GROSS (charge-free) return; the engine's Return [%]
                        # is already net of in-sim India charges, so add the charges back.
                        "return_pct": db.gross_return_before_charges(
                            sm["return_pct"], charges.get("total"), init_cash
                        ) if charges else sm["return_pct"],
                        "max_drawdown_pct": sm["max_drawdown_pct"],
                        "win_rate_pct": sm["win_rate_pct"], "num_trades": sm["num_trades"],
                        "sharpe_ratio": sm["sharpe"],
                        "plot_file": "plotly_native" if chart_engine == "Plotly" else "openalgo_interactive",
                        "full_stats": clean_stats.to_json(), "strategy_config": json.dumps(config_dict),
                        "profit_factor": sm["profit_factor"], "expectancy_pct": sm["expectancy_pct"],
                        "sqn": sm["sqn"], "buy_hold_return_pct": sm["buy_hold_return_pct"],
                        "quality_score": qreport.get("quality_score"), "segment": segment,
                        "net_return_pct": charges.get("net_return_pct"), "total_charges": charges.get("total"),
                        "dataset_hash": repro.hash_dataframe(df),  # content-based (re-download safe)
                        "config_hash": repro.hash_config(config_dict),
                        "strategy_hash": repro.hash_text(code), "code_hash": repro.code_version(),
                        "equity_curve_json": equity_json,
                        "trades_json": db.trades_to_json(trades),
                    })
                    st.success("Backtest saved to database (with charges, quality, repro hashes & equity curve).")
                except Exception as e:
                    st.error(f"Error during backtest: {e}")
                    st.code(traceback.format_exc(), language="text")

    # Walk-forward stays on this page. Options mode reuses the same anchored/rolling control.
    if execute_on_options and options_cfg is not None:
        _render_walk_forward(
            selected_file, code, {}, "", "", 0,
            settings_repo.backtest_params(), segment, preset, options_cfg=options_cfg,
        )
    elif enable_optimizer and opt_kwargs_dynamic:
        maximize_key = _MAXIMIZE_MAP.get(opt_maximize, "Return [%]")
        _render_walk_forward(selected_file, code, opt_kwargs_dynamic, maximize_key, opt_mode,
                             int(n_trials), settings_repo.backtest_params(), segment, preset)


def _render_batch(ctx, history):
    st.info("Batch Mode: Run the active strategy across all .csv/.parquet files in a directory using multi-core processing.")
    batch_folder = st.text_input("Enter Full Path to Folder containing data files", value=ctx.default_parquet_dir)
    code = st.session_state.get("custom_strategy_code", "")
    if not code:
        st.warning("No strategy compiled yet. Go to Strategy Builder first.")
        return
    with st.expander("View Active Compiled Strategy"):
        st.code(code, language="python")
    st.subheader("Runtime Overrides")
    code = _lot_override(code)
    seg_choice = st.selectbox(
        "Charges segment",
        ["Flat commission (legacy)"] + india.SEGMENTS,
        index=0,
        key="batch_segment",
        help="Choose an India market segment to apply per-leg statutory charges + slippage inside each batch run, or keep flat commission.",
    )
    segment = None if seg_choice == "Flat commission (legacy)" else seg_choice
    preset = st.selectbox(
        "Brokerage preset", india.preset_labels(), index=0, key="batch_broker_preset",
        help="Applied when a charges segment is selected. Upstox uses its published ₹20 / percent caps and delivery DP.",
    )

    if st.button("Run Batch Backtest", width="stretch"):
        if not batch_folder or not os.path.exists(batch_folder):
            st.error("Invalid folder path.")
            return
        files = batch_mod.find_data_files(batch_folder)
        if not files:
            st.warning("No .csv or .parquet files found in the directory.")
            return
        st.write(f"Found {len(files)} files. Starting multi-core batch run...")
        pbar = st.progress(0, text="0% - Starting Batch Backtest...")
        params = settings_repo.backtest_params()
        strat_dir_name = st.session_state.get("strat_dir", "Long Only")

        def _cb(p, t):
            pbar.progress(min(1.0, p), text=t)

        out = batch_mod.run_batch(
            files, code, params["initial_capital"], params["total_commission"], params["margin"],
            strat_dir_name, _cb, segment=segment, slippage=params["slippage"], preset=preset,
        )
        results, failed, table = out["results"], out["failed"], out["table"]

        if results:
            st.success(f"Batch completed: {len(results)} successful, {len(failed)} failed.")
            st.caption("ℹ️ These are **independent single-asset runs** (each used the full capital) — the "
                       "AVERAGE row is a mean across runs, **not** a combined-portfolio result. "
                       "Equity-only runs may be **unadjusted for corporate actions** depending on how the file was downloaded.")
            st.dataframe(table.style.format(precision=3), width="stretch")
            batch_mod.save_batch_to_db(
                results, st.session_state.get("strategy_label", "Batch Custom"),
                st.session_state.get("indicators", []), code=code, segment=segment,
            )
            st.download_button(
                label="📥 Export Batch Results to CSV",
                data=table.to_csv(index=False).encode("utf-8"),
                file_name="batch_backtest_results.csv",
                mime="text/csv",
                width="stretch",
            )
            if failed:
                with st.expander(f"⚠️ {len(failed)} Files Failed — Click to see details"):
                    st.dataframe(pd.DataFrame(failed), width="stretch")
        else:
            st.error("Batch completed but no files were successfully backtested.")
            if failed:
                st.dataframe(pd.DataFrame(failed), width="stretch")


def render(ctx):
    st.header("🚀 Backtester & Optimizer")
    bt_mode = st.radio("Backtest Mode", ["Single File", "Folder Batch Mode"], horizontal=True)
    st.markdown("---")
    history = get_download_history()
    if bt_mode == "Single File":
        _render_single(ctx, history)
    else:
        _render_batch(ctx, history)

    st.markdown("---")
    with st.expander("📖 How to Use the Backtester & Optimizer — Complete Guide", expanded=False):
        st.markdown(
            """
Before a full backtest, use the **Strategy & Indicator Plotter** to verify indicator calculations.

### 📊 Understanding the Results
| Metric | What It Means |
|--------|---------------|
| **Return [%]** | Total percentage return over the test period |
| **Max. Drawdown [%]** | Worst peak-to-trough decline (lower = better) |
| **Win Rate [%]** | Percentage of trades that were profitable |
| **Sharpe Ratio** | Risk-adjusted return (>1 good, >2 excellent) |
| **Sortino Ratio** | Like Sharpe but penalizes only downside volatility |
| **Calmar Ratio** | Return divided by max drawdown |
| **# Trades** | Total number of completed trades |

### ⚙️ Optimizer
Check the box next to any indicator parameter and enter a range (e.g. `10, 50, 5`). The engine
tests combinations (Optuna Bayesian or exhaustive Grid) to find the best settings.

### 📦 Folder Batch Mode
Point the app to a folder of data files; the engine runs your strategy on each (multi-core) and
shows a comparison table with an AVERAGE row. Failed files are listed separately.

All amounts are in **₹** — configure initial capital in Settings.

### Execute on options
Turn on **Execute on options** to keep the compiled rules as signals on the index or futures
and fill them on expired option premiums (nearest weekly, ATM/ITM/OTM, flat by 15:15).
Point the premium folder at Parquet written for that index. SENSEX and BANKEX use the BSE charge row.
            """
        )
