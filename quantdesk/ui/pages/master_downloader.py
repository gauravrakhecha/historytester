"""Master Data Downloader & Converter page (upstox_app.py:815-877)."""
from __future__ import annotations

import datetime
import os

import streamlit as st

from quantdesk.brokers.downloader import run_async_download
from quantdesk.core.db import log_download
from quantdesk.data.resample import resample_dataframe
from quantdesk.data.saver import format_summary, primary_path, save_frame
from quantdesk.ui import components as C


def render(ctx):
    st.title("🗃️ Master Data Downloader & Converter")
    st.markdown("**⚡ Async Engine Active** | Downloads comprehensive 1-min data and instantly splits it into customized timeframes.")
    C.render_master_contract_controls(ctx.broker, "master_dl")

    col1, col2 = st.columns([1, 1])
    with col1:
        st.subheader("1. Asset Configuration")
        selected_row = C.render_instrument_selector(
            ctx.master_df, "master", ctx.master_meta, broker=ctx.broker, auth_dict=ctx.auth_dict,
        )
        if selected_row is not None:
            st.code(f"Key: {selected_row['instrument_key']}\nSymbol: {selected_row['tradingsymbol']}\nClass: {selected_row['asset_class']}")

    with col2:
        st.subheader("2. Settings")
        st.checkbox("Sanitize Corporate Actions (Splits, Bonuses, Dividends)", value=True, key="apply_corp_actions")
        today = datetime.date.today()
        from_date = st.date_input("From Date", today - datetime.timedelta(days=365))
        to_date = st.date_input("To Date", today)

        tf_state = C.openalgo_timeframe_state(ctx)
        live_oa = bool(tf_state.get("live"))
        if tf_state.get("caption"):
            st.caption(tf_state["caption"])
        selected_tfs: list[str] = []
        tf_mode = "Specific Timeframes"
        tf_input = "1, 3, 5, 10, 15, 30, 60"
        tf_start, tf_end = 1, 58
        if live_oa:
            options = list(tf_state["options"])
            preferred = [item for item in ("1Minute", "1 Minute") if item in options]
            selected_tfs = st.multiselect(
                "Timeframes",
                options,
                default=preferred or (options[:1] if options else []),
                key="master_oa_timeframes",
            )
        else:
            tf_mode = st.radio("Timeframe Mode", ["Specific Timeframes", "Continuous Range"], horizontal=True)
            if tf_mode == "Specific Timeframes":
                tf_input = st.text_input("Timeframes to Output (comma-separated minutes)", value="1, 3, 5, 10, 15, 30, 60")
            else:
                rc1, rc2 = st.columns(2)
                with rc1:
                    tf_start = st.number_input("Start Range (Mins)", min_value=1, value=1)
                with rc2:
                    tf_end = st.number_input("End Range (Mins)", min_value=1, value=58)

        local_path, csv_dir = C.render_save_folders("master", ctx.default_parquet_dir, "📁 Parquet Base Save Folder")

    if st.button("🚀 Download Master & Extract Timeframes", type="primary", width="stretch"):
        if selected_row is None:
            st.error("❌ Please select an instrument first.")
        elif from_date > to_date:
            st.error("❌ Invalid Date Range.")
        elif live_oa and not selected_tfs:
            st.error("Please select at least one timeframe.")
        else:
            status = st.empty()
            pbar = st.progress(0, text="0% - Starting Download...")
            apply_ca = st.session_state.get("apply_corp_actions", True)
            if live_oa:
                _download_openalgo_timeframes(
                    ctx, selected_row, selected_tfs, from_date, to_date,
                    local_path, csv_dir, apply_ca, status, pbar,
                )
            else:
                _download_resampled_timeframes(
                    ctx, selected_row, tf_mode, tf_input, tf_start, tf_end,
                    from_date, to_date, local_path, csv_dir, apply_ca, status, pbar,
                )


