"""
Backtest Results database browser + leaderboard page (upstox_app.py:2909-3002, extended).

v5 (#6): cross-run comparison/leaderboard (multiselect → side-by-side metrics + overlaid equity
curves), and the per-run inspector now shows a plain-language, green/amber/red interpretation
instead of a raw ``st.json`` dump. The legacy detailed-config view and delete are preserved.
"""
from __future__ import annotations

import json

import pandas as pd
import streamlit as st

from quantdesk.core.db import connect
from quantdesk.viz.charts import equity_overlay

# (metric_key, label, good>=, amber>=, higher_is_better)
_THRESHOLDS = [
    ("sharpe_ratio", "Sharpe", 1.0, 0.5, True),
    ("sqn", "SQN", 2.5, 1.6, True),
    ("profit_factor", "Profit Factor", 1.5, 1.0, True),
    ("win_rate_pct", "Win Rate %", 50, 40, True),
    ("max_drawdown_pct", "Max Drawdown %", -20, -40, False),  # closer to 0 is better
]


def _badge(metric_key, value, good, amber, higher_is_better) -> str:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return "⚪ n/a"
    if higher_is_better:
        emoji = "🟢" if v >= good else ("🟡" if v >= amber else "🔴")
    else:  # for drawdown: -10 is better than -50; "good" = -20 (>= -20 is fine)
        emoji = "🟢" if v >= good else ("🟡" if v >= amber else "🔴")
    return f"{emoji} {v:g}"


def _equity_series_from_json(blob) -> pd.Series | None:
    if not blob:
        return None
    try:
        data = json.loads(blob)
        if not data:
            return None
        pairs = list(data.items()) if isinstance(data, dict) else data
        idx = pd.to_datetime([d for d, _ in pairs])
        return pd.Series([float(v) for _, v in pairs], index=idx).sort_index()
    except Exception:
        return None


def _initial_capital_from_stats(blob) -> float | None:
    try:
        data = json.loads(blob) if blob else {}
        for key in ("Initial Capital [₹]", "Initial Capital [$]", "initial_capital", "ending_equity"):
            if isinstance(data, dict) and key in data and key != "ending_equity":
                v = float(data[key])
                return v if v > 0 else None
    except Exception:
        pass
    return None


def reconcile_gross_net(return_pct, net_return_pct, total_charges, initial_capital):
    """Return (gross, net) for display.

    Runs saved before this fix stored the engine's ``Return [%]`` (already NET of in-sim India
    charges) in ``return_pct``, so the stored value sits on the net figure even though charges
    were recorded. Legacy ``return_pct`` may also be rounded more coarsely than 3 dp, so a
    stored value that is closer to net than to the charge-adjusted gross is treated as legacy
    and rebuilt as gross = net + charges/capital. New rows already store gross and are left
    unchanged.
    """
    def _f(v):
        try:
            if v is None or pd.isna(v):
                return None
            return float(v)
        except (TypeError, ValueError):
            return None
    gross, net, ch = _f(return_pct), _f(net_return_pct), _f(total_charges)
    if net is None:
        return gross, None
    if gross is None:
        gross = net
    cap = _f(initial_capital)
    if ch and abs(ch) > 0 and cap and cap > 0:
        reconstructed = net + ch / cap * 100.0
        # Legacy rows stored net (possibly rounded) in return_pct; new rows stored gross.
        if abs(gross - net) < abs(gross - reconstructed):
            gross = reconstructed
    return gross, net


def comparison_table_for_display(comp: pd.DataFrame, metric_cols) -> pd.DataFrame:
    """Transpose selected-run metrics and stringify cells for Arrow-safe display.

    After ``.T``, each run column mixes labels (strategy/symbol/timeframe) with numbers, which
    makes Streamlit/PyArrow emit mixed-type conversion warnings. Casting every cell to string
    keeps the comparison readable and the conversion clean.
    """
    view = comp[[c for c in metric_cols if c in comp.columns]].T
    return view.fillna("").astype(str)


def _trades_from_json(blob) -> pd.DataFrame | None:
    if not blob:
        return None
    try:
        rows = json.loads(blob)
        df = pd.DataFrame(rows)
        return df if not df.empty else None
    except Exception:
        return None


