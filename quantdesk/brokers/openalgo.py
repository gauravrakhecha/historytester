"""
quantdesk.brokers.openalgo — OpenAlgo download helpers.

URL and exchange normalization stay here. Every OpenAlgo HTTP call (ping,
analyzer, search, history) is performed by
:class:`quantdesk.execution.openalgo_adapter.OpenAlgoAdapter`.
"""
from __future__ import annotations

import hashlib
import re
import time
from collections.abc import Mapping
from threading import Lock
from typing import Any

import pandas as pd
import requests

from quantdesk.brokers.base import raise_for_broker_status
from quantdesk.core.logging import get_logger

log = get_logger("brokers.openalgo")

DEFAULT_HOST_URL = "http://127.0.0.1:5000"

# Upstox / QuantDesk segment & exchange names -> OpenAlgo exchange codes
_EXCHANGE_MAP: dict[str, str] = {
    "NSE": "NSE",
    "NSE_EQ": "NSE",
    "NFO": "NFO",
    "NSE_FO": "NFO",
    "NSE_FO_FUT": "NFO",
    "NSE_FO_OPT": "NFO",
    "NSE_FNO": "NFO",
    "BSE": "BSE",
    "BSE_EQ": "BSE",
    "BFO": "BFO",
    "BSE_FO": "BFO",
    "BSE_FNO": "BFO",
    "MCX": "MCX",
    "MCX_FO": "MCX",
    "MCX_COMM": "MCX",
    "CDS": "CDS",
    "NCD_FO": "CDS",
    "NSE_CURRENCY": "CDS",
    "NSE_INDEX": "NSE_INDEX",
    "BSE_INDEX": "BSE_INDEX",
}

_INTERVAL_MAP: dict[str, str] = {
    "1 minute": "1m",
    "1minute": "1m",
    "1min": "1m",
    "3 minute": "3m",
    "3 minutes": "3m",
    "3min": "3m",
    "5 minute": "5m",
    "5 minutes": "5m",
    "5min": "5m",
    "10 minute": "10m",
    "10 minutes": "10m",
    "10min": "10m",
    "15 minute": "15m",
    "15 minutes": "15m",
    "15min": "15m",
    "30 minute": "30m",
    "30 minutes": "30m",
    "30min": "30m",
    "60 minute": "1h",
    "60 minutes": "1h",
    "1 hour": "1h",
    "day": "D",
    "1 day": "D",
    "1d": "D",
    "daily": "D",
    "week": "W",
    "1w": "W",
    "month": "M",
    # Canonical downloader labels (``1Minute``, ``1Day``, ``1Hour``, …).
    "3minute": "3m",
    "5minute": "5m",
    "10minute": "10m",
    "15minute": "15m",
    "30minute": "30m",
    "60minute": "1h",
    "1hour": "1h",
    "2hour": "2h",
    "3hour": "3h",
    "4hour": "4h",
    "1day": "D",
    "1week": "W",
    "1month": "M",
    "1second": "1s",
    "5second": "5s",
    "10second": "10s",
    "15second": "15s",
    "30second": "30s",
}

# OpenAlgo interval code -> QuantDesk downloader label.
# ``1h`` and ``60m`` share one label so the hourly bar is not also treated as a
# 60-minute resample of a 1-minute download.
_CODE_TO_LABEL: dict[str, str] = {
    "1s": "1Second",
    "5s": "5Second",
    "10s": "10Second",
    "15s": "15Second",
    "30s": "30Second",
    "45s": "45Second",
    "1m": "1Minute",
    "2m": "2Minute",
    "3m": "3Minute",
    "4m": "4Minute",
    "5m": "5Minute",
    "10m": "10Minute",
    "15m": "15Minute",
    "20m": "20Minute",
    "25m": "25Minute",
    "30m": "30Minute",
    "45m": "45Minute",
    "60m": "1Hour",
    "1h": "1Hour",
    "2h": "2Hour",
    "3h": "3Hour",
    "4h": "4Hour",
    "D": "1Day",
    "W": "1Week",
    "M": "1Month",
}

