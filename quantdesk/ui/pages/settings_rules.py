"""Settings editors for instrument rows, trading behaviour, and full import/export."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from quantdesk.core import settings_io, settings_repo
from quantdesk.costs import india, instruments
from quantdesk.costs import trading_rules as rules
from quantdesk.config import DEFAULTS


def _blank(value) -> str:
    if value is None or (isinstance(value, float) and value != value):
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def render_trading_rules() -> None:
    st.divider()
    st.subheader("Trading rules")
    st.caption(
        "Session clocks, option defaults, optimiser and walk-forward defaults, "
        "quality and ML gates, and the paper/live risk limits. The legacy slippage "
        "fraction above is still the index-backtest spread. Square-off on an instrument "
        "row overrides the clock here for that underlying."
    )
    cfg = rules.load_trading_rules()
    if "qd_rules_cfg" not in st.session_state:
        st.session_state["qd_rules_cfg"] = cfg
    current = st.session_state["qd_rules_cfg"]
    c1, c2, c3 = st.columns(3)
    fields = [
        ("session_open", "Session open"),
        ("session_close", "Session close"),
        ("square_off", "Square-off / flat"),
        ("daily_bar_close", "Daily bar close"),
        ("closing_auction_end", "Closing auction end"),
        ("options_min_days", "Min days to expiry"),
        ("options_default_strike", "Default strike"),
        ("options_max_strike_steps", "Strike steps in the form"),
        ("options_expiry_series", "Expiry series"),
        ("options_slippage_points", "Option slippage (points)"),
        ("options_max_positions", "Option max positions"),
        ("options_time_bars", "Option time stop (bars)"),
        ("optimizer_n_trials", "Optimiser trials"),
        ("wfo_n_trials", "Walk-forward trials"),
        ("wfo_n_windows", "Walk-forward windows"),
        ("wfo_oos_frac", "Walk-forward OOS fraction"),
        ("kelly_min_trades", "Kelly warmup trades"),
        ("equity_deploy_fraction", "Equity deployed"),
        ("quality_warn", "Quality warn"),
        ("quality_block", "Quality block"),
        ("ml_sample_floor", "ML sample floor"),
        ("ml_holdout_frac", "ML holdout fraction"),
        ("ml_fdr_alpha", "ML FDR alpha"),
        ("live_daily_loss_limit", "Live daily loss ₹"),
        ("live_max_trades", "Live max trades"),
        ("live_max_positions", "Live max positions"),
        ("live_cooldown_seconds", "Live cooldown seconds"),
        ("premium_data_dir", "Premium data folder"),
    ]
    edited = dict(current)
    for i, (key, label) in enumerate(fields):
        column = (c1, c2, c3)[i % 3]
        edited[key] = column.text_input(label, value=_blank(current.get(key, "")), key=f"qd_rule_{key}")
    holidays = current.get("extra_holidays") or []
    edited["extra_holidays"] = [
        part.strip() for part in st.text_input(
            "Extra holidays (comma-separated YYYY-MM-DD)",
            value=", ".join(str(item) for item in holidays),
            key="qd_rule_holidays",
            help="Added on top of the published NSE holiday file. They do not delete a published holiday.",
        ).split(",") if part.strip()
    ]
    robust = dict(current.get("robustness") or {})
    st.markdown("**Robustness thresholds** (read by the robustness panel when that module is present)")
    r1, r2, r3, r4, r5 = st.columns(5)
    boxes = (
        (r1, "min_oos_retention", "Min OOS retention"),
        (r2, "max_drawdown_pct", "Max drawdown %"),
        (r3, "min_trades", "Min trades"),
        (r4, "min_sharpe", "Min Sharpe"),
        (r5, "plateau_score", "Plateau score"),
    )
    for column, key, label in boxes:
        robust[key] = column.text_input(label, value=_blank(robust.get(key, "")), key=f"qd_rob_{key}")
    edited["robustness"] = robust
    edited["version"] = 1
    b1, b2 = st.columns(2)
    if b1.button("Save trading rules", type="primary", key="qd_rules_save"):
        errors = rules.save_trading_rules(edited)
        if errors:
            st.error("Trading rules were not saved:\n" + "\n".join(f"- {e}" for e in errors))
        else:
            st.session_state["qd_rules_cfg"] = rules.load_trading_rules()
            st.success("Trading rules saved. The next run in this session uses them.")
    if b2.button("Restore trading-rule defaults", key="qd_rules_reset"):
        st.session_state["qd_rules_cfg"] = rules.reset_trading_rules()
        st.success("Trading rules restored.")
        st.rerun()


def _rules_frame(rows: list[dict]) -> pd.DataFrame:
    frame = pd.DataFrame(rows)
    for col in instruments.COLUMNS:
        if col not in frame.columns:
            frame[col] = ""
    frame = frame[list(instruments.COLUMNS)]
    frame["verified"] = frame["verified"].map(lambda v: bool(v) if not isinstance(v, str) else v.strip().lower() in {"1", "true", "yes"})
    return frame


def render_instrument_rules() -> None:
    st.divider()
    flash = st.session_state.pop("qd_instr_flash", None)
    if flash:
        st.success(flash)
    st.subheader("Instrument reference")
    st.caption(instruments.ATTRIBUTION)
    st.caption(
        "One row per underlying, exchange and segment. Add a row when a lot, expiry weekday "
        "or strike step changes, or to introduce a symbol such as MIDCPNIFTY. "
        "Blank cells mean this row does not set that field. Expiry-from and expiry-to "
        "are the contract window a lot applies to. Futures and options can differ. "
        "OpenAlgo status is that project's flag and stays separate. QuantDesk verified "
        "is your own mark. Neither one replaces the date-specific circular check."
    )
    if "qd_instr_cfg" not in st.session_state:
        st.session_state["qd_instr_cfg"] = instruments.load_instrument_rules()
    cfg = st.session_state["qd_instr_cfg"]
    rows = list(cfg.get("rows") or [])
    names = []
    for row in rows:
        name = str(row.get("underlying") or "")
        if name and name not in names:
            names.append(name)
    choice = st.selectbox("Show", ["All"] + names, key="qd_instr_filter")
    visible = rows if choice == "All" else [row for row in rows if row.get("underlying") == choice]
    shown = _rules_frame(visible) if visible else _rules_frame([dict.fromkeys(instruments.COLUMNS, "")])
    if visible:
        shown.insert(0, "delete", False)
    edited = st.data_editor(
        shown,
        key=f"qd_instr_grid_{choice}",
        hide_index=True,
        num_rows="dynamic",
        width="stretch",
        column_config={
            "delete": st.column_config.CheckboxColumn("Delete"),
            "segment": st.column_config.SelectboxColumn("Segment", options=["Futures", "Options"]),
            "weekly_expiry": st.column_config.SelectboxColumn(
                "Weekly expiry", options=["", "MON", "TUE", "WED", "THU", "FRI", "NONE"],
            ),
            "monthly_expiry": st.column_config.SelectboxColumn(
                "Monthly expiry", options=["", "MON", "TUE", "WED", "THU", "FRI", "NONE"],
            ),
            "charge_segment": st.column_config.SelectboxColumn(
                "Charge segment", options=[""] + list(india.SEGMENTS) + ["SENSEX", "BANKEX", "SENSEX Futures", "BANKEX Futures"],
            ),
            "verified": st.column_config.CheckboxColumn("QuantDesk verified"),
            "openalgo_status": st.column_config.TextColumn("OpenAlgo status", disabled=True),
        },
    )
    a1, a2, a3 = st.columns(3)
    if a1.button("Add row", key="qd_instr_add"):
        fresh = dict.fromkeys(instruments.COLUMNS, "")
        fresh.update({
            "underlying": "MIDCPNIFTY",
            "exchange": "NFO",
            "segment": "Options",
            "effective_from": "2024-01-01",
            "lot_size": "50",
            "weekly_expiry": "MON",
            "monthly_expiry": "MON",
            "strike_step": "25",
            "tick_size": "0.05",
            "session_open": "09:15",
            "session_close": "15:30",
            "square_off": "15:15",
            "charge_segment": "Options",
            "verified": False,
            "openalgo_status": "unverified",
            "notes": "Added in Settings",
        })
        rows.append(fresh)
        cfg["rows"] = rows
        st.session_state["qd_instr_cfg"] = cfg
        st.rerun()
    if a2.button("Save instrument rows", type="primary", key="qd_instr_save"):
        kept = []
        if choice != "All":
            kept = [row for row in rows if row.get("underlying") != choice]
        incoming = edited.to_dict(orient="records")
        for record in incoming:
            if record.get("delete"):
                continue
            record.pop("delete", None)
            if not str(record.get("underlying") or "").strip():
                continue
            kept.append(record)
        proposed = {"version": 1, "attribution": instruments.ATTRIBUTION, "rows": kept}
        errors = instruments.save_instrument_rules(proposed)
        if errors:
            st.error("Instrument rows were not saved:\n" + "\n".join(f"- {e}" for e in errors[:30]))
        else:
            st.session_state["qd_instr_cfg"] = instruments.load_instrument_rules()
            st.success("Instrument rows saved. Lot, expiry, strike and square-off lookups use them now.")
    if a3.button("Restore instrument defaults", key="qd_instr_reset"):
        st.session_state["qd_instr_cfg"] = instruments.reset_instrument_rules()
        st.success("Instrument rows restored to the OpenAlgo seed.")
        st.rerun()
    st.download_button(
        "Export instrument CSV",
        data=instruments.export_instrument_csv(cfg),
        file_name="instrument_rules.csv",
        mime="text/csv",
        key="qd_instr_csv",
    )
    uploaded = st.file_uploader("Import instrument CSV", type=["csv"], key="qd_instr_upload")
    if st.button("Apply instrument CSV", key="qd_instr_apply", disabled=uploaded is None):
        data, errors = instruments.import_instrument_csv(uploaded.getvalue().decode("utf-8"))
        if errors or data is None:
            st.error("Import failed:\n" + "\n".join(f"- {e}" for e in errors[:30]))
        else:
            st.session_state["qd_instr_cfg"] = data
            st.session_state["qd_instr_flash"] = "Instrument CSV saved."
            st.rerun()


def render_backtest_restore() -> None:
    if st.button("Restore backtest default numbers and paths", key="qd_defaults_restore"):
        settings_repo.save({key: DEFAULTS[key] for key in DEFAULTS})
        st.success("Brokerage fraction, slippage, margin, capital and data paths restored. Reload the page to see them.")


def render_exchange() -> None:
    st.divider()
    flash = st.session_state.pop("qd_settings_flash", None)
    if flash:
        st.success(flash)
    notes = st.session_state.pop("qd_settings_notes", None)
    if notes:
        st.info(notes)
    st.subheader("Import / export all settings")
    st.caption(
        "JSON covers backtest defaults, charges, instrument rows and trading rules. "
        "API keys, tokens, passwords and broker host URLs are left out and ignored on import."
    )
    st.download_button(
        "Export all settings JSON",
        data=settings_io.export_all_settings_json(),
        file_name="quantdesk_settings.json",
        mime="application/json",
        key="qd_all_export",
    )
    uploaded = st.file_uploader("Import all settings JSON", type=["json"], key="qd_all_upload")
    if st.button("Apply settings JSON", key="qd_all_apply", disabled=uploaded is None):
        data, notes = settings_io.import_all_settings_json(uploaded.getvalue().decode("utf-8"))
        if data is None:
            st.error("Import failed:\n" + "\n".join(f"- {e}" for e in notes))
        else:
            st.session_state.pop("qd_charge_cfg", None)
            st.session_state.pop("qd_instr_cfg", None)
            st.session_state.pop("qd_rules_cfg", None)
            st.session_state["qd_settings_flash"] = "Settings imported."
            if notes:
                st.session_state["qd_settings_notes"] = "\n".join(notes)
            st.rerun()
