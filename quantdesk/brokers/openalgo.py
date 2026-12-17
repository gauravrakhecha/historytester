"""
quantdesk.brokers.openalgo — OpenAlgo download helpers.

URL and exchange normalization stay here. Every OpenAlgo HTTP call (ping,
analyzer, search, history) is performed by
:class:`quantdesk.execution.openalgo_adapter.OpenAlgoAdapter`.
"""
from __future__ import annotations

from collections.abc import Mapping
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
}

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
    if low in _KNOWN_LOWER_INTERVALS:
        return low
    up = raw.upper()
    if up in _KNOWN_UPPER_INTERVALS:
        return up
    return raw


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


def ping_openalgo(host_url: str, api_key: str, timeout: float = 5.0) -> tuple[bool, dict]:
    """Check OpenAlgo connectivity via the execution adapter (ping + analyzer).

    Never raises on network, timeout, or non-200 errors. ``post_fn`` is the
    transport; the adapter owns the URL and the body.
    """
    from quantdesk.execution.openalgo_adapter import OpenAlgoAdapter

    adapter = OpenAlgoAdapter(host_url, api_key, timeout=timeout, post_fn=requests.post)
    return adapter.probe_connection()


def search_openalgo_symbols(
    host_url: str,
    api_key: str,
    query: str,
    exchange: str = "",
    timeout: float = 10.0,
) -> list[dict]:
    """Search instruments. The execution adapter posts ``/api/v1/search``."""
    from quantdesk.execution.openalgo_adapter import OpenAlgoAdapter

    adapter = OpenAlgoAdapter(host_url, api_key, timeout=timeout, post_fn=requests.post)
    return adapter.search(query, exchange=exchange)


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