_INTERVAL_BUCKETS = ("seconds", "minutes", "hours", "days", "weeks", "months")
_LABEL_UNIT_RE = re.compile(r"^(\d+)(second|minute|hour)s?$")
_CODE_UNIT_RE = re.compile(r"^(\d+)\s*([smh])$", re.IGNORECASE)

DEFAULT_DOWNLOADER_INTERVALS = ["1 Minute", "Day", "Custom (Minutes)"]
_INTERVAL_TTL_SECONDS = 600.0
_SEARCH_TTL_SECONDS = 120.0
_CACHE_LOCK = Lock()
_INTERVAL_CACHE: dict[str, dict[str, Any]] = {}
_SEARCH_CACHE: dict[str, dict[str, Any]] = {}
_PROBE_SECRET_FIELDS = frozenset({
    "apikey",
    "api_key",
    "apisecret",
    "api_secret",
    "access_token",
    "secret",
    "password",
})

_KNOWN_LOWER_INTERVALS = frozenset({"1m", "3m", "5m", "10m", "15m", "30m", "1h", "2h", "4h"})
_KNOWN_UPPER_INTERVALS = frozenset({"D", "W", "M"})


def _clean_str(val: Any) -> str:
    """Convert scalar to stripped string, treating None/NaN as empty string."""
    if val is None:
        return ""
    try:
        if pd.isna(val):
            return ""
    except (TypeError, ValueError):
        pass
    s = str(val).strip()
    return "" if s.lower() == "nan" else s


def normalize_host_url(host_url: str | None) -> str:
    """Normalize an OpenAlgo base URL (default ``http://127.0.0.1:5000``, no trailing ``/``)."""
    raw = (host_url or "").strip().rstrip("/")
    if not raw:
        return DEFAULT_HOST_URL
    lower = raw.lower()
    if not (lower.startswith("http://") or lower.startswith("https://")):
        raw = f"http://{raw}"
    return raw


def normalize_openalgo_exchange(row_or_exch: Any) -> str:
    """Map an instrument row or segment/exchange string to an OpenAlgo exchange code."""
    if isinstance(row_or_exch, Mapping) or (
        not isinstance(row_or_exch, str) and hasattr(row_or_exch, "get")
    ):
        for key in ("openalgo_exchange", "segment", "exchange"):
            candidate = _clean_str(row_or_exch.get(key))
            if candidate:
                mapped = _EXCHANGE_MAP.get(candidate.upper())
                if mapped is not None:
                    return mapped
        return "NSE"

    candidate = _clean_str(row_or_exch)
    if not candidate:
        return "NSE"
    return _EXCHANGE_MAP.get(candidate.upper(), "NSE")


def _normalize_interval(interval: Any) -> str:
    """Map QuantDesk interval labels to OpenAlgo interval codes, passing through known codes."""
    raw = _clean_str(interval)
    if not raw:
        return "D"
    if raw in _KNOWN_LOWER_INTERVALS or raw in _KNOWN_UPPER_INTERVALS:
        return raw
    low = raw.lower()
    if low in _INTERVAL_MAP:
        return _INTERVAL_MAP[low]
    compact = re.sub(r"[\s_-]+", "", low)
    if compact in _INTERVAL_MAP:
        return _INTERVAL_MAP[compact]
    match = _LABEL_UNIT_RE.fullmatch(compact)
    if match:
        n = int(match.group(1))
        unit = match.group(2)
        if unit == "second":
            return f"{n}s"
        if unit == "minute":
            return "1h" if n == 60 else f"{n}m"
        return f"{n}h"
    if compact in {"1day", "day", "daily"}:
        return "D"
    if compact in {"1week", "week"}:
        return "W"
    if compact in {"1month", "month"}:
        return "M"
    if low in _KNOWN_LOWER_INTERVALS:
        return low
    up = raw.upper()
    if up in _KNOWN_UPPER_INTERVALS:
        return up
    return raw


