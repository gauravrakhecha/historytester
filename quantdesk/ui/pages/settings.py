"""Settings page (upstox_app.py:1380-1435)."""
from __future__ import annotations

import math
import os
import re

import pandas as pd
import streamlit as st

from quantdesk.config import DEFAULTS
from quantdesk.core import settings_repo
from quantdesk.costs import india
from quantdesk.ui.pages import settings_rules


def _parse_float(raw: str, label: str, *, min_val: float | None = None, min_inclusive: bool = True,
                 max_val: float | None = None, max_inclusive: bool = True) -> tuple[float | None, str | None]:
    """Parse and range-check a numeric settings input."""
    try:
        val = float(str(raw).strip())
    except (TypeError, ValueError):
        return None, f"{label} must be a valid number."
    if not math.isfinite(val):
        return None, f"{label} must be a finite number."
    if min_val is not None and (val < min_val if min_inclusive else val <= min_val):
        op = ">=" if min_inclusive else ">"
        return None, f"{label} must be {op} {min_val}."
    if max_val is not None and (val > max_val if max_inclusive else val >= max_val):
        op = "<=" if max_inclusive else "<"
        return None, f"{label} must be {op} {max_val}."
    return val, None


def render(ctx):
    st.header("⚙️ Settings & Configuration")
    existing = settings_repo.get_all(force=True)

    with st.form("settings_form"):
        col1, col2 = st.columns(2)
        with col1:
            st.subheader("Backtesting Defaults")
            commission = st.text_input(
                "Brokerage Commission (fraction per trade)",
                value=existing.get("brokerage_commission", "0.0003"),
                help="Used only for flat-commission backtests, when no India charges segment is selected. "
                     "India segment runs ignore this number and use the Charges section below "
                     "(STT, stamp, exchange, SEBI, GST, DP, and broker presets).",
            )
            slippage = st.text_input(
                "Slippage / Spread Penalty (fraction per trade)",
                value=existing.get("slippage", "0.0002"),
                help="Decimal fraction. Adds simulated market impact to every trade. 0.0002 = 0.02%.",
            )
            margin = st.text_input("Margin (e.g. 1.0 for no leverage, 0.2 for 5x)", value=existing.get("brokerage_margin", "1.0"))
            initial_capital = st.text_input("Initial Capital (₹)", value=existing.get("initial_capital", "100000"))
            st.caption(
                "This fraction is the legacy generic mode. It is not applied when the backtester, "
                "batch run, optimizer, or chart terminal uses an India segment. Edit those rates "
                "under India transaction charges."
            )
        with col2:
            st.subheader("Paths & Data Format")
            plot_dir = st.text_input("Plot Save Directory", value=existing.get("plot_dir", "./plots"))
            parquet_data_dir = st.text_input(
                "Parquet Data Directory",
                value=existing.get("parquet_data_dir", ctx.default_parquet_dir),
                help="Default path for all data downloads and bulk operations (Parquet).",
            )
            _fmts = ["Parquet only", "CSV only", "Both"]
            _cur_fmt = existing.get("save_format", "Both")
            save_format = st.selectbox(
                "Download Save Format", _fmts,
                index=_fmts.index(_cur_fmt) if _cur_fmt in _fmts else 2,
                help="What every downloader writes. 'Both' saves .parquet AND .csv.",
            )
            csv_data_dir = st.text_input(
                "CSV Data Directory (optional)",
                value=existing.get("csv_data_dir", ""),
                help="Separate folder for CSV files. Leave blank to save CSVs alongside the Parquet "
                     "files (same folder). Only used when the format includes CSV.",
            )

        st.subheader("Portfolio allocation & fast sweep defaults")
        p1, p2, p3 = st.columns(3)
        alloc_lookback = p1.text_input(
            "Allocation lookback (bars)",
            value=existing.get("alloc_lookback", DEFAULTS["alloc_lookback"]),
            help="HRP / Risk Parity / Min Volatility use this many return bars strictly before each rebalance.",
        )
        sweep_fees = p2.text_input("Sweep fees (fraction)", value=existing.get("sweep_fees", DEFAULTS["sweep_fees"]))
        sweep_slippage = p3.text_input("Sweep slippage (fraction)", value=existing.get("sweep_slippage", DEFAULTS["sweep_slippage"]))
        p4, p5, p6 = st.columns(3)
        sweep_sl_pct = p4.text_input("Sweep stop-loss fraction", value=existing.get("sweep_sl_pct", DEFAULTS["sweep_sl_pct"]))
        sweep_tgt_pct = p5.text_input("Sweep target fraction", value=existing.get("sweep_tgt_pct", DEFAULTS["sweep_tgt_pct"]))
        sweep_rank_by = p6.selectbox(
            "Sweep rank metric",
            ["sharpe", "sortino", "cagr", "calmar", "win_rate", "profit_factor"],
            index=["sharpe", "sortino", "cagr", "calmar", "win_rate", "profit_factor"].index(
                existing.get("sweep_rank_by", DEFAULTS["sweep_rank_by"])
            ) if existing.get("sweep_rank_by", DEFAULTS["sweep_rank_by"]) in
            ["sharpe", "sortino", "cagr", "calmar", "win_rate", "profit_factor"] else 0,
        )
        sweep_init_cash = st.text_input("Sweep initial cash (₹)", value=existing.get("sweep_init_cash", DEFAULTS["sweep_init_cash"]))

        if st.form_submit_button("Save Settings"):
            errors: list[str] = []
            _, err = _parse_float(commission, "Brokerage Commission", min_val=0.0, min_inclusive=True)
            if err:
                errors.append(err)
            _, err = _parse_float(slippage, "Slippage", min_val=0.0, min_inclusive=True)
            if err:
                errors.append(err)
            _, err = _parse_float(margin, "Margin", min_val=0.0, min_inclusive=False, max_val=1.0, max_inclusive=True)
            if err:
                errors.append(err)
            _, err = _parse_float(initial_capital, "Initial Capital", min_val=0.0, min_inclusive=False)
            if err:
                errors.append(err)
            _, err = _parse_float(alloc_lookback, "Allocation lookback", min_val=10.0, max_val=252.0)
            if err:
                errors.append(err)
            _, err = _parse_float(sweep_fees, "Sweep fees", min_val=0.0, max_val=0.05)
            if err:
                errors.append(err)
            _, err = _parse_float(sweep_slippage, "Sweep slippage", min_val=0.0, max_val=0.05)
            if err:
                errors.append(err)
            _, err = _parse_float(sweep_sl_pct, "Sweep stop-loss", min_val=0.0, max_val=0.5)
            if err:
                errors.append(err)
            _, err = _parse_float(sweep_tgt_pct, "Sweep target", min_val=0.0, max_val=1.0)
            if err:
                errors.append(err)
            _, err = _parse_float(sweep_init_cash, "Sweep initial cash", min_val=0.0, min_inclusive=False)
            if err:
                errors.append(err)

            if errors:
                st.error("Invalid settings:\n" + "\n".join(f"- {e}" for e in errors))
            else:
                try:
                    os.makedirs(plot_dir, exist_ok=True)
                    os.makedirs(parquet_data_dir, exist_ok=True)
                    if csv_data_dir:
                        os.makedirs(csv_data_dir, exist_ok=True)
                except OSError as exc:
                    st.error(f"Could not create configured directory: {exc}")
                else:
                    settings_repo.save(
                        {
                            "brokerage_commission": commission,
                            "slippage": slippage,
                            "brokerage_margin": margin,
                            "plot_dir": plot_dir,
                            "parquet_data_dir": parquet_data_dir,
                            "initial_capital": initial_capital,
                            "save_format": save_format,
                            "csv_data_dir": csv_data_dir,
                            "alloc_lookback": alloc_lookback,
                            "sweep_fees": sweep_fees,
                            "sweep_slippage": sweep_slippage,
                            "sweep_sl_pct": sweep_sl_pct,
                            "sweep_tgt_pct": sweep_tgt_pct,
                            "sweep_rank_by": sweep_rank_by,
                            "sweep_init_cash": sweep_init_cash,
                        }
                    )
                    st.success("Settings saved successfully!")

    settings_rules.render_backtest_restore()
    _render_india_charges()
    settings_rules.render_trading_rules()
    settings_rules.render_instrument_rules()
    settings_rules.render_exchange()


