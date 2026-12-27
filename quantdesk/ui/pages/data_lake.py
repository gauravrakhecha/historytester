"""Data Lake page — ingest, coverage, corporate actions, aliases, universes, scans."""
from __future__ import annotations

import os
from datetime import date

import pandas as pd
import streamlit as st

from quantdesk.config import DATALAKE_DIR
from quantdesk.core.db import get_download_history
from quantdesk.data.lake.api import DataLake


def _alias_isin_map(lake: DataLake, exchange: str) -> dict:
    """Symbol → ISIN from lake aliases, then the cached master contract."""
    mapping: dict[str, str] = {}
    aliases = lake.aliases()
    if aliases is not None and not aliases.empty:
        exch = str(exchange or "NSE").upper()
        for _, row in aliases.iterrows():
            sym = str(row.get("symbol") or "").strip().upper()
            isin = str(row.get("isin") or "").strip()
            if not sym or not isin:
                continue
            row_ex = str(row.get("exchange") or exch).upper()
            if row_ex == exch or sym not in mapping:
                mapping[sym] = isin
    return mapping


def render(ctx):
    st.title("🦆 Data Lake")
    st.markdown(
        "ISIN-keyed DuckDB catalog over partitioned Parquet. Symbol renames and dual "
        "NSE/BSE listings map to one security; delisted names stay in the lake so "
        "backtests can avoid survivorship bias."
    )

    default_root = str(DATALAKE_DIR)
    root = st.text_input("Lake directory", value=st.session_state.get("datalake_root", default_root), key="datalake_root_input")
    st.session_state["datalake_root"] = root
    lake = DataLake(root)
    flash = st.session_state.pop("lake_ingest_flash", None)
    if flash:
        kind, message = flash if isinstance(flash, (tuple, list)) and len(flash) == 2 else ("success", str(flash))
        if kind == "error":
            st.error(message)
        elif kind == "warning":
            st.warning(message)
        else:
            st.success(message)
    summary = lake.summary()
    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric("Instruments", summary["instruments"])
    c2.metric("Delisted kept", summary["delisted"])
    c3.metric("Bars", f"{summary['bars']:,}")
    c4.metric("ISINs with bars", summary["isins_with_bars"])
    c5.metric("Universes", summary["universes"])
    st.caption(f"Lake root: `{summary['root']}` (gitignored)")

    tab_ingest, tab_cov, tab_ca, tab_alias, tab_univ, tab_scan = st.tabs(
        ["Ingest / Sync", "Coverage & Gaps", "Corporate Actions", "Symbol Aliases", "Universes", "Cross-section Scan"]
    )

    with tab_ingest:
        st.subheader("Incremental ingest")
        src = st.radio(
            "Source",
            ["Local Parquet/CSV folder", "Bhavcopy CSV", "QuantDesk download log"],
            horizontal=True,
            key="lake_ingest_src",
        )
        exchange = st.selectbox("Exchange", ["NSE", "BSE"], key="lake_ingest_exch")
        if src == "Local Parquet/CSV folder":
            folder = st.text_input("Folder", value=ctx.default_parquet_dir, key="lake_folder")
            if st.button("Ingest folder", type="primary", key="lake_ingest_folder"):
                if folder and os.path.isdir(folder):
                    isin_map = _alias_isin_map(lake, exchange)
                    with st.spinner("Upserting bars into the lake…"):
                        result = lake.ingest.ingest_folder(folder, exchange=exchange, isin_map=isin_map)
                    msg = f"Ingested {result['files']} file(s), {result['rows_upserted']} row upserts."
                    if result["failed"]:
                        st.session_state["lake_ingest_flash"] = (
                            "warning",
                            f"{msg} {len(result['failed'])} file(s) failed.",
                        )
                        st.session_state["lake_ingest_failed"] = result["failed"]
                    else:
                        st.session_state["lake_ingest_flash"] = ("success", msg)
                        st.session_state.pop("lake_ingest_failed", None)
                    st.rerun()
                else:
                    st.error("Folder not found.")
        elif src == "Bhavcopy CSV":
            uploaded = st.file_uploader("NSE/BSE Bhavcopy CSV", type=["csv"], key="lake_bhav_up")
            path = st.text_input("Or local Bhavcopy path", key="lake_bhav_path")
            trade_date = st.date_input("Trade date (if the file has no TIMESTAMP)", value=date.today(), key="lake_bhav_dt")
            if st.button("Ingest Bhavcopy", type="primary", key="lake_ingest_bhav"):
                target = None
                if uploaded is not None:
                    tmp = os.path.join(root, "_upload_bhav.csv")
                    os.makedirs(root, exist_ok=True)
                    with open(tmp, "wb") as fh:
                        fh.write(uploaded.getvalue())
                    target = tmp
                elif path:
                    target = path
                if not target or not os.path.isfile(target):
                    st.error("Provide a Bhavcopy CSV.")
                else:
                    with st.spinner("Parsing Bhavcopy…"):
                        result = lake.ingest.ingest_bhavcopy(target, exchange=exchange, trade_date=trade_date)
                    st.session_state["lake_ingest_flash"] = (
                        "success",
                        f"Upserted {result['rows_upserted']} bars from Bhavcopy.",
                    )
                    st.rerun()
        else:
            st.caption("Reads files already downloaded through the Upstox / OpenAlgo adapters.")
            if st.button("Sync from download log", type="primary", key="lake_sync_log"):
                hist = get_download_history()
                rows = hist.to_dict(orient="records") if hist is not None and not hist.empty else []
                with st.spinner("Syncing downloaded files…"):
                    result = lake.ingest.ingest_download_log(rows, exchange=exchange)
                msg = f"Synced {result['files']} logged file(s), {result['rows_upserted']} row upserts."
                if result["failed"]:
                    st.session_state["lake_ingest_flash"] = (
                        "warning",
                        f"{msg} {len(result['failed'])} file(s) failed.",
                    )
                    st.session_state["lake_ingest_failed"] = result["failed"]
                else:
                    st.session_state["lake_ingest_flash"] = ("success", msg)
                    st.session_state.pop("lake_ingest_failed", None)
                st.rerun()

        failed_rows = st.session_state.get("lake_ingest_failed")
        if failed_rows:
            st.dataframe(pd.DataFrame(failed_rows), width="stretch")

        st.divider()
        st.subheader("Register / update an instrument")
        i1, i2, i3 = st.columns(3)
        isin = i1.text_input("ISIN", key="lake_reg_isin")
        symbol = i2.text_input("Symbol", key="lake_reg_sym")
        name = i3.text_input("Name", key="lake_reg_name")
        s1, s2, s3 = st.columns(3)
        sector = s1.text_input("Sector", key="lake_reg_sector")
        industry = s2.text_input("Industry", key="lake_reg_ind")
        listing = s3.date_input("Listing date", value=date(2000, 1, 1), key="lake_reg_list")
        dcol, bcol = st.columns(2)
        delisted = dcol.checkbox("Delisted", key="lake_reg_del_flag")
        delist_dt = dcol.date_input("Delisting date", value=date.today(), key="lake_reg_del_dt") if delisted else None
        if bcol.button("Save instrument", key="lake_reg_save"):
            if not isin:
                st.error("ISIN is required.")
            else:
                lake.upsert_instrument(
                    isin,
                    name=name,
                    sector=sector,
                    industry=industry,
                    listing_date=listing,
                    delisting_date=delist_dt,
                    primary_exchange=exchange,
                    symbol=symbol or None,
                    exchange=exchange,
                )
                st.success(f"Saved {isin}.")

    with tab_cov:
        tf = st.selectbox("Timeframe", ["1d", "1m", "5m", "15m"], key="lake_cov_tf")
        cov = lake.coverage(timeframe=tf)
        if cov.empty:
            st.info("No bars in the lake yet. Ingest a folder or Bhavcopy first.")
        else:
            st.dataframe(cov, width="stretch")
            gaps = cov[cov["missing_sessions"] > 0] if "missing_sessions" in cov.columns else cov.iloc[0:0]
            st.caption(f"{len(gaps)} series have missing NSE sessions inside their span.")

    with tab_ca:
        st.subheader("Add corporate action")
        a1, a2, a3 = st.columns(3)
        ca_isin = a1.text_input("ISIN", key="lake_ca_isin")
        ca_type = a2.selectbox("Type", ["SPLIT", "BONUS", "DIVIDEND", "MERGER", "DEMERGER"], key="lake_ca_type")
        ca_ex = a3.date_input("Ex-date", value=date.today(), key="lake_ca_ex")
        r1, r2 = st.columns(2)
        ca_ratio = r1.text_input("Ratio (e.g. 2:1 or 1:1)", key="lake_ca_ratio")
        ca_amt = r2.number_input("Amount (dividend ₹)", min_value=0.0, value=0.0, key="lake_ca_amt")
        if st.button("Add action", key="lake_ca_add"):
            if not ca_isin:
                st.error("ISIN is required.")
            else:
                lake.add_corporate_action(
                    ca_isin, ca_ex, ca_type, ratio=ca_ratio or None, amount=ca_amt or None
                )
                st.success("Corporate action stored. Adjusted queries apply it backward.")
        actions = lake.corporate_actions()
        if actions.empty:
            st.info("No corporate actions recorded.")
        else:
            st.dataframe(actions, width="stretch")

        st.subheader("Raw vs adjusted preview")
        preview_isin = st.text_input("Preview ISIN", key="lake_ca_preview")
        if preview_isin:
            raw = lake.load_bars(isins=[preview_isin], adjusted=False)
            adj = lake.load_bars(isins=[preview_isin], adjusted=True, adjust_dividends=True)
            if raw.empty:
                st.info("No bars for that ISIN.")
            else:
                actions = lake.corporate_actions(preview_isin)
                if not actions.empty:
                    ex = pd.to_datetime(actions.iloc[0]["ex_date"])
                    window = (pd.to_datetime(raw["timestamp"]) >= ex - pd.Timedelta(days=12)) & (
                        pd.to_datetime(raw["timestamp"]) <= ex + pd.Timedelta(days=12)
                    )
                    raw_view, adj_view = raw.loc[window], adj.loc[window]
                    if raw_view.empty:
                        raw_view, adj_view = raw.tail(8), adj.tail(8)
                    st.caption(f"Bars around first ex-date {ex.date()}.")
                else:
                    raw_view, adj_view = raw.tail(8), adj.tail(8)
                st.write("Raw")
                st.dataframe(raw_view, width="stretch")
                st.write("Adjusted")
                st.dataframe(adj_view, width="stretch")

    with tab_alias:
        st.subheader("Symbol history")
        al_isin = st.text_input("ISIN", key="lake_al_isin")
        al_sym = st.text_input("Symbol / alias", key="lake_al_sym")
        al_ex = st.selectbox("Exchange", ["NSE", "BSE"], key="lake_al_ex")
        al_from = st.date_input("Valid from", value=date(2000, 1, 1), key="lake_al_from")
        al_to = st.text_input("Valid to (YYYY-MM-DD, blank = current)", key="lake_al_to")
        al_reason = st.text_input("Reason", value="rename", key="lake_al_reason")
        if st.button("Save alias", key="lake_al_save"):
            if not al_isin or not al_sym:
                st.error("ISIN and symbol are required.")
            else:
                lake.add_alias(
                    al_isin,
                    al_sym,
                    exchange=al_ex,
                    valid_from=al_from,
                    valid_to=al_to or None,
                    reason=al_reason,
                )
                st.success(f"{al_sym} → {al_isin}")
        aliases = lake.aliases()
        if aliases.empty:
            st.info("No aliases yet.")
        else:
            st.dataframe(aliases, width="stretch")
        lookup = st.text_input("Resolve ticker to ISIN", key="lake_al_lookup")
        if lookup:
            resolved = lake.resolve_isin(lookup, exchange=al_ex)
            st.write(resolved or "No mapping found.")

    with tab_univ:
        if st.button("Seed NIFTY 50 and NIFTY BANK universes", key="lake_seed_univ"):
            lake.seed_index_universes()
            st.success("Seeded index universes from config symbol lists.")
        uname = st.text_input("Universe name", value="My Watchlist", key="lake_un_name")
        members = st.text_area("Members (symbols or ISINs, one per line)", key="lake_un_members")
        uf, ut = st.columns(2)
        u_from = uf.date_input("Effective from", value=date(2000, 1, 1), key="lake_un_from")
        u_to_raw = ut.text_input("Effective to (optional)", key="lake_un_to")
        if st.button("Save universe", key="lake_un_save"):
            names = [ln.strip() for ln in members.splitlines() if ln.strip()]
            n = lake.define_universe(uname, names, effective_from=u_from, effective_to=u_to_raw or None)
            st.success(f"Saved {n} members to {uname}.")
        listed = lake.list_universes()
        if listed.empty:
            st.info("No universes defined.")
        else:
            st.dataframe(listed, width="stretch")
            pick = st.selectbox("Inspect universe", listed["name"].tolist(), key="lake_un_pick")
            as_of = st.date_input("Point-in-time as of", value=date.today(), key="lake_un_asof")
            st.dataframe(lake.universe_members(pick, as_of=as_of), width="stretch")

    with tab_scan:
        st.subheader("DuckDB cross-sectional scan")
        as_of = st.date_input("As of", value=date.today(), key="lake_scan_asof")
        adjusted = st.checkbox("Use corporate-action-adjusted prices", value=True, key="lake_scan_adj")
        top = st.number_input("Top N by close", min_value=5, max_value=500, value=20, key="lake_scan_top")
        if st.button("Run scan", type="primary", key="lake_scan_run"):
            snap = lake.cross_section(as_of, adjusted=adjusted)
            if snap.empty:
                st.info("No bars on or before that date.")
            else:
                snap = snap.sort_values("close", ascending=False).head(int(top))
                st.dataframe(snap, width="stretch")
        sql = st.text_area(
            "SQL (view `bars` plus catalog tables)",
            value="SELECT isin, exchange, count(*) AS bars, min(timestamp) AS start_ts, max(timestamp) AS end_ts FROM bars GROUP BY 1, 2 ORDER BY bars DESC LIMIT 50",
            key="lake_sql",
        )
        if st.button("Run SQL", key="lake_sql_run"):
            try:
                st.dataframe(lake.query(sql), width="stretch")
            except Exception as exc:  # noqa: BLE001
                st.error(str(exc))