def openalgo_interval_label(code: Any) -> str:
    """Map one OpenAlgo interval code to a QuantDesk downloader label.

    Known codes become canonical labels that round-trip through
    :func:`_normalize_interval` (``1m`` -> ``1Minute`` -> ``1m``,
    ``1h``/``60m`` -> ``1Hour`` -> ``1h``, ``D`` -> ``1Day`` -> ``D``).
    Any other non-empty code is preserved as-is so an unfamiliar broker
    interval still shows up in the selector.
    """
    raw = _clean_str(code)
    if not raw:
        return ""
    mapped = _CODE_TO_LABEL.get(raw) or _CODE_TO_LABEL.get(raw.lower()) or _CODE_TO_LABEL.get(raw.upper())
    if mapped:
        return mapped
    match = _CODE_UNIT_RE.fullmatch(raw)
    if match:
        n = int(match.group(1))
        unit = match.group(2).lower()
        if unit == "s":
            return f"{n}Second"
        if unit == "m":
            return "1Hour" if n == 60 else f"{n}Minute"
        return "1Hour" if n == 1 else f"{n}Hour"
    up = raw.upper()
    if up == "D":
        return "1Day"
    if up == "W":
        return "1Week"
    if up == "M":
        return "1Month"
    return raw


def labels_from_intervals_payload(payload: Any) -> list[str]:
    """Pull OpenAlgo interval buckets into ordered, de-duplicated QuantDesk labels."""
    data: Any = None
    if isinstance(payload, dict):
        inner = payload.get("data")
        if isinstance(inner, dict) and any(k in inner for k in _INTERVAL_BUCKETS):
            data = inner
        elif any(k in payload for k in _INTERVAL_BUCKETS):
            data = payload
        elif isinstance(inner, list):
            data = {"minutes": inner}
    if not isinstance(data, dict):
        return []

    labels: list[str] = []
    seen_labels: set[str] = set()
    seen_codes: set[str] = set()
    for bucket in _INTERVAL_BUCKETS:
        values = data.get(bucket)
        if values is None:
            values = data.get(bucket.rstrip("s"))
        if isinstance(values, str):
            values = [values]
        if not isinstance(values, list):
            continue
        for item in values:
            label = openalgo_interval_label(item)
            if not label or label in seen_labels:
                continue
            code = _normalize_interval(label)
            if code in seen_codes:
                continue
            seen_labels.add(label)
            seen_codes.add(code)
            labels.append(label)
    return labels


def describe_openalgo_intervals(
    broker: str,
    labels: list[str] | None,
    broker_name: str = "",
    *,
    fetch_ok: bool = False,
) -> dict[str, Any]:
    """Timeframe-selector options for a downloader page.

    Non-OpenAlgo brokers keep the historical default list. A connected OpenAlgo
    broker with a non-empty interval payload restricts the selector to those
    labels. An unreachable host, an error, or an empty payload falls back to
    the default list.
    """
    defaults = list(DEFAULT_DOWNLOADER_INTERVALS)
    if broker != "OpenAlgo":
        return {"options": defaults, "fallback": False, "caption": "", "live": False}
    clean = [str(x) for x in (labels or []) if str(x).strip()]
    if not fetch_ok or not clean:
        return {
            "options": defaults,
            "fallback": True,
            "caption": "OpenAlgo intervals unavailable; using the default interval list.",
            "live": False,
        }
    name = _clean_str(broker_name) or "broker"
    return {
        "options": clean,
        "fallback": False,
        "caption": f"Supported intervals for {name} via OpenAlgo",
        "live": True,
    }


_PAPER_MODES = frozenset({"analyze", "sandbox", "paper"})