def _download_openalgo_timeframes(ctx, selected_row, intervals, from_date, to_date, local_path, csv_dir, apply_ca, status, pbar):
    """Download each OpenAlgo-supported interval directly (symbol + openalgo exchange)."""
    saved = 0
    frames = []
    total = max(1, len(intervals))
    for idx, interval in enumerate(intervals):
        save_label = str(interval).replace(" ", "")
        status.info(f"⚡ Fetching {selected_row['tradingsymbol']} ({save_label}) from OpenAlgo...")
        result = run_async_download(
            ctx.broker, selected_row, interval, from_date, to_date, ctx.auth_dict,
            C.make_progress(pbar), apply_corp_actions=apply_ca,
        )
        df_hist = result.df
        pbar.progress((idx + 1) / total, text=f"{save_label}: {len(df_hist)} rows")
        if df_hist.empty:
            status.warning(f"No data returned for {save_label}.")
            continue
        actual_from = df_hist["Timestamp"].min().date()
        actual_to = df_hist["Timestamp"].max().date()
        if result.failed_ranges:
            ranges_txt = ", ".join(f"{s} → {e}" for s, e in result.failed_ranges)
            status.warning(
                f"⚠️ {save_label} INCOMPLETE: {len(result.failed_ranges)} range(s) failed ({ranges_txt})."
            )
        safe_sym = selected_row["tradingsymbol"].replace(" ", "_").replace(":", "")
        symbol_dir = os.path.join(local_path, safe_sym)
        os.makedirs(symbol_dir, exist_ok=True)
        filename = f"{safe_sym}_{save_label}_{actual_from}_to_{actual_to}.parquet"
        save_path = os.path.join(symbol_dir, filename)
        written = save_frame(df_hist, save_path, local_path, csv_dir)
        log_download(
            ctx.broker, selected_row["tradingsymbol"], selected_row["instrument_key"],
            save_label, actual_from, actual_to, primary_path(written, save_path),
            corp_actions=1 if apply_ca else 0,
        )
        saved += 1
        frames.append(df_hist)
    if saved:
        status.success(f"🎉 Fully Complete! Generated {saved} timeframe file(s) for each enabled format.")
        st.caption(format_summary(csv_dir))
        st.dataframe(frames[-1].head(), width="stretch")
    else:
        status.error("No data returned. Check limits/date range.")


def _download_resampled_timeframes(ctx, selected_row, tf_mode, tf_input, tf_start, tf_end, from_date, to_date, local_path, csv_dir, apply_ca, status, pbar):
    """Original master path: download 1-minute bars and resample them."""
    if tf_mode == "Specific Timeframes":
        try:
            tfs = [int(x.strip()) for x in tf_input.split(",") if x.strip().isdigit()]
        except ValueError:
            st.error("❌ Invalid timeframes format.")
            st.stop()
    else:
        if tf_start > tf_end:
            st.error("❌ Start range cannot be greater than end range.")
            st.stop()
        tfs = list(range(int(tf_start), int(tf_end) + 1))

    status.info(f"⚡ Fetching Base 1-Minute Data for {selected_row['tradingsymbol']} (Concurrent chunks...)")
    result = run_async_download(
        ctx.broker, selected_row, "1 Minute", from_date, to_date, ctx.auth_dict,
        C.make_progress(pbar), apply_corp_actions=apply_ca,
    )
    df_master = result.df

    if df_master.empty:
        status.error("No data returned. Check limits/date range.")
        return
    actual_from = df_master["Timestamp"].min().date()
    actual_to = df_master["Timestamp"].max().date()
    if result.failed_ranges:
        ranges_txt = ", ".join(f"{s} → {e}" for s, e in result.failed_ranges)
        status.warning(
            f"⚠️ Base data INCOMPLETE: {len(result.failed_ranges)} range(s) failed "
            f"({ranges_txt}). Every resampled timeframe below inherits these gaps."
        )
    else:
        status.success(f"✅ Base Extracted: {len(df_master)} rows. Resampling {len(tfs)} timeframes...")
    safe_sym = selected_row["tradingsymbol"].replace(" ", "_").replace(":", "")
    symbol_dir = os.path.join(local_path, safe_sym)
    os.makedirs(symbol_dir, exist_ok=True)

    for tf in tfs:
        df_resampled = resample_dataframe(df_master, tf)
        filename = f"{safe_sym}_{tf}Min_{actual_from}_to_{actual_to}.parquet"
        save_path = os.path.join(symbol_dir, filename)
        written = save_frame(df_resampled, save_path, local_path, csv_dir)
        log_download(
            ctx.broker, selected_row["tradingsymbol"], selected_row["instrument_key"],
            f"{tf}Minute", actual_from, actual_to, primary_path(written, save_path),
            corp_actions=1 if apply_ca else 0,
        )

    status.success(f"🎉 Fully Complete! Generated {len(tfs)} timeframe files for each enabled format.")
    st.caption(format_summary(csv_dir) + f"  Parquet symbol folder: `{symbol_dir}`")
    st.dataframe(df_master.head(), width="stretch")
