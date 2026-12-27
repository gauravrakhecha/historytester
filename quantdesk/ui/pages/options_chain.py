"""Options Chain (Upstox) page (upstox_app.py:1035-1242)."""
from __future__ import annotations

import datetime
import io
import os
import zipfile

import pandas as pd
import streamlit as st

from quantdesk.brokers.upstox import (
    get_available_expiries,
    get_expired_contracts,
    run_options_download,
)
from quantdesk.core.db import log_download
from quantdesk.data.loader import normalize_timestamps
from quantdesk.data.resample import resample_dataframe
from quantdesk.data.saver import format_summary, primary_path, save_frame
from quantdesk.ui import components as C


_PREFERRED_UNDERLYINGS = ("NIFTY", "BANKNIFTY", "SENSEX")


def option_underlyings(master_df: pd.DataFrame, candidates: pd.DataFrame) -> pd.DataFrame:
    """Keep only candidate underlyings that actually have option (CE/PE) contracts.

    Matches option rows' ``underlying_key`` to the candidate ``instrument_key`` (indices and
    stocks), falling back to ``underlying_symbol``/``asset_symbol`` == ``tradingsymbol`` for
    commodity/currency options, which carry no underlying key. If the master has no option
    rows at all (e.g. offline fallback list) the candidates are returned unchanged.
    """
    if master_df is None or master_df.empty or candidates is None or candidates.empty:
        return candidates
    if "instrument_type" not in master_df.columns:
        return candidates
    itype = master_df["instrument_type"].fillna("").astype(str).str.upper()
    opts = master_df[itype.isin(["CE", "PE"]) | itype.str.startswith("OPT")]
    if opts.empty:
        return candidates
    keys: set[str] = set()
    if "underlying_key" in opts.columns:
        keys = {k for k in opts["underlying_key"].dropna().astype(str).str.strip() if k}
    syms: set[str] = set()
    for col in ("underlying_symbol", "asset_symbol"):
        if col in opts.columns:
            syms |= {s for s in opts[col].dropna().astype(str).str.strip().str.upper() if s}
    mask = pd.Series(False, index=candidates.index)
    keyed = pd.Series(False, index=candidates.index)
    if keys and "instrument_key" in candidates.columns:
        keyed = candidates["instrument_key"].astype(str).isin(keys)
        mask |= keyed
    if syms and "tradingsymbol" in candidates.columns:
        by_sym = candidates["tradingsymbol"].astype(str).str.strip().str.upper().isin(syms)
        # Symbol fallback is only for segments whose options carry no underlying_key
        # (MCX / currency); index & equity rows must match by key so unrelated indices
        # that merely share a name are not pulled in.
        if "segment" in candidates.columns:
            seg = candidates["segment"].fillna("").astype(str).str.upper()
            no_key_segment = ~(seg.str.endswith("_EQ") | seg.str.endswith("_INDEX"))
        else:
            no_key_segment = ~keyed
        mask |= by_sym & no_key_segment
    # An empty result is legitimate (e.g. a search that only matched non-F&O names), so it is
    # returned as-is; callers only reach here when the master does carry option rows.
    return candidates[mask]


def option_type_of(contract) -> str:
    """Classify CE/PE/FUT from ``instrument_type``, then a strict symbol suffix."""
    getter = getattr(contract, "get", None)
    if callable(getter) and not isinstance(contract, (str, bytes)):
        raw = str(getter("instrument_type") or getter("option_type") or "").strip().upper()
        symbol = str(getter("trading_symbol") or getter("tradingsymbol") or "")
    else:
        raw = ""
        symbol = str(contract or "")
    if raw in {"CE", "CALL"}:
        return "CE"
    if raw in {"PE", "PUT"}:
        return "PE"
    if raw in {"FUT", "FUTURE", "FUTURES"}:
        return "FUT"
    text = symbol.upper().strip()
    compact = text.replace(" ", "").replace("_", "").replace("-", "")
    if compact.endswith("CE"):
        return "CE"
    if compact.endswith("PE"):
        return "PE"
    if compact.endswith("FUT"):
        return "FUT"
    tokens = text.replace("_", " ").replace("-", " ").split()
    if "CE" in tokens:
        return "CE"
    if "PE" in tokens:
        return "PE"
    if "FUT" in tokens:
        return "FUT"
    return "Other"