def connection_mode_label(
    info: Mapping | None = None,
    *,
    reachable: bool | None = None,
    ping_ok: bool | None = None,
) -> str:
    """Paper, Live, Unknown, Error, or Unreachable.

    A failed or missing analyzer read is Unknown. It is Live only when the
    probe explicitly reported live mode. Unreachable and Error are for the
    host and the ping, before any analyzer label is chosen.
    """
    if reachable is False:
        return "Unreachable"
    if ping_ok is False:
        return "Error"
    data = dict(info or {})
    mode = str(data.get("mode") or "").strip().lower()
    if bool(data.get("analyzer_active")) or mode in _PAPER_MODES:
        return "Paper"
    if mode == "live":
        return "Live"
    return "Unknown"


def public_probe_info(info: Mapping | None, secret: str = "") -> dict:
    """Copy a probe payload with credential fields removed and the secret redacted."""
    secret_s = _clean_str(secret)
    out: dict[str, Any] = {}
    for key, value in dict(info or {}).items():
        if str(key).lower() in _PROBE_SECRET_FIELDS:
            continue
        if isinstance(value, str) and secret_s and secret_s in value:
            value = value.replace(secret_s, "***")
        out[key] = value
    return out


def format_openalgo_status_line(
    info: Mapping | None = None,
    *,
    reachable: bool | None = None,
    ping_ok: bool | None = None,
    secret: str = "",
) -> str:
    """Compact status line: ``Connected · upstox · Paper (Analyzer)``.

    Mode text is ``Live``, ``Paper (Analyzer)``, or ``Unknown``. The API key
    is never included.
    """
    data = public_probe_info(info, secret=secret)
    mode = connection_mode_label(data, reachable=reachable, ping_ok=ping_ok)
    if mode == "Paper":
        mode_txt = "Paper (Analyzer)"
    elif mode == "Live":
        mode_txt = "Live"
    else:
        mode_txt = "Unknown"
    broker = _clean_str(data.get("broker")) or "unknown"
    secret_s = _clean_str(secret)
    if broker in {"", "***"} or (secret_s and (broker == secret_s or secret_s in broker)):
        broker = "unknown"
    connected = bool(ping_ok) and reachable is not False
    state = "Connected" if connected else "Offline"
    return f"{state} · {broker} · {mode_txt}"


def openalgo_login_url(host_url: str | None) -> str:
    """OpenAlgo broker-login page for a host URL (``{normalized}/auth/login``)."""
    return f"{normalize_host_url(host_url)}/auth/login"


def api_key_fingerprint(api_key: str) -> str:
    """Short hash of an API key for cache identity. Not reversible, not the key."""
    raw = _clean_str(api_key)
    if not raw:
        return "none"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def openalgo_cache_id(host_url: str | None, api_key: str) -> str:
    """Cache identity ``host|fingerprint``. The raw API key is not part of the id."""
    return f"{normalize_host_url(host_url)}|{api_key_fingerprint(api_key)}"


def _script_session_bucket(name: str) -> dict | None:
    """Return a dict in ``st.session_state`` when a Streamlit script is running."""
    try:
        from streamlit.runtime.scriptrunner import get_script_run_ctx

        if get_script_run_ctx() is None:
            return None
        import streamlit as st

        bucket = st.session_state.get(name)
        if not isinstance(bucket, dict):
            bucket = {}
            st.session_state[name] = bucket
        return bucket
    except Exception:  # noqa: BLE001
        return None


def clear_openalgo_gateway_cache() -> None:
    """Drop in-process interval and symbol-search caches (and the session copies)."""
    with _CACHE_LOCK:
        _INTERVAL_CACHE.clear()
        _SEARCH_CACHE.clear()
    for name in ("openalgo_intervals_cache", "openalgo_search_cache"):
        bucket = _script_session_bucket(name)
        if bucket is not None:
            bucket.clear()


def invalidate_openalgo_interval_cache(host_url: str | None, api_key: str) -> None:
    """Forget cached intervals for one host and key fingerprint."""
    key = openalgo_cache_id(host_url, api_key)
    with _CACHE_LOCK:
        _INTERVAL_CACHE.pop(key, None)
    bucket = _script_session_bucket("openalgo_intervals_cache")
    if bucket is not None:
        bucket.pop(key, None)


