"""Research Lab — Market DNA profiler and Flash-Trend Pattern Store."""
from __future__ import annotations

import os

import pandas as pd
import streamlit as st

from quantdesk.config import DATALAKE_DIR
from quantdesk.data.lake.api import DataLake
from quantdesk.data.loader import load_ohlcv
from quantdesk.research.events import EventSpec
from quantdesk.research.features import extract_latest_vector
from quantdesk.research.lab import ResearchLab


def _load_local(path: str) -> tuple[pd.DataFrame, str | None]:
    if not path:
        return pd.DataFrame(), "Enter a local OHLCV path."
    if not os.path.isfile(path):
        return pd.DataFrame(), f"File not found: {path}"
    try:
        return load_ohlcv(path), None
    except Exception as exc:  # noqa: BLE001
        try:
            if path.endswith(".parquet"):
                return pd.read_parquet(path), None
            return pd.read_csv(path), None
        except Exception:
            return pd.DataFrame(), f"Could not read {path}: {exc}"


def render(ctx):
    st.title("Research Lab")
    st.markdown(
        "Market DNA profiling, flash-trend / event forensics, a persistent DuckDB "
        "pattern store, and analog forecasts. Bars come from the data lake or a local file."
    )

    root = st.text_input("Data lake directory", value=str(DATALAKE_DIR), key="rl_lake_root")
    lab = ResearchLab(root)
    lake = DataLake(root)
    flash = st.session_state.pop("rl_flash", None)
    if flash:
        st.success(flash)
    summary = lab.patterns.summary()
    c1, c2, c3 = st.columns(3)
    c1.metric("Pattern runs", summary["runs"])
    c2.metric("Stored vectors", summary["vectors"])
    c3.metric("Promoted", summary["promoted"])
    st.caption(f"Pattern store: `{summary['root']}` (gitignored `datalake/`)")

    source = st.radio("Bar source", ["Data Lake", "Local Parquet/CSV"], horizontal=True, key="rl_source")
    bars = pd.DataFrame()
    symbol = st.text_input("Symbol", value="NIFTY", key="rl_symbol")
    timeframe = st.selectbox("Timeframe", ["1d", "1m", "5m", "15m", "1h"], key="rl_tf")
    if source == "Data Lake":
        universes = lake.list_universes()
        names = universes["name"].tolist() if not universes.empty else []
        universe = st.selectbox("Universe (optional)", ["(symbol only)"] + names, key="rl_univ")
        if st.button("Load lake bars", key="rl_load_lake"):
            if universe != "(symbol only)":
                bars = lab.load_universe(universe, timeframe=timeframe)
            else:
                bars = lab.load_symbol(symbol, timeframe=timeframe)
            st.session_state["rl_bars"] = bars
            st.session_state["rl_symbol_loaded"] = symbol
            st.session_state.pop("rl_events", None)
            st.session_state.pop("rl_dna", None)
            st.session_state.pop("rl_store_result", None)
            st.session_state.pop("rl_analog", None)
            if bars is None or bars.empty:
                st.session_state["rl_load_error"] = "No lake bars matched that symbol, universe, or timeframe."
            else:
                st.session_state.pop("rl_load_error", None)
        bars = st.session_state.get("rl_bars", pd.DataFrame())
    else:
        path = st.text_input("Local OHLCV path", value="", key="rl_path")
        if st.button("Load file", key="rl_load_file"):
            bars, err = _load_local(path)
            st.session_state["rl_bars"] = bars
            st.session_state["rl_symbol_loaded"] = symbol
            st.session_state.pop("rl_events", None)
            st.session_state.pop("rl_dna", None)
            st.session_state.pop("rl_store_result", None)
            st.session_state.pop("rl_analog", None)
            if err:
                st.session_state["rl_load_error"] = err
            elif bars is None or bars.empty:
                st.session_state["rl_load_error"] = f"No rows loaded from {path}."
            else:
                st.session_state.pop("rl_load_error", None)
        bars = st.session_state.get("rl_bars", pd.DataFrame())

    load_error = st.session_state.get("rl_load_error")
    if load_error:
        st.error(load_error)
    if bars is None or (isinstance(bars, pd.DataFrame) and bars.empty):
        if not load_error:
            st.info("Load bars from the lake or a local file to profile DNA, detect events, or scan analogs.")
        _render_store_browser(lab)
        return

    st.caption(f"{len(bars):,} bars loaded.")
    tab_dna, tab_evt, tab_store, tab_analog = st.tabs(
        ["Market DNA", "Event Forensics", "Pattern Store", "Analog Scanner"]
    )

    with tab_dna:
        cost_bps = st.number_input("Round-trip cost (bps)", min_value=0.0, value=8.0, step=0.5, key="rl_cost")
        if st.button("Profile DNA", type="primary", key="rl_profile"):
            if "symbol" in bars.columns and bars["symbol"].nunique() > 1:
                st.session_state["rl_dna"] = {
                    "kind": "universe",
                    "table": lab.profile_universe_bars(bars, cost_bps=cost_bps),
                }
            else:
                st.session_state["rl_dna"] = {
                    "kind": "symbol",
                    "profile": lab.profile(bars, symbol=symbol, cost_bps=cost_bps),
                }
        dna = st.session_state.get("rl_dna")
        if dna and dna.get("kind") == "universe":
            st.dataframe(dna["table"], width="stretch")
        elif dna and dna.get("kind") == "symbol":
            profile = dna["profile"]
            rec = profile["recommendation"]
            m1, m2, m3, m4 = st.columns(4)
            m1.metric("Hurst", _fmt(profile["hurst"]))
            m2.metric("Variance ratio", _fmt(profile["variance_ratio"]))
            m3.metric("Lag-1 autocorr", _fmt(profile["lag1_autocorr"]))
            m4.metric("ATR compress %ile", _fmt(profile["atr_compression_percentile"]))
            n1, n2, n3 = st.columns(3)
            n1.metric("Vol clustering", _fmt(profile["vol_clustering"]))
            n2.metric("Skewness", _fmt(profile["skewness"]))
            n3.metric("Kurtosis", _fmt(profile["kurtosis"]))
            st.subheader("Strategy recommendation")
            st.write(f"**{rec['primary']}** · regime `{rec['regime']}`")
            st.write(", ".join(rec["families"]))
            if rec["clears_cost_hurdle"]:
                st.success("Typical ATR move clears the transaction-cost hurdle.")
            else:
                st.warning("Typical ATR move does not clear the transaction-cost hurdle.")
            for reason in rec["reasons"]:
                st.caption(reason)
            tod = profile.get("tod_edge") or {}
            if tod.get("available"):
                st.write(
                    f"Best hour {tod.get('best_hour')}:00 IST "
                    f"(mean {tod.get('best_hour_mean'):.5f}); "
                    f"worst hour {tod.get('worst_hour')}:00 IST."
                )

    with tab_evt:
        c1, c2, c3 = st.columns(3)
        flash_n = c1.number_input("Flash ATR multiple", min_value=0.5, value=2.5, step=0.1, key="rl_flash_n")
        flash_k = c2.number_input("Flash bars (K)", min_value=1, max_value=30, value=5, step=1, key="rl_flash_k")
        lookback = c3.number_input("Pre-event lookback", min_value=5, max_value=100, value=20, step=1, key="rl_lb")
        spec = EventSpec(flash_atr_mult=float(flash_n), flash_bars=int(flash_k), lookback=int(lookback))
        if st.button("Detect events", type="primary", key="rl_detect"):
            events = lab.scan_events(bars, spec, symbol=symbol)
            st.session_state["rl_events"] = events
            st.session_state["rl_spec"] = spec
        events = st.session_state.get("rl_events", pd.DataFrame())
        if events is not None and not events.empty:
            st.dataframe(events, width="stretch")
            st.caption(f"{len(events)} event(s). Feature vectors use only the {int(lookback)} bars before each fire.")
        elif "rl_events" in st.session_state:
            st.info("No events matched the current thresholds.")

        if st.button("Build vectors, validate, and store", key="rl_store"):
            with st.spinner("Extracting zero-lookahead vectors and applying guardrails…"):
                result = lab.build_and_store(
                    bars, spec=spec, lookback=int(lookback), cost_bps=8.0, symbol=symbol
                )
            st.session_state["rl_store_result"] = result
            st.session_state["rl_flash"] = (
                f"Run {result['run_id'][:8]} stored {result['stored']} vector(s); "
                f"{result.get('promoted', 0)} promoted after purged WFO / FDR / DSR."
            )
            st.rerun()
        result = st.session_state.get("rl_store_result")
        if result:
            if result["dataset"] is not None and not result["dataset"].empty:
                st.dataframe(result["dataset"], width="stretch")
            if result["scores"] is not None and not result["scores"].empty:
                st.subheader("Guardrail scores")
                st.dataframe(result["scores"], width="stretch")

    with tab_store:
        _render_store_browser(lab)

    with tab_analog:
        metric = st.selectbox("Similarity", ["cosine", "euclidean"], key="rl_metric")
        k = st.slider("Analogs (k)", min_value=1, max_value=25, value=8, key="rl_k")
        promoted_only = st.checkbox("Promoted patterns only", value=False, key="rl_prom")
        if st.button("Scan latest bars against the store", type="primary", key="rl_scan"):
            try:
                query_src = bars
                if "symbol" in bars.columns and bars["symbol"].nunique() > 1:
                    table = lab.universe_analogs(
                        bars, metric=metric, k=k, promoted_only=promoted_only
                    )
                    st.session_state["rl_analog"] = {"kind": "universe", "table": table}
                else:
                    feats = extract_latest_vector(query_src)
                    result = lab.analogs(feats, metric=metric, k=int(k), promoted_only=promoted_only)
                    st.session_state["rl_analog"] = {
                        "kind": "symbol",
                        "result": result,
                        "promoted_only": promoted_only,
                    }
            except ValueError as exc:
                st.session_state["rl_analog"] = {"kind": "error", "message": str(exc)}
        analog = st.session_state.get("rl_analog")
        if analog and analog.get("kind") == "error":
            st.error(analog.get("message") or "Analog scan failed.")
        elif analog and analog.get("kind") == "universe":
            st.dataframe(analog["table"], width="stretch")
        elif analog and analog.get("kind") == "symbol":
            result = analog["result"]
            forecast = result["forecast"]
            f1, f2, f3, f4 = st.columns(4)
            f1.metric("Analogs", forecast.get("n", 0))
            f2.metric("Hit rate", _fmt(forecast.get("hit_rate")))
            f3.metric("Mean +15", _fmt(forecast.get("mean_fwd_ret_15")))
            f4.metric("Profit factor", _fmt(forecast.get("profit_factor")))
            if result["analogs"] is not None and not result["analogs"].empty:
                st.dataframe(result["analogs"], width="stretch")
            else:
                store = lab.patterns.summary()
                if analog.get("promoted_only") and int(store.get("vectors") or 0) > 0:
                    st.info("No promoted patterns in the store. Uncheck **Promoted patterns only** or promote vectors first.")
                else:
                    st.info("Pattern store is empty. Detect events and store vectors first.")


def _render_store_browser(lab: ResearchLab) -> None:
    runs = lab.patterns.runs()
    vectors = lab.patterns.vectors()
    st.subheader("Stored runs")
    if runs is None or runs.empty:
        st.caption("No pattern runs yet.")
    else:
        st.dataframe(runs, width="stretch")
    st.subheader("Stored vectors")
    if vectors is None or vectors.empty:
        st.caption("No pattern vectors yet.")
    else:
        st.dataframe(vectors, width="stretch")


def _fmt(value) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    if pd.isna(number):
        return "—"
    return f"{number:.4f}"