def _editor_frame(segments: dict, fields: tuple[str, ...]) -> pd.DataFrame:
    rows = []
    for seg in india.SEGMENTS:
        block = dict(segments.get(seg) or {})
        row = {"segment": seg}
        for field in fields:
            row[field] = str(block.get(field, "0"))
        rows.append(row)
    return pd.DataFrame(rows)


def _blank_slab(value) -> str:
    """Treat missing / NaN slab cells as empty, never the string ``'nan'`` or JSON NaN."""
    if value is None:
        return ""
    try:
        if pd.isna(value):
            return ""
    except (TypeError, ValueError):
        pass
    text = str(value).strip()
    if text.lower() in {"", "[]", "nan", "none", "null", "<na>"}:
        return ""
    return text


def _apply_frame(df: pd.DataFrame, fields: tuple[str, ...]) -> dict:
    out = {}
    for _, row in df.iterrows():
        seg = str(row["segment"])
        out[seg] = {field: str(row[field]).strip() for field in fields}
    return out


def _render_india_charges() -> None:
    """Editable statutory schedules and broker presets. Saved values apply on the next run."""
    st.divider()
    st.subheader("India transaction charges")
    st.caption(
        "Schedules are chosen by the trade date, so a backtest of 2024 still uses the rates "
        "in force then. Broker presets set order brokerage. A broker's DP (₹ per scrip, before GST) "
        "replaces the schedule DP on equity-delivery sells; leave the broker DP blank to use the schedule. "
        "The legacy brokerage fraction above is not used for these runs. "
        "BSE Futures and BSE Options are SENSEX and BANKEX: seeded exchange charge nil on "
        "index futures and ₹3,250 per crore of premium on those options (BSE notice 20240927-37). "
        "NSE Futures and Options are unchanged."
    )
    flash = st.session_state.pop("qd_charge_flash", None)
    if flash:
        st.success(flash)
    if "qd_charge_cfg" not in st.session_state:
        st.session_state["qd_charge_cfg"] = india.load_charge_config()
    if "qd_charge_gen" not in st.session_state:
        st.session_state["qd_charge_gen"] = 0
    cfg = st.session_state["qd_charge_cfg"]
    gen = int(st.session_state["qd_charge_gen"])

    schedules = cfg.setdefault("schedules", [])
    labels = [f"{s.get('effective_from')} ({s.get('id') or 'custom'})" for s in schedules]
    if not labels:
        st.error("No schedules loaded.")
        return
    picked = st.selectbox("Rate schedule", range(len(labels)), format_func=lambda i: labels[i], key=f"sched_pick_{gen}")
    sched = schedules[int(picked)]
    effective = st.text_input(
        "Effective from (YYYY-MM-DD)",
        value=str(sched.get("effective_from") or ""),
        key=f"sched_from_{gen}_{picked}",
    )
    effective_to = st.text_input(
        "Effective to (YYYY-MM-DD, blank = still open)",
        value=str(sched.get("effective_to") or ""),
        key=f"sched_to_{gen}_{picked}",
    )
    rate_df = _editor_frame(sched.get("segments") or {}, india.RATE_FIELDS)
    rate_df["exch_slabs"] = [
        "" if not (sched.get("segments") or {}).get(seg, {}).get("exch_slabs")
        else __import__("json").dumps((sched.get("segments") or {}).get(seg, {}).get("exch_slabs"), separators=(",", ":"))
        for seg in india.SEGMENTS
    ]
    edited_rates = st.data_editor(
        rate_df,
        key=f"sched_grid_{gen}_{picked}",
        hide_index=True,
        width="stretch",
        column_config={
            "segment": st.column_config.TextColumn("Segment", disabled=True),
            "stt_buy": st.column_config.TextColumn("STT buy"),
            "stt_sell": st.column_config.TextColumn("STT sell"),
            "exercise_stt": st.column_config.TextColumn("Exercise STT"),
            "stamp_buy": st.column_config.TextColumn("Stamp (buy)"),
            "exch": st.column_config.TextColumn("Exchange incl. IPFT"),
            "sebi": st.column_config.TextColumn("SEBI"),
            "gst": st.column_config.TextColumn("GST"),
            "dp": st.column_config.TextColumn("DP ₹ / scrip"),
            "exch_slabs": st.column_config.TextColumn("Exchange slabs JSON"),
        },
    )
    st.markdown("**BSE option exchange history**")
    st.caption(
        "These rows replace only the BSE Futures and BSE Options exchange charge between "
        "their dates. NSE rows stay on the schedule above. Slabs are a JSON list of "
        '`{"upto","rate"}`. Leave upto blank on the last slab. '
        "A trade uses the flat options rate unless the backtest passes monthly turnover "
        "and nearest-expiry."
    )
    history_rows = cfg.get("bse_option_schedules") or []
    history_df = pd.DataFrame(history_rows) if history_rows else pd.DataFrame(
        columns=["id", "effective_from", "effective_to", "futures_exch", "options_exch", "exch_slabs", "note"]
    )
    for col in ("id", "effective_from", "effective_to", "futures_exch", "options_exch", "exch_slabs", "note"):
        if col not in history_df.columns:
            history_df[col] = ""
    def _history_slabs(v):
        blank = _blank_slab(v)
        if isinstance(v, str) or blank == "":
            return blank
        try:
            return __import__("json").dumps(v, separators=(",", ":"))
        except (TypeError, ValueError):
            return ""

    history_df["exch_slabs"] = history_df["exch_slabs"].map(_history_slabs)
    edited_history = st.data_editor(
        history_df[["id", "effective_from", "effective_to", "futures_exch", "options_exch", "exch_slabs", "note"]],
        key=f"bse_hist_{gen}",
        hide_index=True,
        num_rows="dynamic",
        width="stretch",
    )

    st.markdown("**Add a schedule** for a new circular. It starts as a copy of this one.")
    add_c1, add_c2 = st.columns([2, 1])
    new_from = add_c1.text_input("New effective date", value="", key=f"new_sched_{gen}", placeholder="2027-04-01")
    add_clicked = add_c2.button("Add schedule", key=f"add_sched_{gen}")
    remove_clicked = st.button("Remove selected schedule", key=f"del_sched_{gen}", disabled=len(schedules) <= 1)

    st.subheader("Broker presets")
    brokers = cfg.setdefault("brokers", {})
    broker_ids = list(brokers.keys())
    broker_pick = st.selectbox(
        "Broker",
        range(len(broker_ids)),
        format_func=lambda i: f"{brokers[broker_ids[i]].get('label')} ({broker_ids[i]})",
        key=f"broker_pick_{gen}",
    )
    bid = broker_ids[int(broker_pick)]
    broker = brokers[bid]
    b1, b2 = st.columns(2)
    broker_label = b1.text_input("Display name", value=str(broker.get("label") or ""), key=f"blabel_{gen}_{bid}")
    broker_dp = b2.text_input(
        "DP ₹ per scrip (blank = use the schedule)",
        value="" if broker.get("dp") is None else str(broker.get("dp")),
        key=f"bdp_{gen}_{bid}",
    )
    bro_df = _editor_frame(broker.get("segments") or {}, ("kind", "cap", "pct"))
    edited_broker = st.data_editor(
        bro_df,
        key=f"broker_grid_{gen}_{bid}",
        hide_index=True,
        width="stretch",
        column_config={
            "segment": st.column_config.TextColumn("Segment", disabled=True),
            "kind": st.column_config.SelectboxColumn("Kind", options=list(india.BROKERAGE_KINDS), required=True),
            "cap": st.column_config.TextColumn("Cap ₹"),
            "pct": st.column_config.TextColumn("Percent of order"),
        },
    )
    nb1, nb2 = st.columns([2, 1])
    new_broker = nb1.text_input("New broker name", value="", key=f"new_broker_{gen}", placeholder="Groww")
    add_broker = nb2.button("Add broker", key=f"add_broker_btn_{gen}")
    drop_broker = st.button("Remove selected broker", key=f"del_broker_{gen}", disabled=len(brokers) <= 1)

    c_save, c_reset, c_export, c_csv = st.columns(4)
    save_clicked = c_save.button("Save charges", type="primary", key=f"save_charges_{gen}")
    reset_clicked = c_reset.button("Reset to defaults", key=f"reset_charges_{gen}")
    c_export.download_button(
        "Export JSON",
        data=india.export_charge_config_json(cfg),
        file_name="india_charges.json",
        mime="application/json",
        key=f"export_charges_{gen}",
    )
    c_csv.download_button(
        "Export rates CSV",
        data=india.export_charge_schedules_csv(cfg),
        file_name="india_charge_schedules.csv",
        mime="text/csv",
        key=f"export_charges_csv_{gen}",
    )
    uploaded = st.file_uploader("Import charges JSON", type=["json"], key=f"import_charges_{gen}")
    import_clicked = st.button("Apply imported JSON", key=f"apply_import_{gen}", disabled=uploaded is None)

    def _commit_editors() -> None:
        old_from = str(sched.get("effective_from") or "")
        sched["effective_from"] = effective.strip()
        sched["effective_to"] = effective_to.strip()
        if str(sched.get("id") or "") == old_from:
            sched["id"] = sched["effective_from"]
        sched["segments"] = _apply_frame(edited_rates, india.RATE_FIELDS)
        if "exch_slabs" in edited_rates.columns:
            import json as _json
            for _, rate_row in edited_rates.iterrows():
                seg_name = str(rate_row["segment"])
                raw_slabs = _blank_slab(rate_row.get("exch_slabs"))
                if raw_slabs in {"", "[]"}:
                    sched["segments"].setdefault(seg_name, {}).pop("exch_slabs", None)
                else:
                    sched["segments"].setdefault(seg_name, {})["exch_slabs"] = _json.loads(raw_slabs)
        import json as _json
        history = []
        for _, hist_row in edited_history.iterrows():
            if not str(hist_row.get("effective_from") or "").strip():
                continue
            item = {
                "id": str(hist_row.get("id") or "").strip(),
                "effective_from": str(hist_row.get("effective_from") or "").strip(),
                "effective_to": str(hist_row.get("effective_to") or "").strip(),
                "futures_exch": str(hist_row.get("futures_exch") or "").strip(),
                "options_exch": str(hist_row.get("options_exch") or "").strip(),
                "note": str(hist_row.get("note") or "").strip(),
            }
            raw_slabs = _blank_slab(hist_row.get("exch_slabs"))
            if raw_slabs not in {"", "[]"}:
                item["exch_slabs"] = _json.loads(raw_slabs)
            history.append(item)
        cfg["bse_option_schedules"] = history
        broker["label"] = broker_label.strip()
        broker["dp"] = broker_dp.strip()
        broker["segments"] = _apply_frame(edited_broker, ("kind", "cap", "pct"))

    if add_clicked:
        _commit_editors()
        stamp = new_from.strip()
        if not stamp:
            st.error("Enter the effective date for the new schedule.")
        elif any(str(s.get("effective_from")) == stamp for s in schedules):
            st.error(f"A schedule already starts on {stamp}.")
        else:
            born = {
                "id": stamp,
                "effective_from": stamp,
                "segments": copy_segments(sched.get("segments") or {}),
            }
            schedules.append(born)
            schedules.sort(key=lambda s: str(s.get("effective_from")))
            st.session_state["qd_charge_gen"] = gen + 1
            st.rerun()
    if remove_clicked and len(schedules) > 1:
        schedules.pop(int(picked))
        st.session_state["qd_charge_gen"] = gen + 1
        st.rerun()
    if add_broker:
        _commit_editors()
        slug = re.sub(r"[^a-z0-9]+", "-", new_broker.strip().lower()).strip("-")
        if not slug:
            st.error("Enter a broker name.")
        elif slug in brokers:
            st.error(f"{slug} already exists.")
        else:
            template = india.default_charge_config()["brokers"]["zerodha"]
            brokers[slug] = {
                "label": new_broker.strip(),
                "dp": template.get("dp", "0"),
                "segments": copy_segments(template.get("segments") or {}),
            }
            st.session_state["qd_charge_gen"] = gen + 1
            st.rerun()
    if drop_broker and len(brokers) > 1:
        brokers.pop(bid, None)
        st.session_state["qd_charge_gen"] = gen + 1
        st.rerun()
    if save_clicked:
        _commit_editors()
        errors = india.save_charge_config(cfg)
        if errors:
            st.error("Charges were not saved:\n" + "\n".join(f"- {e}" for e in errors))
        else:
            st.success("India charges saved. The next backtest, batch, optimizer, and chart run will use them.")
    if reset_clicked:
        st.session_state["qd_charge_cfg"] = india.reset_charge_config()
        st.session_state["qd_charge_gen"] = gen + 1
        st.success("Charges reset to the built-in schedules and Zerodha / Upstox presets.")
        st.rerun()
    if import_clicked and uploaded is not None:
        text = uploaded.getvalue().decode("utf-8")
        data, errors = india.import_charge_config_json(text)
        if errors or data is None:
            st.error("Import failed:\n" + "\n".join(f"- {e}" for e in errors))
        else:
            st.session_state["qd_charge_cfg"] = data
            st.session_state["qd_charge_gen"] = gen + 1
            st.session_state["qd_charge_flash"] = "Imported charges are saved."
            st.rerun()


def copy_segments(segments: dict) -> dict:
    import copy
    return copy.deepcopy(segments)