def _read_ttl_cache(store: dict[str, dict[str, Any]], key: str, now: float, ttl: float) -> dict | None:
    with _CACHE_LOCK:
        hit = store.get(key)
    if not hit:
        return None
    if now - float(hit.get("fetched_at") or 0) > ttl:
        return None
    return hit


def _write_ttl_cache(store: dict[str, dict[str, Any]], key: str, record: dict[str, Any]) -> None:
    with _CACHE_LOCK:
        store[key] = record
        if len(store) > 64:
            oldest = min(store, key=lambda k: float(store[k].get("fetched_at") or 0))
            store.pop(oldest, None)


def fetch_openalgo_intervals(
    host_url: str,
    api_key: str,
    timeout: float = 5.0,
) -> tuple[bool, list[str], dict]:
    """POST ``/api/v1/intervals`` and map the buckets to QuantDesk labels.

    Returns ``(ok, labels, info)``. Network errors, non-success payloads, and
    empty interval lists return ``(False, [], info)`` and never raise. ``info``
    does not contain the API key.
    """
    secret = _clean_str(api_key)
    try:
        from quantdesk.execution.openalgo_adapter import OpenAlgoAdapter

        adapter = OpenAlgoAdapter(host_url, secret, timeout=timeout, post_fn=requests.post)
        payload = adapter.intervals()
    except Exception as exc:  # noqa: BLE001
        log.warning("OpenAlgo intervals request failed: %s", type(exc).__name__)
        return False, [], public_probe_info(
            {"status": "error", "message": "OpenAlgo intervals request failed."},
            secret=secret,
        )

    if not isinstance(payload, dict):
        return False, [], {"status": "error", "message": "OpenAlgo intervals response was empty."}

    safe = public_probe_info(payload, secret=secret)
    if payload.get("status") == "error" or not secret:
        message = _clean_str(safe.get("message") or safe.get("error")) or "OpenAlgo intervals request failed."
        safe["status"] = "error"
        safe["message"] = message
        return False, [], safe

    labels = labels_from_intervals_payload(payload)
    if not labels:
        safe["status"] = safe.get("status") or "success"
        safe["message"] = "OpenAlgo returned no supported intervals."
        return False, [], safe

    safe["status"] = safe.get("status") or "success"
    safe["intervals"] = list(labels)
    return True, labels, safe


def get_cached_openalgo_intervals(
    host_url: str,
    api_key: str,
    *,
    refresh: bool = False,
    ttl: float = _INTERVAL_TTL_SECONDS,
    timeout: float = 5.0,
    now: float | None = None,
) -> tuple[bool, list[str], dict]:
    """Return supported intervals, reusing a per-host fingerprint cache.

    The cache lives in ``st.session_state`` while a Streamlit script is running
    and in a process-local TTL map otherwise. ``refresh=True`` bypasses both.
    """
    key = openalgo_cache_id(host_url, api_key)
    clock = time.time() if now is None else float(now)
    session_bucket = _script_session_bucket("openalgo_intervals_cache")
    if not refresh:
        hit = None
        if session_bucket is not None:
            cached = session_bucket.get(key)
            if isinstance(cached, dict) and clock - float(cached.get("fetched_at") or 0) <= ttl:
                hit = cached
        if hit is None:
            hit = _read_ttl_cache(_INTERVAL_CACHE, key, clock, ttl)
        if hit is not None:
            return bool(hit.get("ok")), list(hit.get("labels") or []), dict(hit.get("info") or {})

    ok, labels, info = fetch_openalgo_intervals(host_url, api_key, timeout=timeout)
    record = {
        "fetched_at": clock,
        "ok": ok,
        "labels": list(labels),
        "info": public_probe_info(info, secret=api_key),
    }
    _write_ttl_cache(_INTERVAL_CACHE, key, record)
    if session_bucket is not None:
        session_bucket[key] = record
    return ok, list(labels), dict(record["info"])