def _prepare_option_candles(data) -> pd.DataFrame:
    df_1m = pd.DataFrame(data, columns=["Timestamp", "Open", "High", "Low", "Close", "Volume", "OI"])
    df_1m["Timestamp"] = normalize_timestamps(df_1m["Timestamp"])
    return df_1m.dropna(subset=["Timestamp"]).sort_values("Timestamp").reset_index(drop=True)


def _unpack_download_row(row):
    contract = row[0]
    candles = row[1] if len(row) > 1 else []
    error = row[2] if len(row) > 2 else None
    return contract, candles, error


def default_underlying_index(candidates: pd.DataFrame) -> int:
    """Index of NIFTY (then BANKNIFTY, SENSEX) in the candidate list, else 0."""
    if candidates is None or candidates.empty or "tradingsymbol" not in candidates.columns:
        return 0
    syms = candidates["tradingsymbol"].astype(str).str.strip().str.upper().tolist()
    for pref in _PREFERRED_UNDERLYINGS:
        if pref in syms:
            return syms.index(pref)
    return 0


def render(ctx):
    st.title("📉 Options Chain Historical Data")
    if ctx.broker != "Upstox":
        st.warning("⚠️ Full Options chain endpoints are specific to Upstox. Switch your broker to Upstox to use this tab.")
        return

    master_df = ctx.master_df
    token = ctx.auth_dict["access_token"]
    selected_instrument_key = None
    selected_symbol_name = None

    col1, col2 = st.columns(2)
    with col1:
        st.subheader("1. Underlying Asset")
        if not master_df.empty:
            type_filter = st.selectbox("Asset Class", ["Index", "Stock", "ETF", "Commodity", "Currency"])
            filtered_df = master_df[master_df["asset_class"] == type_filter]

            if type_filter in ["Commodity", "Currency"]:
                if not filtered_df.empty:
                    filtered_df = option_underlyings(master_df, filtered_df)
                    unique_names = sorted(filtered_df["tradingsymbol"].dropna().unique().tolist())
                    selected_name_root = st.selectbox("Symbol", unique_names)
                    proxy_rows = filtered_df[filtered_df["tradingsymbol"] == selected_name_root]
                    selected_symbol_name = selected_name_root
                    if not proxy_rows.empty:
                        selected_instrument_key = proxy_rows.iloc[0]["instrument_key"]
                        st.caption(f"Using proxy key: {selected_instrument_key}")
                    else:
                        st.error("No contracts found.")
                else:
                    st.error(f"No {type_filter} data found.")
            else:
                search_q = st.text_input("Search Underlying (e.g. NIFTY, RELIANCE)", key="opt_search")
                if search_q:
                    filtered_df = filtered_df[filtered_df["tradingsymbol"].str.contains(search_q.upper(), na=False)]
                filtered_df = option_underlyings(master_df, filtered_df)
                if filtered_df.empty:
                    st.warning("No instruments found.")
                else:
                    default_idx = default_underlying_index(filtered_df)
                    if len(filtered_df) > 100:
                        # keep the default underlying visible even if it sits past row 100
                        head = filtered_df.head(100)
                        if default_idx >= 100:
                            head = pd.concat([filtered_df.iloc[[default_idx]], head])
                        filtered_df = head
                        default_idx = default_underlying_index(filtered_df)
                    selected_label = st.selectbox(
                        "Select Underlying", filtered_df["label"].tolist(), index=default_idx,
                        help="Only underlyings that have option contracts in the master contract are listed.",
                    )
                    row = filtered_df[filtered_df["label"] == selected_label].iloc[0]
                    selected_instrument_key = row["instrument_key"]
                    selected_symbol_name = row["tradingsymbol"]

    with col2:
        st.subheader("2. Expiry Selection")
        expiry_mode = st.radio("Expiry Source", ["📡 Fetch from API", "📅 Manual Date"], horizontal=True)
        selected_expiry = None
        if expiry_mode == "📡 Fetch from API":
            if selected_instrument_key:
                with st.spinner("Fetching expiries..."):
                    expiries, err = get_available_expiries(selected_instrument_key, token)
                if expiries:
                    selected_expiry = st.selectbox("Select Expiry", expiries)
                else:
                    if err:
                        st.warning(f"⚠️ {err}")
                    st.warning("⚠️ No expiries found via API. Please switch to '📅 Manual Date'.")
        else:
            selected_expiry = st.date_input("Select Expiry Date").strftime("%Y-%m-%d")

    if selected_expiry and st.button("Fetch Option Chain"):
        with st.spinner(f"Fetching chain for {selected_expiry}..."):
            contracts, err = get_expired_contracts(selected_instrument_key, selected_expiry, token)
            if contracts:
                df_contracts = pd.DataFrame(contracts)
                df_contracts["option_type"] = df_contracts.apply(option_type_of, axis=1)
                st.session_state.contracts_df = df_contracts
                st.session_state.current_expiry = selected_expiry
                st.session_state.current_symbol = selected_symbol_name
                st.session_state.current_instrument_key = selected_instrument_key
                st.success(f"Found {len(contracts)} contracts!")
            else:
                st.error(f"No contracts found for {selected_expiry}." + (f" ({err})" if err else ""))

    # Stale-save guard: if the underlying/expiry selection changed since the last fetch,
    # the cached contracts belong to a DIFFERENT chain — drop them so a Save can't write
    # stale data under the new selection's name.
    if "contracts_df" in st.session_state:
        changed_expiry = selected_expiry and st.session_state.get("current_expiry") != selected_expiry
        changed_underlying = (selected_instrument_key
                              and st.session_state.get("current_instrument_key") != selected_instrument_key)
        if changed_expiry or changed_underlying:
            for k in ("contracts_df", "current_expiry", "current_symbol", "current_instrument_key"):
                st.session_state.pop(k, None)
            st.info("Underlying/expiry changed — click **Fetch Option Chain** again to load the new contracts.")

    if "contracts_df" in st.session_state:
        df = st.session_state.contracts_df
        st.divider()
        st.subheader("3. Select Contracts")
        avail_types = df["option_type"].unique().tolist() if "option_type" in df.columns else []
        selected_types = st.multiselect("Filter Type", avail_types, default=avail_types)
        df_view = df[df["option_type"].isin(selected_types)] if "option_type" in df.columns else df

        bc1, bc2 = st.columns(2)
        with bc1:
            spot = 0.0
            if not df_view.empty and "strike_price" in df_view.columns:
                valid_strikes = [s for s in sorted(df_view["strike_price"].unique()) if s > 0]
                if valid_strikes:
                    spot = st.number_input("Center Spot Price", value=float(valid_strikes[len(valid_strikes) // 2]), step=50.0)
        with bc2:
            count = st.number_input("Strikes to Download (Approx)", value=20, step=2)

        if not df_view.empty:
            if "strike_price" in df_view.columns:
                futs = df_view[df_view["strike_price"] == 0]
                opts = df_view[df_view["strike_price"] > 0]
                if not opts.empty and spot > 0:
                    strikes = sorted(opts["strike_price"].unique())
                    closest = min(strikes, key=lambda x: abs(x - spot))
                    c_idx = strikes.index(closest)
                    start, end = max(0, c_idx - count // 2), min(len(strikes), c_idx + count // 2 + 1)
                    opts = opts[opts["strike_price"].isin(strikes[start:end])]
                bulk_df = pd.concat([futs, opts])
            else:
                bulk_df = df_view
            st.dataframe(bulk_df)

            st.divider()
            st.subheader("4. Download & Resample Settings")
            dc1, dc2 = st.columns(2)
            with dc1:
                exp_d = datetime.datetime.strptime(st.session_state.current_expiry, "%Y-%m-%d").date()
                opt_from_d = st.date_input("Data From", exp_d - datetime.timedelta(days=5))
                opt_to_d = st.date_input("Data To", exp_d)
            with dc2:
                tf_mode_opt = st.radio("Timeframe Mode", ["1 Minute Only", "Specific Timeframes", "Continuous Range"], horizontal=True, key="opt_tf_mode")
                tf_input_opt = "1, 3, 5, 15"
                tf_start_opt, tf_end_opt = 1, 15
                if tf_mode_opt == "Specific Timeframes":
                    tf_input_opt = st.text_input("Timeframes (comma-separated mins)", value="1, 3, 5, 15", key="opt_tf_input")
                elif tf_mode_opt == "Continuous Range":
                    r1, r2 = st.columns(2)
                    with r1:
                        tf_start_opt = st.number_input("Start (Mins)", min_value=1, value=1, key="opt_start")
                    with r2:
                        tf_end_opt = st.number_input("End (Mins)", min_value=1, value=15, key="opt_end")

            opt_csv_dir = None
            local_path = st.text_input("📂 Parquet Save Folder (Leave blank for ZIP)", value=ctx.default_parquet_dir, key="opt_local_path")
            if local_path:
                from quantdesk.core import settings_repo as _sr
                if _sr.get("save_format", "Both") in ("CSV only", "Both"):
                    opt_csv_dir = st.text_input("📁 CSV Save Folder (blank = alongside Parquet)",
                                                value=_sr.get("csv_data_dir", ""), key="opt_csv_dir")
                st.caption(format_summary(opt_csv_dir))

            if st.button("🚀 Download & Extract Timeframes", width="stretch", type="primary"):
                items = bulk_df.to_dict("records")
                tfs_opt = [1]
                if tf_mode_opt == "Specific Timeframes":
                    try:
                        tfs_opt = [int(x.strip()) for x in tf_input_opt.split(",") if x.strip().isdigit()]
                    except Exception:
                        st.error("Invalid timeframe format.")
                        st.stop()
                elif tf_mode_opt == "Continuous Range":
                    tfs_opt = list(range(int(tf_start_opt), int(tf_end_opt) + 1))

                bar = st.progress(0, text="0% - Initializing Options Download...")
                status = st.empty()

                downloaded_data = run_options_download(items, token, opt_from_d, opt_to_d, C.make_progress(bar))
                empty_count = 0
                api_errors = []
                unpacked = [_unpack_download_row(row) for row in downloaded_data]
                for _c, data, err in unpacked:
                    if err:
                        api_errors.append(str(err))
                    elif not data:
                        empty_count += 1
                if api_errors and not any(data for _c, data, _e in unpacked):
                    status.empty()
                    st.error("Options download failed: " + api_errors[0])
                    st.stop()
                if api_errors:
                    st.error(
                        f"Upstox returned errors for {len(api_errors)} contract(s). "
                        f"First error: {api_errors[0]}"
                    )

                if local_path:
                    try:
                        safe_sym = st.session_state.current_symbol.replace(" ", "_")
                        base_folder = os.path.join(local_path, safe_sym, st.session_state.current_expiry)
                        os.makedirs(base_folder, exist_ok=True)
                        saved_count = 0
                        for c, data, err in unpacked:
                            if err:
                                continue
                            if data:
                                df_1m = _prepare_option_candles(data)
                                for tf in tfs_opt:
                                    df_tf = resample_dataframe(df_1m, tf) if tf > 1 else df_1m
                                    tf_folder = os.path.join(base_folder, f"{tf}Min")
                                    os.makedirs(tf_folder, exist_ok=True)
                                    f_path = os.path.join(tf_folder, f"{c['trading_symbol']}.parquet")
                                    written = save_frame(df_tf, f_path, local_path, opt_csv_dir)
                                    log_download("Upstox", c["trading_symbol"], c["instrument_key"], f"{tf} Minute", opt_from_d, opt_to_d, primary_path(written, f_path))
                                    saved_count += 1
                        status.success(f"✅ Saved {saved_count} total Parquet files across {len(tfs_opt)} timeframes inside {base_folder}")
                        if empty_count > 0:
                            st.warning(
                                f"⚠️ {empty_count} of {len(downloaded_data)} requested contract(s) returned empty candle lists "
                                "and were skipped."
                            )
                    except Exception as e:
                        st.error(f"Error saving locally: {e}")
                else:
                    buf = io.BytesIO()
                    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                        for c, data, err in unpacked:
                            if err:
                                continue
                            if data:
                                df_1m = _prepare_option_candles(data)
                                for tf in tfs_opt:
                                    df_tf = resample_dataframe(df_1m, tf) if tf > 1 else df_1m
                                    pq_buf = io.BytesIO()
                                    df_tf.to_parquet(pq_buf, engine="pyarrow")
                                    zf.writestr(f"{tf}Min/{c['trading_symbol']}.parquet", pq_buf.getvalue())
                    status.success("Done creating ZIP archive!")
                    if empty_count > 0:
                        st.warning(
                            f"⚠️ {empty_count} of {len(downloaded_data)} requested contract(s) returned empty candle lists "
                            "and were omitted from the ZIP."
                        )
                    st.download_button("Download Generated ZIP", buf.getvalue(), f"Options_{st.session_state.current_expiry}_Timeframes.zip", "application/zip")