def render(ctx):
    st.header("📊 Backtest Results Database")
    with connect() as conn:
        try:
            df = pd.read_sql_query(
                "SELECT id, strategy_name, symbol, timeframe, return_pct, net_return_pct, "
                "max_drawdown_pct, win_rate_pct, num_trades, sharpe_ratio, sqn, profit_factor, "
                "buy_hold_return_pct, quality_score, total_charges, created_at "
                "FROM backtests ORDER BY created_at DESC",
                conn,
            )
        except Exception:
            st.info("No backtests run yet.")
            return

        if df.empty:
            st.info("No backtests run yet.")
            return

        # Legacy rows stored the net (charge-inclusive) engine return in return_pct; rebuild gross.
        caps = {}
        with connect() as c0:
            for rid, fs in c0.execute("SELECT id, full_stats FROM backtests").fetchall():
                caps[int(rid)] = _initial_capital_from_stats(fs)
        if "net_return_pct" in df.columns:
            fixed = [
                reconcile_gross_net(r.get("return_pct"), r.get("net_return_pct"), r.get("total_charges"),
                                    caps.get(int(r["id"])))
                for _, r in df.iterrows()
            ]
            df["return_pct"] = [g for g, _ in fixed]

        for col in df.select_dtypes(include=["float"]).columns:
            df[col] = df[col].round(3)
        st.dataframe(df, width="stretch", height=360)

        # --- #6 Leaderboard / cross-run comparison ---
        st.subheader("🏆 Compare Runs")
        run_opts = {f"#{r.id} | {r.strategy_name} | {r.symbol} {r.timeframe} | ret {r.return_pct}%": int(r.id)
                    for _, r in df.iterrows()}
        picked = st.multiselect("Select runs to compare", list(run_opts.keys()),
                                default=list(run_opts.keys())[: min(3, len(run_opts))])
        picked_ids = [run_opts[p] for p in picked]
        if picked_ids:
            comp = df[df["id"].isin(picked_ids)].set_index("id")
            metric_cols = ["strategy_name", "symbol", "timeframe", "return_pct", "net_return_pct",
                           "buy_hold_return_pct", "max_drawdown_pct", "win_rate_pct", "sharpe_ratio",
                           "sqn", "profit_factor", "num_trades", "quality_score", "total_charges"]
            st.dataframe(comparison_table_for_display(comp, metric_cols), width="stretch")

            curves = {}
            with connect() as c2:
                for rid in picked_ids:
                    row = c2.execute("SELECT equity_curve_json FROM backtests WHERE id=?", (rid,)).fetchone()
                    s = _equity_series_from_json(row[0] if row else None)
                    if s is not None:
                        curves[f"#{rid}"] = s
            if curves:
                st.plotly_chart(equity_overlay(curves), width="stretch", key="results_compare_equity")
            else:
                st.caption("No stored equity curves for the selected runs (run new backtests to populate).")

        # --- per-run inspector (plain-language interpretation) ---
        st.subheader("🔍 Inspect a Specific Run")
        run_labels = [f"#{row.id} | {row.strategy_name} | {row.symbol} | {row.timeframe} | Return: {row.return_pct}%"
                      for _, row in df.iterrows()]
        sel_idx = st.selectbox("Select Run", range(len(run_labels)), format_func=lambda x: run_labels[x])
        run = df.iloc[sel_idx]
        run_id = int(run["id"])

        st.markdown("##### How healthy is this run?")
        cols = st.columns(len(_THRESHOLDS))
        for col, (key, label, good, amber, hib) in zip(cols, _THRESHOLDS):
            col.metric(label, _badge(key, run.get(key), good, amber, hib))
        st.caption("🟢 healthy · 🟡 caution · 🔴 warning. Rules of thumb: Sharpe >1 good / >2 excellent; "
                   "SQN >2.5 good; Profit Factor >1.5; keep Max Drawdown shallow.")
        if run.get("net_return_pct") is not None and not pd.isna(run.get("net_return_pct")):
            gross, net = run.get("return_pct"), run.get("net_return_pct")
            bh = run.get("buy_hold_return_pct")
            msg = f"After real India charges, this run returned **{net:g}%** (gross {gross:g}%)."
            if bh is not None and not pd.isna(bh):
                verdict = "beat" if (net or 0) > (bh or 0) else "trailed"
                msg += f" It **{verdict}** buy & hold ({bh:g}%)."
            st.info(msg)
        if (run.get("num_trades") or 0) < 30:
            st.warning("⚠️ Fewer than 30 trades — treat these metrics as small-sample/noisy.")

        with connect() as conn2:
            res = conn2.execute(
                "SELECT strategy_config, dataset_hash, config_hash, strategy_hash, code_hash, segment, "
                "equity_curve_json, trades_json "
                "FROM backtests WHERE id=?", (run_id,)
            ).fetchone()

        # --- per-run equity curve + India tax breakdown export ---
        st.markdown(f"##### 📈 Equity curve — run #{run_id}")
        eq_series = _equity_series_from_json(res[6] if res else None)
        if eq_series is not None and len(eq_series):
            st.plotly_chart(equity_overlay({f"#{run_id}": eq_series}), width="stretch", key=f"results_run_equity_{run_id}")
        else:
            st.caption(
                "No stored equity curve for this run — it predates equity-curve storage or the curve "
                "could not be saved. Run a new backtest to populate it."
            )
        trades_saved = _trades_from_json(res[7] if res else None)
        if trades_saved is not None:
            try:
                from quantdesk.backtest import metrics as _metrics
                tax_df = _metrics.tax_breakdown(trades_saved, (res[5] if res else None) or "Equity Intraday")
                st.download_button(
                    label="🧾 India Tax Breakdown (CSV)",
                    data=tax_df.to_csv(index=False).encode("utf-8"),
                    file_name=f"india_tax_breakdown_run_{run_id}.csv",
                    mime="text/csv",
                    key=f"results_tax_csv_{run_id}",
                    help="Per-trade STT / stamp / exchange / SEBI / brokerage / GST with gross vs net P&L.",
                )
            except Exception as _e:  # noqa: BLE001 - export must never crash the page
                st.caption(f"Tax export unavailable: {_e}")
        else:
            st.caption(
                "🧾 India Tax Breakdown (CSV) unavailable — this run has no saved trade log "
                "(runs saved before trade-log storage, or runs with no trades)."
            )

        if res:
            with st.expander("🛠️ Strategy configuration & reproducibility", expanded=False):
                h1, h2 = st.columns(2)
                h1.caption(f"segment: `{res[5]}`")
                h1.caption(f"dataset_hash: `{res[1]}`  ·  code_hash: `{res[4]}`")
                h2.caption(f"config_hash: `{res[2]}`  ·  strategy_hash: `{res[3]}`")
                if res[0]:
                    try:
                        config = json.loads(res[0])
                        if config.get("indicators"):
                            st.markdown("**Indicators:** " + ", ".join(
                                f"{i['name']} ({i['type']})" for i in config["indicators"]))
                        for label, key in [("Buy", "buy_rules"), ("Sell", "sell_rules"), ("No-Trade", "no_trade_rules")]:
                            if config.get(key):
                                st.markdown(f"**{label} rules:**")
                                for r in config[key]:
                                    v2 = r["var2"] if not r.get("is_num") else f"_{r['var2']}_"
                                    st.markdown(f"- {r.get('logic', 'IF')} {r['var1']} {r['operator']} {v2}")
                        rm = config.get("risk_management", {})
                        if rm:
                            st.markdown(f"**Direction:** {rm.get('strat_dir', 'Long Only')} · **Risk:** {rm.get('mode', 'N/A')}")
                    except Exception:
                        st.warning("Could not parse stored strategy config.")

        st.markdown("---")
        st.subheader("🗑️ Manage Results")
        # default the delete target to the run currently being inspected above
        delete_id = st.number_input("Run ID to delete", min_value=1, step=1, value=int(run_id))
        confirm = st.checkbox(
            f"Yes, permanently delete run #{int(delete_id)} — this cannot be undone.",
            key=f"confirm_delete_run_{run_id}")
        if st.button("Delete Run", type="primary", disabled=not confirm):
            try:
                with connect() as conn3:
                    cur = conn3.execute("DELETE FROM backtests WHERE id=?", (int(delete_id),))
                    deleted = cur.rowcount
                if deleted:
                    st.success(f"Run #{int(delete_id)} deleted.")
                    st.rerun()
                else:
                    st.warning(f"No run with ID #{int(delete_id)} — nothing deleted.")
            except Exception as e:
                st.error(f"Failed to delete: {e}")