def ping_openalgo(host_url: str, api_key: str, timeout: float = 5.0) -> tuple[bool, dict]:
    """Check OpenAlgo connectivity via the execution adapter (ping + analyzer).

    Never raises on network, timeout, or non-200 errors. ``post_fn`` is the
    transport; the adapter owns the URL and the body.
    """
    from quantdesk.execution.openalgo_adapter import OpenAlgoAdapter

    adapter = OpenAlgoAdapter(host_url, api_key, timeout=timeout, post_fn=requests.post)
    return adapter.probe_connection()


def format_openalgo_instrument_label(symbol: str, exchange: str, name: str) -> str:
    """``RELIANCE [NSE] — RELIANCE INDUSTRIES LTD``."""
    sym = _clean_str(symbol)
    exch = _clean_str(exchange)
    base = f"{sym} [{exch}]" if exch else sym
    nice = _clean_str(name)
    if nice and nice.upper() != sym.upper():
        return f"{base} — {nice}"
    return base


def _segment_for_openalgo(exchange: str, _instrumenttype: str) -> str:
    ex = _clean_str(exchange).upper()
    if ex in ("NSE_INDEX", "BSE_INDEX"):
        return ex
    if ex == "NSE":
        return "NSE_EQ"
    if ex == "BSE":
        return "BSE_EQ"
    if ex == "NFO":
        return "NSE_FO"
    if ex == "BFO":
        return "BSE_FO"
    if ex == "MCX":
        return "MCX_FO"
    if ex == "CDS":
        return "CDS"
    if ex == "BCD":
        return "BCD"
    return ex or "NSE_EQ"


def _asset_class_for_openalgo(exchange: str, instrumenttype: str, symbol: str, name: str) -> str:
    ex = _clean_str(exchange).upper()
    kind = _clean_str(instrumenttype).upper()
    blob = f"{symbol} {name}".upper()
    if ex in ("NSE_INDEX", "BSE_INDEX") or kind == "INDEX":
        return "Index"
    if kind in {"CE", "PE"} or "OPT" in kind:
        return "Options"
    if kind == "FUT" or kind.startswith("FUT"):
        return "Futures"
    if ex == "MCX":
        return "Commodity"
    if ex in {"CDS", "BCD"}:
        return "Currency"
    if "ETF" in blob or "BEES" in blob:
        return "ETF"
    return "Stock"


def openalgo_search_hit_to_instrument(item: Mapping | None) -> dict | None:
    """Convert one OpenAlgo ``/api/v1/search`` row into a QuantDesk instrument row.

    ``tradingsymbol`` is OpenAlgo's ``symbol`` (the value ``fetch_single`` sends)
    and ``openalgo_exchange`` is OpenAlgo's ``exchange``. Broker-native
    ``brsymbol`` / ``brexchange`` are kept beside them.
    """
    if not isinstance(item, Mapping):
        return None
    symbol = _clean_str(item.get("symbol")) or _clean_str(item.get("tradingsymbol"))
    if not symbol:
        return None
    raw_exchange = (
        _clean_str(item.get("openalgo_exchange"))
        or _clean_str(item.get("exchange"))
        or "NSE"
    )
    exchange = normalize_openalgo_exchange(
        {"openalgo_exchange": raw_exchange, "segment": item.get("segment"), "exchange": raw_exchange}
    )
    name = _clean_str(item.get("name")) or symbol
    brsymbol = _clean_str(item.get("brsymbol")) or symbol
    brexchange = _clean_str(item.get("brexchange")) or exchange
    instrumenttype = _clean_str(item.get("instrumenttype") or item.get("instrument_type"))
    token = _clean_str(item.get("token"))
    lot_raw = item.get("lotsize")
    if lot_raw is None:
        lot_raw = item.get("lot_size", 1)
    expiry = _clean_str(item.get("expiry"))
    strike = item.get("strike")
    tick = item.get("tick_size")
    if tick is None:
        tick = item.get("ticksize")
    segment = _clean_str(item.get("segment")) or _segment_for_openalgo(exchange, instrumenttype)
    instrument_key = f"{exchange}|{token}" if token else f"{exchange}|{symbol}"
    return {
        "tradingsymbol": symbol,
        "symbol": symbol,
        "brsymbol": brsymbol,
        "name": name,
        "exchange": exchange,
        "openalgo_exchange": exchange,
        "brexchange": brexchange,
        "segment": segment,
        "instrument_key": instrument_key,
        "instrument_type": instrumenttype,
        "instrumenttype": instrumenttype,
        "lotsize": lot_raw if lot_raw is not None else 1,
        "tick_size": tick if tick is not None else "",
        "expiry": expiry,
        "strike": strike if strike is not None else "",
        "token": token,
        "label": format_openalgo_instrument_label(symbol, exchange, name),
        "asset_class": _asset_class_for_openalgo(exchange, instrumenttype, symbol, name),
    }


