"""
quantdesk.ui.components — shared Streamlit widgets + page context.

Houses the auth sidebar (upstox_app.py:231-283), the instrument selector (395-425), the
``get_instrument_row`` helper (807-813), a progress-callback bridge, and the navigation list.
This is the only UI-side place that imports Streamlit besides the page modules and app_main.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

import pandas as pd
import requests
import streamlit as st

from quantdesk import config

# Navigation entries (label -> page module name under quantdesk.ui.pages)
NAV = [
    ("🗃️ Master Data Downloader", "master_downloader", True),
    ("📊 Single Instrument Data", "single_instrument", True),
    ("📦 Bulk Data Downloader", "bulk_downloader", True),
    ("📉 Options Chain (Upstox)", "options_chain", True),
    ("📁 Local Data Converter", "local_converter", False),
    ("🗄️ Download Logs", "download_logs", False),
    ("📡 Data Hub & OpenAlgo", "data_hub", False),
    ("🛠️ Data Management", "data_management", False),
    ("🦆 Data Lake", "data_lake", False),
    ("🧬 Research Lab", "research_lab", False),
    ("⚙️ Settings", "settings", False),
    ("🛠️ Strategy Builder", "strategy_builder", False),
    ("📜 Pine Script Editor", "pine_editor", False),
    ("📈 Strategy & Indicator Plotter", "plotter", False),
    ("🚀 Backtester", "backtester", False),
    ("📚 Portfolio Backtester", "portfolio_backtester", False),
    ("📉 Underlying F&O Backtester", "underlying_fo", False),
    ("📊 Chart Backtester (Terminal)", "chart_terminal", False),
    ("📊 Backtest Results", "results", False),
    ("🚦 Live Monitor & Deploy", "live_deploy", False),
    ("🤖 ML Pattern Finder", "ml_finder", False),
]


_CLASS_ORDER = ["Stock", "ETF", "Index", "Futures", "Options", "Commodity", "Currency", "Other"]


@dataclass
class PageContext:
    broker: str
    auth_dict: dict
    is_authenticated: bool
    master_df: pd.DataFrame
    default_parquet_dir: str
    master_meta: dict | None = None


def build_master_meta(master_df: pd.DataFrame) -> dict:
    """Precompute (ONCE per session) the per-asset-class split + an uppercased search column.

    PERF (#5): the selector previously re-scanned the full ~141k-row frame on every rerun
    (8× ``.unique()`` + a full-frame ``.str.contains`` per keystroke). Doing the split once here
    turns each rerun's filter into an O(class-size) op on a small slice.
    """
    present = set(master_df["asset_class"].unique())
    classes = [c for c in _CLASS_ORDER if c in present]
    by_class = {}
    for c in classes:
        sub = master_df[master_df["asset_class"] == c].copy()
        sub["_sym_u"] = sub["tradingsymbol"].astype(str).str.upper()
        by_class[c] = sub
    return {"classes": classes, "by_class": by_class}


def make_progress(pbar):
    """Bridge a backend ``progress_cb(pct, text)`` to a Streamlit progress bar."""

    def cb(pct: float, text: str):
        try:
            pbar.progress(min(1.0, pct), text=text)
        except Exception:
            pass

    return cb


def _load_dotenv_if_present() -> None:
    """Populate os.environ defaults from a local .env file if present (never overwrites existing env)."""
    try:
        from pathlib import Path
        env_path = Path(__file__).resolve().parents[2] / ".env"
        if not env_path.is_file():
            return
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k and k not in os.environ:
                os.environ[k] = v
    except Exception:
        pass


def save_local_dotenv(api_key: str, api_secret: str, redirect_uri: str, env_path=None) -> str:
    """Persist Upstox credentials into the gitignored repo-root ``.env`` and update ``os.environ``."""
    from pathlib import Path

    target = Path(env_path) if env_path is not None else (Path(__file__).resolve().parents[2] / ".env")
    clean = {
        "UPSTOX_API_KEY": (api_key or "").strip(),
        "UPSTOX_API_SECRET": (api_secret or "").strip(),
        "UPSTOX_REDIRECT_URI": (redirect_uri or "http://localhost:8501").strip() or "http://localhost:8501",
    }
    if not clean["UPSTOX_API_KEY"] or not clean["UPSTOX_API_SECRET"]:
        raise ValueError("Both Upstox API Key and API Secret are required to save .env.")

    existing: list[str] = []
    if target.is_file():
        existing = target.read_text(encoding="utf-8").splitlines()

    seen: set[str] = set()
    out_lines: list[str] = []
    for line in existing:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            k = stripped.split("=", 1)[0].strip()
            if k in clean:
                out_lines.append(f'{k}="{clean[k]}"')
                seen.add(k)
                continue
        out_lines.append(line)

    for k, v in clean.items():
        if k not in seen:
            out_lines.append(f'{k}="{v}"')

    target.write_text("\n".join(out_lines) + "\n", encoding="utf-8")
    for k, v in clean.items():
        os.environ[k] = v
    return str(target)


def extract_upstox_auth_code(raw: str) -> str:
    """Return a clean Upstox authorization code whether the user pasted the raw code or full redirect URL."""
    val = (raw or "").strip()
    if not val:
        return ""
    if "code=" in val:
        import urllib.parse
        parsed = urllib.parse.urlparse(val if "://" in val else f"http://localhost/?{val.lstrip('?')}")
        codes = urllib.parse.parse_qs(parsed.query).get("code")
        if codes:
            return codes[0].strip()
    return val


def build_upstox_login_url(api_key: str, redirect_uri: str) -> str:
    """Validate client_id & redirect_uri and return the Upstox OAuth dialog URL."""
    import urllib.parse

    clean_key = (api_key or "").strip()
    clean_redir = (redirect_uri or "").strip()
    if not clean_key:
        raise ValueError("Upstox API Key is required before opening the login link.")
    if not clean_redir:
        raise ValueError("Redirect URI is required (must match your Upstox Developer App).")
    base_url = "https://api.upstox.com/v2/login/authorization/dialog"
    return f"{base_url}?{urllib.parse.urlencode({'response_type': 'code', 'client_id': clean_key, 'redirect_uri': clean_redir})}"


def exchange_upstox_token(
    api_key: str,
    api_secret: str,
    redirect_uri: str,
    auth_code: str,
    post_fn=None,
) -> tuple[bool, str]:
    """Validate inputs and exchange an Upstox auth code for an access token.

    Returns ``(True, access_token)`` on success or ``(False, friendly_error)`` on failure.
    """
    clean_key = (api_key or "").strip()
    clean_secret = (api_secret or "").strip()
    clean_redir = (redirect_uri or "").strip()
    clean_code = extract_upstox_auth_code(auth_code)

    if not clean_key:
        return False, "Upstox API Key is required (cannot exchange auth code without API Key)."
    if not clean_secret:
        return False, "Upstox API Secret is required."
    if not clean_redir:
        return False, "Redirect URI is required."
    if not clean_code:
        return False, "Auth Code is required."

    data = {
        "code": clean_code,
        "client_id": clean_key,
        "client_secret": clean_secret,
        "redirect_uri": clean_redir,
        "grant_type": "authorization_code",
    }
    sender = post_fn or requests.post
    try:
        resp = sender(
            "https://api.upstox.com/v2/login/authorization/token",
            headers={
                "Accept": "application/json",
                "Content-Type": "application/x-www-form-urlencoded",
            },
            data=data,
            timeout=10,
        )
    except requests.exceptions.ConnectionError:
        return False, "Network Error: Failed to reach Upstox API. Check your internet/DNS."
    except Exception as e:
        return False, f"Login Request Failed: {e}"

    if resp.status_code == 200:
        token = resp.json().get("access_token", "")
        if not token:
            return False, "Upstox returned HTTP 200 but no access_token in response."
        return True, token

    err_detail = resp.text
    try:
        payload = resp.json()
        errs = payload.get("errors") or []
        if errs and isinstance(errs, list):
            parts = [f"{e.get('errorCode', '')}: {e.get('message', '')}".strip(": ") for e in errs if isinstance(e, dict)]
            if parts:
                err_detail = "; ".join(parts)
    except Exception:
        pass
    return False, f"Login Failed (HTTP {resp.status_code}): {err_detail}"


def _render_openalgo_status_pill(secret: str = "") -> str:
    """Sidebar status line. Never includes the OpenAlgo API key."""
    from quantdesk.brokers.openalgo import format_openalgo_status_line

    info = st.session_state.get("openalgo_ping_info") or {}
    ping_ok = st.session_state.get("openalgo_ping_ok")
    if ping_ok is None and st.session_state.auth_dict.get("broker") == "OpenAlgo":
        ping_ok = True
    if ping_ok is True:
        reachable: bool | None = True
    elif ping_ok is False:
        reachable = False
    else:
        reachable = None
    line = format_openalgo_status_line(info, reachable=reachable, ping_ok=ping_ok, secret=secret)
    st.sidebar.caption(line)
    last_error = st.session_state.get("openalgo_last_error")
    if last_error:
        st.sidebar.error(str(last_error))
    return line


def _apply_openalgo_probe(host: str, key: str, info: dict, *, ok: bool, remember: bool, settings_repo) -> None:
    """Store a ping result, refresh intervals, and rerun. The API key is not rendered."""
    from quantdesk.brokers.openalgo import (
        connection_mode_label,
        get_cached_openalgo_intervals,
        invalidate_openalgo_interval_cache,
        public_probe_info,
    )

    safe = public_probe_info(info, secret=key)
    st.session_state["openalgo_ping_info"] = safe
    st.session_state["openalgo_ping_ok"] = bool(ok)
    if ok:
        st.session_state.auth_dict = {
            "broker": "OpenAlgo",
            "host_url": host,
            "api_key": key,
        }
        st.session_state.pop("openalgo_last_error", None)
        if remember:
            try:
                settings_repo.save({"openalgo_host_url": host, "openalgo_api_key": key})
            except Exception:  # noqa: BLE001
                pass
        try:
            get_cached_openalgo_intervals(host, key, refresh=True)
        except Exception:  # noqa: BLE001
            pass
        oa_broker = safe.get("broker") or "Unknown"
        oa_mode = connection_mode_label(safe, reachable=True, ping_ok=True)
        st.sidebar.success(f"OpenAlgo Connected ({oa_broker} • {oa_mode})")
        st.rerun()
    invalidate_openalgo_interval_cache(host, key)
    err_msg = safe.get("message") or safe.get("error") or "Could not connect to OpenAlgo."
    st.session_state["openalgo_last_error"] = str(err_msg)
    st.sidebar.error(str(err_msg))
    st.rerun()


def render_auth_sidebar() -> tuple[str, dict, bool]:
    """Render the broker auth sidebar and return (broker, auth_dict, is_authenticated)."""
    _load_dotenv_if_present()
    from quantdesk.core import settings_repo

    st.sidebar.title("🔐 Broker Setup")
    selected_broker = st.sidebar.radio(
        "Select Broker",
        ["Upstox", "OpenAlgo"],
        key="broker_radio",
        help="Use native Upstox OAuth, or OpenAlgo Web/Desktop as unified gateway for 38+ brokers.",
    )

    if "auth_dict" not in st.session_state:
        st.session_state.auth_dict = {}

    is_auth = st.session_state.auth_dict.get("broker") == selected_broker
    if is_auth:
        st.sidebar.success(f"{selected_broker} Authenticated")
        if st.sidebar.button("Logout", key="broker_logout_btn"):
            st.session_state.auth_dict = {}
            st.session_state.pop("openalgo_ping_info", None)
            st.session_state.pop("openalgo_ping_ok", None)
            try:
                from quantdesk.brokers.openalgo import clear_openalgo_gateway_cache
                clear_openalgo_gateway_cache()
            except Exception:  # noqa: BLE001
                pass
            st.rerun()

    if selected_broker == "Upstox":
        default_key = os.getenv("UPSTOX_API_KEY") or settings_repo.get("upstox_api_key", "")
        default_secret = os.getenv("UPSTOX_API_SECRET", "")
        default_redir = os.getenv("UPSTOX_REDIRECT_URI") or settings_repo.get("upstox_redirect_uri", "http://localhost:8501") or "http://localhost:8501"
        url_code = st.query_params.get("code", "")

        if not os.getenv("UPSTOX_API_KEY") or not default_secret:
            st.sidebar.caption("No .env keys loaded from this repository. Enter your Upstox keys below.")

        api_key = st.sidebar.text_input("Upstox API Key", value=default_key, type="password", key="upstox_api_key_input")
        api_secret = st.sidebar.text_input("Upstox API Secret", value=default_secret, type="password", key="upstox_api_secret_input")
        redirect_uri = st.sidebar.text_input("Redirect URI", value=default_redir, key="upstox_redirect_uri_input")
        auth_code = st.sidebar.text_input("Auth Code (from URL)", value=url_code, key="upstox_auth_code_input")
        remember_meta = st.sidebar.checkbox("Remember API Key & Redirect URI", value=True, key="upstox_remember_meta")

        if url_code and (not api_key.strip() or not api_secret.strip()):
            st.sidebar.info(
                "Auth code detected from Upstox redirect. Re-enter your API Key & API Secret (or keep the original tab open) and click **Login (Upstox)**."
            )

        if api_key.strip() and redirect_uri.strip() and not extract_upstox_auth_code(auth_code) and not is_auth:
            try:
                preview_url = build_upstox_login_url(api_key, redirect_uri)
                st.sidebar.link_button("👉 Open Upstox Login (New Tab)", preview_url)
                st.sidebar.caption("Tip: Log in on the new tab, copy the `?code=...` value from the redirected URL, and paste it above so your API Key/Secret stay in this tab.")
            except ValueError:
                pass

        c_login, c_env = st.sidebar.columns(2)
        login_clicked = c_login.button("Login (Upstox)", width="stretch")
        save_env_clicked = c_env.button("Save to .env", key="upstox_save_env_btn", width="stretch", help="Save Upstox API Key, Secret and Redirect URI into the gitignored .env in this repository.")

        if save_env_clicked:
            try:
                saved_to = save_local_dotenv(api_key, api_secret, redirect_uri)
                st.sidebar.success(f"Saved keys to {saved_to}")
            except ValueError as err:
                st.sidebar.error(str(err))

        if login_clicked:
            clean_key = api_key.strip()
            clean_redir = redirect_uri.strip()
            if remember_meta and clean_key:
                try:
                    settings_repo.save({"upstox_api_key": clean_key, "upstox_redirect_uri": clean_redir})
                except Exception:
                    pass

            if not extract_upstox_auth_code(auth_code):
                try:
                    login_url = build_upstox_login_url(clean_key, clean_redir)
                    st.sidebar.markdown(
                        f'<a href="{login_url}" target="_blank" rel="noopener noreferrer"><b>👉 Get Auth Code (New Tab)</b></a>',
                        unsafe_allow_html=True,
                    )
                    st.sidebar.warning("Open the link above, log in, then paste the `?code=...` value (or full redirect URL) and click Login again.")
                except ValueError as err:
                    st.sidebar.error(str(err))
            else:
                ok, result = exchange_upstox_token(clean_key, api_secret, clean_redir, auth_code)
                if ok:
                    st.session_state.auth_dict = {"broker": "Upstox", "access_token": result}
                    st.sidebar.success("Upstox Authenticated!")
                    st.query_params.clear()
                    st.rerun()
                else:
                    st.sidebar.error(result)

    elif selected_broker == "OpenAlgo":
        from quantdesk.brokers.openalgo import (
            format_openalgo_status_line,
            normalize_host_url,
            openalgo_login_url,
            ping_openalgo,
        )

        default_host = (
            os.getenv("OPENALGO_HOST_URL")
            or settings_repo.get("openalgo_host_url", "http://127.0.0.1:5000")
            or "http://127.0.0.1:5000"
        )
        default_oa_key = os.getenv("OPENALGO_API_KEY") or settings_repo.get("openalgo_api_key", "")
        oa_host = st.sidebar.text_input("OpenAlgo Host URL", value=default_host, key="openalgo_host_input")
        oa_key = st.sidebar.text_input(
            "OpenAlgo API Key",
            value=default_oa_key,
            type="password",
            key="openalgo_api_key_input",
        )
        oa_remember = st.sidebar.checkbox("Remember OpenAlgo Host & API Key", value=True, key="openalgo_remember_cfg")
        clean_host = normalize_host_url(oa_host)
        clean_key = (oa_key or "").strip()
        _render_openalgo_status_pill(clean_key)
        st.sidebar.link_button("🔗 Open OpenAlgo Login", openalgo_login_url(clean_host), width="stretch")

        c_connect, c_check = st.sidebar.columns(2)
        connect_clicked = c_connect.button("Connect OpenAlgo", key="openalgo_connect_btn", width="stretch")
        check_clicked = c_check.button("🔄 Check Connection", key="openalgo_check_btn", width="stretch")
        if connect_clicked or check_clicked:
            ok, info = ping_openalgo(clean_host, clean_key)
            _apply_openalgo_probe(
                clean_host,
                clean_key,
                info,
                ok=ok,
                remember=oa_remember,
                settings_repo=settings_repo,
            )

    is_auth = st.session_state.auth_dict.get("broker") == selected_broker
    return selected_broker, st.session_state.auth_dict, is_auth


def render_save_folders(key_prefix: str, default_parquet: str, parquet_label: str = "📁 Parquet Save Folder"):
    """Render the Parquet folder input + (when the format includes CSV) a CSV folder input.

    Returns ``(parquet_dir, csv_dir)``. ``csv_dir`` is ``None`` when the format is Parquet-only,
    otherwise the entered string (``''`` means 'save CSV alongside the Parquet'). Lets the user set
    BOTH destinations right on the download page instead of only in Settings.
    """
    from quantdesk.core import settings_repo
    from quantdesk.data.saver import format_summary

    parquet_dir = st.text_input(parquet_label, value=default_parquet, key=f"{key_prefix}_pq_dir")
    fmt = settings_repo.get("save_format", "Both")
    csv_dir = None
    if fmt in ("CSV only", "Both"):
        csv_dir = st.text_input(
            "📁 CSV Save Folder (blank = alongside Parquet)",
            value=settings_repo.get("csv_data_dir", ""),
            key=f"{key_prefix}_csv_dir",
        )
    st.caption(format_summary(csv_dir))
    return parquet_dir, csv_dir


_FALLBACK_MASTER = object()


def openalgo_timeframe_state(ctx) -> dict:
    """Interval options for the current page context.

    OpenAlgo uses the connected broker's ``/api/v1/intervals`` list when that
    call succeeds. Any failure keeps the historical default interval list.
    """
    from quantdesk.brokers.openalgo import describe_openalgo_intervals, get_cached_openalgo_intervals

    broker = getattr(ctx, "broker", "") or ""
    if broker != "OpenAlgo":
        return describe_openalgo_intervals(broker, None, fetch_ok=False)
    auth = getattr(ctx, "auth_dict", None) or {}
    host = str(auth.get("host_url") or "")
    key = str(auth.get("api_key") or "").strip()
    try:
        info = st.session_state.get("openalgo_ping_info") or {}
    except Exception:  # noqa: BLE001
        info = {}
    broker_name = str(info.get("broker") or "")
    if not key:
        return describe_openalgo_intervals("OpenAlgo", [], broker_name, fetch_ok=False)
    fetched: dict = {}
    try:
        ok, labels, fetched = get_cached_openalgo_intervals(host, key)
    except Exception:  # noqa: BLE001
        ok, labels, fetched = False, [], {}
    if not broker_name:
        broker_name = str((fetched or {}).get("broker") or "")
    return describe_openalgo_intervals("OpenAlgo", labels, broker_name, fetch_ok=ok)


def _render_openalgo_live_picker(key_prefix: str, auth_dict: dict | None):
    """Live ``/api/v1/search`` picker. Returns a row, or ``_FALLBACK_MASTER``."""
    from quantdesk.brokers.openalgo import cached_search_openalgo_symbols

    auth = auth_dict or {}
    host = str(auth.get("host_url") or "").strip()
    key = str(auth.get("api_key") or "").strip()
    if not key:
        st.caption("OpenAlgo API key is not set. Showing the cached master list.")
        return _FALLBACK_MASTER

    c_q, c_ex = st.columns([3, 1])
    query = c_q.text_input(
        "Search OpenAlgo symbol",
        placeholder="e.g. RELIANCE, NIFTY, SBIN",
        key=f"{key_prefix}_oa_query",
    )
    exchange = c_ex.selectbox(
        "Exchange",
        ["All", "NSE", "NFO", "BSE", "BFO", "MCX", "CDS", "NSE_INDEX", "BSE_INDEX"],
        key=f"{key_prefix}_oa_exchange",
    )
    if not str(query or "").strip():
        st.caption("Type a symbol to search OpenAlgo live. The cached master list is shown until you search.")
        return _FALLBACK_MASTER

    exch = "" if exchange == "All" else str(exchange)
    try:
        hits = cached_search_openalgo_symbols(host, key, str(query).strip(), exchange=exch)
    except Exception:  # noqa: BLE001
        hits = []
    if not hits:
        st.caption("OpenAlgo search is offline or returned no matches. Showing the cached master list.")
        return _FALLBACK_MASTER

    labels = [hit["label"] for hit in hits]
    selected = st.selectbox("Select OpenAlgo instrument", labels, key=f"{key_prefix}_oa_inst")
    for hit in hits:
        if hit["label"] == selected:
            return pd.Series(hit)
    return pd.Series(hits[0])


def render_instrument_selector(
    master_df: pd.DataFrame,
    key_prefix: str,
    meta: dict | None = None,
    broker: str | None = None,
    auth_dict: dict | None = None,
):
    """Filter the master list dynamically (asset class -> search -> select). Returns a row or None.

    When ``broker`` is OpenAlgo and a search query is entered, instruments come from
    OpenAlgo's live ``/api/v1/search``. An empty query or an offline host keeps the
    cached master list. Uses the precomputed ``meta`` (per-class slices + uppercased
    search column) so it never re-scans the full frame per rerun.
    """
    if broker == "OpenAlgo":
        picked = _render_openalgo_live_picker(key_prefix, auth_dict)
        if picked is not _FALLBACK_MASTER:
            return picked
    if meta is None:
        meta = build_master_meta(master_df)
    col_a, col_b = st.columns(2)
    avail_classes = meta["classes"]
    if not avail_classes:
        st.warning("No instruments available.")
        return None

    with col_a:
        aclass = st.selectbox("1. Filter by Asset Class", avail_classes, key=f"{key_prefix}_class")
    with col_b:
        search_q = st.text_input("2. Search Ticker / Symbol", placeholder="e.g. RELIANCE", key=f"{key_prefix}_search")

    filtered = meta["by_class"].get(aclass, master_df.iloc[0:0])
    if search_q:
        filtered = filtered[filtered["_sym_u"].str.contains(search_q.upper(), na=False)]
    if filtered.empty:
        st.warning("No instruments match your search.")
        return None
    if len(filtered) > 500:
        st.caption(f"Showing top 500 out of {len(filtered)} results. **Keep typing in the Search box to narrow it down.**")
        filtered = filtered.head(500)

    selected_label = st.selectbox("3. Select Instrument", filtered["label"].tolist(), key=f"{key_prefix}_inst")
    if selected_label:
        return filtered[filtered["label"] == selected_label].iloc[0]
    return None


def get_instrument_row(master_df: pd.DataFrame, symbol: str):
    """Resolve a tradingsymbol to a master-list row (prefers NSE_EQ)."""
    if master_df is None or getattr(master_df, "empty", True):
        return None
    res = master_df[master_df["tradingsymbol"] == symbol.strip().upper()]
    if not res.empty:
        if "segment" in res.columns and "NSE_EQ" in res["segment"].values:
            return res[res["segment"] == "NSE_EQ"].iloc[0]
        return res.iloc[0]
    return None


def resolve_instrument_for_download(master_df: pd.DataFrame, symbol: str, *, broker: str | None = None, auth_dict: dict | None = None):
    """Resolve a typed symbol for download.

    OpenAlgo tries a live exact match from ``/api/v1/search`` first so broker-specific
    symbols are not limited to the cached Upstox master. Offline or unmatched symbols
    fall back to :func:`get_instrument_row`.
    """
    text = str(symbol or "").strip()
    if broker == "OpenAlgo" and text and isinstance(auth_dict, dict):
        host = str(auth_dict.get("host_url") or "").strip()
        key = str(auth_dict.get("api_key") or "").strip()
        if key:
            try:
                from quantdesk.brokers.openalgo import match_openalgo_instrument, search_openalgo_symbols

                hits = search_openalgo_symbols(host, key, text)
                picked = match_openalgo_instrument(hits, text)
                if picked is not None:
                    return pd.Series(picked)
            except Exception:  # noqa: BLE001
                pass
    return get_instrument_row(master_df, text)


def render_master_contract_controls(broker: str, key_prefix: str) -> None:
    """Show master-contract status (valid instrument count + last update) and a refresh button.

    Refreshing only re-downloads the public instrument master; it never touches orders or
    broker sessions. On success the session's cached master list/meta is dropped so every
    page picks up the fresh contract on the next rerun.
    """
    import datetime as _dt

    from quantdesk.data.master_list import get_master_contract_info, refresh_master_contract

    info = get_master_contract_info(broker)
    c_status, c_btn = st.columns([3, 1])
    with c_status:
        if info.get("exists"):
            updated = info.get("updated_at") or "unknown"
            try:
                updated = _dt.datetime.fromisoformat(str(updated)).strftime("%d %b %Y, %I:%M %p")
            except ValueError:
                pass
            src = info.get("source") or ""
            src_txt = "complete.json.gz" if "complete.json.gz" in src else src
            st.caption(
                f"📇 Master contract ({broker}): **{int(info.get('count') or 0):,}** valid instruments · "
                f"last updated **{updated}**" + (f" · source `{src_txt}`" if src_txt else "")
            )
        else:
            st.caption(f"📇 Master contract ({broker}): not cached yet — it downloads on first use.")
    with c_btn:
        if st.button("🔄 Refresh Master Contract", key=f"{key_prefix}_refresh_master_btn", width="stretch"):
            with st.spinner(f"Downloading fresh {broker} master contract…"):
                try:
                    fresh = refresh_master_contract(broker)
                except Exception as exc:  # noqa: BLE001
                    fresh = None
                    st.error(f"Master contract refresh failed: {exc}")
            if fresh is not None and not fresh.empty:
                for k in (f"_master_df_{broker}", f"_master_meta_{broker}"):
                    st.session_state.pop(k, None)
                if broker in ("Upstox", "OpenAlgo"):
                    for b in ("Upstox", "OpenAlgo"):
                        for k in (f"_master_df_{b}", f"_master_meta_{b}"):
                            st.session_state.pop(k, None)
                st.session_state[f"_{key_prefix}_master_refreshed"] = len(fresh)
                st.rerun()
            elif fresh is not None:
                st.warning("Master contract refresh returned no instruments; the previous cache was kept.")
    n = st.session_state.pop(f"_{key_prefix}_master_refreshed", None)
    if n:
        st.success(f"✅ Master contract refreshed: {int(n):,} valid instruments.")