def _disambiguate_instrument_labels(rows: list[dict]) -> list[dict]:
    counts: dict[str, int] = {}
    for row in rows:
        counts[row["label"]] = counts.get(row["label"], 0) + 1
    seen: dict[str, int] = {}
    for row in rows:
        label = row["label"]
        if counts.get(label, 0) < 2:
            continue
        seen[label] = seen.get(label, 0) + 1
        extra = _clean_str(row.get("instrumenttype")) or _clean_str(row.get("token")) or str(seen[label])
        row["label"] = f"{label} · {extra}"
    return rows


def search_openalgo_symbols(
    host_url: str,
    api_key: str,
    query: str,
    exchange: str = "",
    timeout: float = 10.0,
) -> list[dict]:
    """Search instruments via OpenAlgo ``POST /api/v1/search``.

    Hits are QuantDesk instrument rows (``tradingsymbol``, ``openalgo_exchange``,
    ``label``, …). Network and API errors return an empty list and do not raise.
    """
    from quantdesk.execution.openalgo_adapter import OpenAlgoAdapter

    try:
        adapter = OpenAlgoAdapter(host_url, api_key, timeout=timeout, post_fn=requests.post)
        hits = adapter.search(query, exchange=exchange)
    except Exception as exc:  # noqa: BLE001
        log.warning("OpenAlgo symbol search failed: %s", type(exc).__name__)
        return []

    rows: list[dict] = []
    for hit in hits or []:
        row = openalgo_search_hit_to_instrument(hit)
        if row is not None:
            rows.append(row)
    return _disambiguate_instrument_labels(rows)


def match_openalgo_instrument(hits: list[dict] | None, query: str) -> dict | None:
    """Pick an exact symbol match, preferring cash NSE over derivatives.

    Fuzzy leftovers are ignored so a bulk symbol cannot download the wrong
    contract. Returns ``None`` when nothing matches exactly.
    """
    q = _clean_str(query).upper()
    if not q or not hits:
        return None
    exact = [
        hit for hit in hits
        if _clean_str(hit.get("tradingsymbol")).upper() == q
        or _clean_str(hit.get("symbol")).upper() == q
        or _clean_str(hit.get("brsymbol")).upper() == q
    ]
    if not exact:
        return None
    order = {
        "NSE": 0,
        "BSE": 1,
        "NSE_INDEX": 2,
        "BSE_INDEX": 3,
        "NFO": 4,
        "BFO": 5,
        "MCX": 6,
        "CDS": 7,
        "BCD": 8,
    }
    exact.sort(key=lambda hit: order.get(_clean_str(hit.get("openalgo_exchange")).upper(), 9))
    return exact[0]


def cached_search_openalgo_symbols(
    host_url: str,
    api_key: str,
    query: str,
    exchange: str = "",
    *,
    refresh: bool = False,
    ttl: float = _SEARCH_TTL_SECONDS,
    timeout: float = 10.0,
    now: float | None = None,
) -> list[dict]:
    """Session/TTL cache around :func:`search_openalgo_symbols` for Streamlit reruns."""
    q = _clean_str(query)
    if not q:
        return []
    key = f"{openalgo_cache_id(host_url, api_key)}|{q.upper()}|{_clean_str(exchange).upper()}"
    clock = time.time() if now is None else float(now)
    session_bucket = _script_session_bucket("openalgo_search_cache")
    if not refresh:
        hit = None
        if session_bucket is not None:
            cached = session_bucket.get(key)
            if isinstance(cached, dict) and clock - float(cached.get("fetched_at") or 0) <= ttl:
                hit = cached
        if hit is None:
            hit = _read_ttl_cache(_SEARCH_CACHE, key, clock, ttl)
        if hit is not None:
            return [dict(row) for row in hit.get("rows") or []]

    rows = search_openalgo_symbols(host_url, api_key, q, exchange=exchange, timeout=timeout)
    record = {"fetched_at": clock, "rows": [dict(row) for row in rows]}
    _write_ttl_cache(_SEARCH_CACHE, key, record)
    if session_bucket is not None:
        session_bucket[key] = record
    return [dict(row) for row in rows]


async def fetch_single(session, row, interval, start_dt, end_dt, auth_dict) -> pd.DataFrame:
    """Fetch one date-chunk of OHLCV history. The adapter posts ``/api/v1/history``."""
    from quantdesk.execution.openalgo_adapter import OpenAlgoAdapter

    auth = auth_dict or {}
    host_url = normalize_host_url(auth.get("host_url"))
    apikey = _clean_str(auth.get("api_key"))
    oa_int = _normalize_interval(interval)
    symbol = (
        _clean_str(row.get("tradingsymbol"))
        or _clean_str(row.get("symbol"))
        or _clean_str(row.get("instrument_key"))
    )
    exchange = normalize_openalgo_exchange(row)
    start_str = start_dt.strftime("%Y-%m-%d") if hasattr(start_dt, "strftime") else str(start_dt)[:10]
    end_str = end_dt.strftime("%Y-%m-%d") if hasattr(end_dt, "strftime") else str(end_dt)[:10]

    adapter = OpenAlgoAdapter(host_url, apikey)
    async with adapter.open_history(
        session,
        symbol=symbol,
        exchange=exchange,
        interval=oa_int,
        start_date=start_str,
        end_date=end_str,
    ) as resp:
        if resp.status == 200:
            body = await resp.json()
            if isinstance(body, dict) and body.get("status") == "error":
                log.warning(
                    "OpenAlgo history returned status=error for %s:%s (%s): %s",
                    exchange, symbol, oa_int, body.get("message", ""),
                )
                return pd.DataFrame()
            rows = body.get("data", []) if isinstance(body, dict) else []
            if not rows:
                return pd.DataFrame()

            raw = pd.DataFrame(rows)
            if "timestamp" not in raw.columns:
                return pd.DataFrame()

            ts_epoch = pd.to_numeric(raw["timestamp"], errors="coerce")
            ts_ist = (
                pd.to_datetime(ts_epoch, unit="s", utc=True)
                .dt.tz_convert("Asia/Kolkata")
                .dt.tz_localize(None)
            )
            out = pd.DataFrame(
                {
                    "Timestamp": ts_ist,
                    "Open": pd.to_numeric(raw["open"], errors="coerce"),
                    "High": pd.to_numeric(raw["high"], errors="coerce"),
                    "Low": pd.to_numeric(raw["low"], errors="coerce"),
                    "Close": pd.to_numeric(raw["close"], errors="coerce"),
                    "Volume": pd.to_numeric(
                        raw["volume"] if "volume" in raw.columns else 0,
                        errors="coerce",
                    ).fillna(0),
                }
            )
            if "oi" in raw.columns:
                oi = pd.to_numeric(raw["oi"], errors="coerce")
                if not oi.isna().all():
                    out["OI"] = oi

            out = out.dropna(subset=["Timestamp"]).sort_values("Timestamp").reset_index(drop=True)
            return out

        raise_for_broker_status("OpenAlgo", resp.status, resp.headers)
