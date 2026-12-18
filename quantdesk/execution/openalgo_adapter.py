"""
quantdesk.execution.openalgo_adapter — the only OpenAlgo HTTP client.

QuantDesk owns research, data, backtesting, optimisation, and the UI. This
module is the execution boundary: broker login/token checks, analyzer (sandbox)
status, quotes, history, live option-symbol resolution, and order routing.
It does not import the ``openalgo`` SDK.

Supported API
-------------
Written against **OpenAlgo 2.0.4.2** (REST ``/api/v1``), the release this code
was checked against. Schemas are the strict Marshmallow bodies documented at
https://docs.openalgo.in/api-documentation/v1 — a field the schema does not
declare returns HTTP 400. An OpenAlgo upgrade should be absorbed here, not in
the live runner, the download helpers, or the Flask blueprint.

``OPENALGO_API_VERSION`` is that server release. ``OPENALGO_REST_PREFIX`` is
the REST revision (``/api/v1``).

Safety
------
``POST /api/v1/closeposition`` squares off every open position on the account
(``strategy`` is only a label). This module never calls it. Exits are one
symbol: read the position book and send an offsetting order for that symbol.
"""
from __future__ import annotations

import math
import re
import time
from datetime import datetime, timedelta
from typing import Any, Callable
from zoneinfo import ZoneInfo

import pandas as pd
import requests

from quantdesk.brokers.openalgo import (
    DEFAULT_HOST_URL,
    _EXCHANGE_MAP,
    _clean_str,
    _normalize_interval,
    normalize_host_url,
    normalize_openalgo_exchange,
)
from quantdesk.core.logging import get_logger

log = get_logger("execution.openalgo_adapter")

# Server release this adapter was written against. REST paths stay /api/v1.
OPENALGO_API_VERSION = "2.0.4.2"
OPENALGO_REST_PREFIX = "/api/v1"
ACCOUNT_CLOSE_ENDPOINT = "/api/v1/closeposition"

_IST = ZoneInfo("Asia/Kolkata")
_VALID_ACTIONS = frozenset({"BUY", "SELL"})
_VALID_PRICETYPES = frozenset({"MARKET", "LIMIT", "SL", "SL-M"})
_VALID_PRODUCTS = frozenset({"MIS", "CNC", "NRML"})
_VALID_OPTION_TYPES = frozenset({"CE", "PE"})
_UNDERLYING_EXCHANGE = {"NIFTY": "NSE_INDEX", "SENSEX": "BSE_INDEX"}
_ACCOUNT_WIDE_SYMBOLS = frozenset({"", "*", "ALL", "ACCOUNT", "NONE"})
_MAX_STRIKE_STEPS = 50
_EXPIRY_RE = re.compile(
    r"^\d{2}(?:JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)\d{2}$"
)
_OHLCV_COLS = ["Open", "High", "Low", "Close", "Volume"]
_MODIFY_KEYS = (
    "apikey",
    "orderid",
    "strategy",
    "symbol",
    "action",
    "exchange",
    "pricetype",
    "product",
    "quantity",
    "price",
    "trigger_price",
    "disclosed_quantity",
)


class OpenAlgoAdapterError(ValueError):
    """Invalid arguments, or a refused account-wide close."""


def option_strike_offset(strike_offset: int, option_type: str) -> str:
    """Map an ATM±n step to OpenAlgo's ``offset`` code.

    ``0`` is ATM. A positive step is that many listed strikes above the
    underlying; a negative step is that many below. OpenAlgo labels the same
    strike ITM or OTM depending on the option type: a higher strike is OTM for
    a call and ITM for a put.
    """
    if isinstance(strike_offset, bool) or not isinstance(strike_offset, int):
        raise OpenAlgoAdapterError(
            f"strike_offset must be an integer from {-_MAX_STRIKE_STEPS} to {_MAX_STRIKE_STEPS}, "
            f"got {strike_offset!r}"
        )
    if strike_offset < -_MAX_STRIKE_STEPS or strike_offset > _MAX_STRIKE_STEPS:
        raise OpenAlgoAdapterError(
            f"strike_offset must be from {-_MAX_STRIKE_STEPS} to {_MAX_STRIKE_STEPS}, got {strike_offset}"
        )
    side = _clean_str(option_type).upper()
    if side not in _VALID_OPTION_TYPES:
        raise OpenAlgoAdapterError(
            f"Invalid option_type {option_type!r}; expected CE or PE"
        )
    if strike_offset == 0:
        return "ATM"
    steps = abs(strike_offset)
    higher = strike_offset > 0
    if side == "CE":
        kind = "OTM" if higher else "ITM"
    else:
        kind = "ITM" if higher else "OTM"
    return f"{kind}{steps}"


def _position_rows(body: dict[str, Any] | None) -> list | None:
    """Position/trade rows, or None when the payload is not a usable book."""
    if not isinstance(body, dict) or body.get("status") == "error":
        return None
    data = body.get("data", None)
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("positions", "trades", "data"):
            nested = data.get(key)
            if isinstance(nested, list):
                return nested
    return None


def _position_qty(row: dict[str, Any]) -> int:
    for key in ("quantity", "netqty", "net_quantity", "qty", "netQty"):
        if key not in row or row[key] in (None, ""):
            continue
        try:
            return int(float(row[key]))
        except (TypeError, ValueError):
            continue
    return 0


def _empty_bars_frame() -> pd.DataFrame:
    df = pd.DataFrame(columns=_OHLCV_COLS)
    df.index = pd.DatetimeIndex([], name="Timestamp")
    return df


def _as_ymd(val: Any) -> str:
    if hasattr(val, "strftime"):
        return val.strftime("%Y-%m-%d")
    text = _clean_str(val)
    return text[:10]


def _validate_positive_int(val: Any, field: str) -> int:
    if isinstance(val, bool):
        raise OpenAlgoAdapterError(f"{field} must be an integer >= 1, got {val!r}")
    if isinstance(val, float):
        if not val.is_integer():
            raise OpenAlgoAdapterError(f"{field} must be a whole integer >= 1, got {val!r}")
        num = int(val)
    else:
        try:
            num = int(val)
        except (TypeError, ValueError) as exc:
            raise OpenAlgoAdapterError(f"{field} must be an integer >= 1, got {val!r}") from exc
    if num < 1:
        raise OpenAlgoAdapterError(f"{field} must be >= 1, got {num}")
    return num


def _validate_finite_float(val: Any, field: str) -> float:
    if isinstance(val, bool):
        raise OpenAlgoAdapterError(f"{field} must be a finite number, got {val!r}")
    try:
        num = float(val)
    except (TypeError, ValueError) as exc:
        raise OpenAlgoAdapterError(f"{field} must be a number, got {val!r}") from exc
    if not pd.notna(num) or abs(num) == float("inf") or num <= 0:
        raise OpenAlgoAdapterError(f"{field} must be a finite number > 0, got {val!r}")
    return num


def _json_number(val: Any, field: str, *, allow_zero: bool) -> int | float:
    """JSON number for ModifyOrder. Whole values are sent as ints."""
    if isinstance(val, bool):
        raise OpenAlgoAdapterError(f"{field} must be a finite number, got {val!r}")
    try:
        num = float(val)
    except (TypeError, ValueError) as exc:
        raise OpenAlgoAdapterError(f"{field} must be a number, got {val!r}") from exc
    if not math.isfinite(num) or num < 0 or (num == 0 and not allow_zero):
        raise OpenAlgoAdapterError(
            f"{field} must be a finite number {'>= 0' if allow_zero else '> 0'}, got {val!r}"
        )
    if num.is_integer():
        return int(num)
    return num


def _analyzer_flags(data: dict[str, Any]) -> tuple[bool, str]:
    if "analyze_mode" in data and data["analyze_mode"] is not None:
        active = bool(data["analyze_mode"])
    elif "analyzer_active" in data and data["analyzer_active"] is not None:
        active = bool(data["analyzer_active"])
    else:
        active = _clean_str(data.get("mode")).lower() in ("analyze", "sandbox")
    mode = _clean_str(data.get("mode")) or ("analyze" if active else "live")
    return active, mode


def _is_account_close_url(url: str) -> bool:
    path = url.split("?", 1)[0].rstrip("/").lower()
    return path.endswith("/closeposition")


class OpenAlgoAdapter:
    """Strict REST client for OpenAlgo 2.0.4.2 (``/api/v1``).

    Public methods: :meth:`check_token`, :meth:`funds`, :meth:`quotes`,
    :meth:`history`, :meth:`resolve_option_symbol`, :meth:`place_order`,
    :meth:`modify_order`, :meth:`cancel_order`, :meth:`orderbook`,
    :meth:`positionbook`, :meth:`analyzer_status`, :meth:`confirm_analyzer_mode`,
    and symbol-scoped :meth:`close_position`.
    """

    def __init__(
        self,
        host_url: str = DEFAULT_HOST_URL,
        api_key: str = "",
        timeout: float = 10.0,
        post_fn: Callable[..., Any] | None = None,
    ) -> None:
        self.host_url: str = normalize_host_url(host_url)
        self.api_key: str = _clean_str(api_key)
        self.timeout: float = float(timeout)
        self._post_fn: Callable[..., Any] = post_fn or requests.post

    def __repr__(self) -> str:
        return (
            f"OpenAlgoAdapter(host_url={self.host_url!r}, "
            f"api_version={OPENALGO_API_VERSION!r})"
        )

    def _refuse_account_close(self, url: str) -> None:
        if _is_account_close_url(url):
            raise OpenAlgoAdapterError(
                "Refusing POST /api/v1/closeposition: it squares off every open "
                "position on the account. Close one symbol with close_position(symbol=...)."
            )

    def _call_post(self, url: str, payload: dict[str, Any]) -> Any:
        self._refuse_account_close(url)
        return self._post_fn(url, json=payload, timeout=self.timeout)

    def _post_json(self, endpoint: str, payload: dict[str, Any]) -> dict[str, Any]:
        """POST a strict JSON body and normalize transport errors into a dict."""
        url = f"{self.host_url}{endpoint}"
        self._refuse_account_close(url)
        if not self.api_key:
            return {"status": "error", "error": "OpenAlgo API key is required."}

        try:
            resp = self._post_fn(url, json=payload, timeout=self.timeout)
        except requests.exceptions.Timeout:
            return {"status": "error", "error": f"Timeout calling {endpoint} on {self.host_url}."}
        except requests.exceptions.ConnectionError:
            return {"status": "error", "error": f"Cannot connect to OpenAlgo at {self.host_url}."}
        except Exception as exc:  # noqa: BLE001
            return {"status": "error", "error": f"Request failed for {endpoint}: {exc}"}

        status_code = getattr(resp, "status_code", 200)
        try:
            body = resp.json()
        except Exception as exc:  # noqa: BLE001
            return {
                "status": "error",
                "error": f"Invalid JSON from {endpoint} (HTTP {status_code}): {exc}",
                "http_status": status_code,
            }

        if not isinstance(body, dict):
            if status_code >= 400:
                return {"status": "error", "error": f"OpenAlgo HTTP {status_code}", "data": body}
            return {"status": "success", "data": body}

        if status_code >= 400 or body.get("status") == "error":
            err = _clean_str(body.get("error") or body.get("message")) or f"OpenAlgo HTTP {status_code}"
            out = dict(body)
            out["status"] = "error"
            out["error"] = err
            return out

        return body

    def _auth_only_post(self, endpoint: str) -> dict[str, Any]:
        return self._post_json(endpoint, {"apikey": self.api_key})

    def _require_symbol(self, symbol: str, *, field: str = "symbol") -> str:
        clean = _clean_str(symbol)
        if not clean:
            raise OpenAlgoAdapterError(f"{field} must be a non-empty string")
        return clean

    def _order_enums(
        self,
        action: str,
        pricetype: str,
        product: str,
    ) -> tuple[str, str, str]:
        clean_action = _clean_str(action).upper()
        if clean_action not in _VALID_ACTIONS:
            raise OpenAlgoAdapterError(
                f"Invalid action {action!r}; expected one of {sorted(_VALID_ACTIONS)}"
            )
        clean_pricetype = _clean_str(pricetype).upper()
        if clean_pricetype not in _VALID_PRICETYPES:
            raise OpenAlgoAdapterError(
                f"Invalid pricetype {pricetype!r}; expected one of {sorted(_VALID_PRICETYPES)}"
            )
        clean_product = _clean_str(product).upper()
        if clean_product not in _VALID_PRODUCTS:
            raise OpenAlgoAdapterError(
                f"Invalid product {product!r}; expected one of {sorted(_VALID_PRODUCTS)}"
            )
        return clean_action, clean_pricetype, clean_product

    # --- Login / token, funds, books, analyzer ------------------------------
    def check_token(self) -> dict[str, Any]:
        """Verify the API key resolves to an active broker session.

        OpenAlgo performs broker login itself. ``POST /api/v1/ping`` is the
        token-validity check: success means the key and the broker session
        are both accepted. ``valid`` is False on HTTP 403, a bad key, or when
        the host is unreachable. The key is never logged.
        """
        res = self._auth_only_post("/api/v1/ping")
        data = res.get("data") if isinstance(res.get("data"), dict) else {}
        valid = res.get("status") != "error"
        broker = _clean_str(data.get("broker") or res.get("broker"))
        message = _clean_str(data.get("message") or res.get("message") or res.get("error"))
        out = dict(res)
        out["valid"] = valid
        out["broker"] = broker
        out["message"] = message or ("pong" if valid else "")
        return out

    def funds(self) -> dict[str, Any]:
        """``POST /api/v1/funds``."""
        return self._auth_only_post("/api/v1/funds")

    def orderbook(self) -> dict[str, Any]:
        """Order book via ``POST /api/v1/orderbook``."""
        return self._auth_only_post("/api/v1/orderbook")

    def positionbook(self) -> dict[str, Any]:
        """Position book via ``POST /api/v1/positionbook``."""
        return self._auth_only_post("/api/v1/positionbook")

    def tradebook(self) -> dict[str, Any]:
        """``POST /api/v1/tradebook``."""
        return self._auth_only_post("/api/v1/tradebook")

    def intervals(self) -> dict[str, Any]:
        """Supported history intervals via ``POST /api/v1/intervals``.

        The body is ``{"apikey": ...}`` only. The key is never logged. Transport
        and HTTP failures return ``{"status": "error", ...}`` and do not raise.
        This does not place orders or toggle analyzer mode.
        """
        return self._auth_only_post("/api/v1/intervals")

    def analyzer_status(self) -> dict[str, Any]:
        """Analyzer / sandbox mode via ``POST /api/v1/analyzer``.

        Does not toggle analyzer mode. A transport or HTTP error reports
        ``analyzer_active`` False and ``mode`` ``unknown``.
        """
        res = self._auth_only_post("/api/v1/analyzer")
        if res.get("status") == "error":
            return {
                **res,
                "analyzer_active": False,
                "mode": "unknown",
            }
        data = res.get("data") if isinstance(res.get("data"), dict) else res
        active, mode = _analyzer_flags(data if isinstance(data, dict) else {})
        out = dict(res)
        out.setdefault("analyzer_active", active)
        out.setdefault("mode", mode)
        return out

    def confirm_analyzer_mode(self) -> dict[str, Any]:
        """Confirm the account is already in analyzer (paper) mode.

        Reads ``POST /api/v1/analyzer`` with the API key only. Does not call
        ``/api/v1/analyzer/toggle`` and does not send a mode flag, so this
        cannot switch the account between paper and live.

        ``confirmed`` and ``paper_allowed`` are true only when analyzer mode
        is already active.
        """
        status = self.analyzer_status()
        active = bool(status.get("analyzer_active")) and status.get("status") != "error"
        mode = _clean_str(status.get("mode")) or "unknown"
        out = dict(status)
        out["confirmed"] = active
        out["paper_allowed"] = active
        out["mode"] = mode
        return out

    def probe_connection(self) -> tuple[bool, dict[str, Any]]:
        """Ping plus a non-fatal analyzer read. Same result shape as ``ping_openalgo``."""
        base_info: dict[str, Any] = {
            "latency_ms": None,
            "broker": "",
            "analyzer_active": False,
            "mode": "",
            "message": "",
        }
        if not self.api_key:
            base_info["message"] = "OpenAlgo API key is required."
            return False, base_info

        ping_url = f"{self.host_url}/api/v1/ping"
        t0 = time.perf_counter()
        try:
            resp = self._call_post(ping_url, {"apikey": self.api_key})
        except requests.exceptions.Timeout:
            base_info["message"] = f"Timeout connecting to OpenAlgo at {self.host_url}."
            return False, base_info
        except requests.exceptions.ConnectionError:
            base_info["message"] = f"Cannot connect to OpenAlgo at {self.host_url}."
            return False, base_info
        except requests.exceptions.RequestException as exc:
            base_info["message"] = f"OpenAlgo request failed: {exc}"
            return False, base_info

        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        base_info["latency_ms"] = latency_ms

        try:
            payload = resp.json()
        except Exception:  # noqa: BLE001
            payload = {}

        status_code = getattr(resp, "status_code", 200)
        if status_code != 200 or (isinstance(payload, dict) and payload.get("status") == "error"):
            err_msg = ""
            if isinstance(payload, dict):
                err_msg = _clean_str(payload.get("message") or payload.get("error"))
            base_info["message"] = err_msg or f"OpenAlgo HTTP {status_code}"
            return False, base_info

        data = payload.get("data") if isinstance(payload, dict) and isinstance(payload.get("data"), dict) else (
            payload if isinstance(payload, dict) else {}
        )
        broker = _clean_str(data.get("broker") or (payload.get("broker") if isinstance(payload, dict) else ""))
        message = _clean_str(
            data.get("message") or (payload.get("message") if isinstance(payload, dict) else "")
        ) or "pong"

        analyzer_active = False
        mode = "unknown"
        try:
            a_resp = self._call_post(
                f"{self.host_url}/api/v1/analyzer",
                {"apikey": self.api_key},
            )
            if getattr(a_resp, "status_code", 200) == 200:
                a_payload = a_resp.json()
                if isinstance(a_payload, dict) and a_payload.get("status") != "error":
                    a_data = a_payload.get("data") if isinstance(a_payload.get("data"), dict) else a_payload
                    if isinstance(a_data, dict):
                        analyzer_active, mode = _analyzer_flags(a_data)
        except Exception as exc:  # noqa: BLE001
            log.debug("OpenAlgo analyzer probe failed (non-fatal): %s", exc)

        return True, {
            "latency_ms": latency_ms,
            "broker": broker,
            "analyzer_active": analyzer_active,
            "mode": mode,
            "message": message,
        }

    # --- Market data --------------------------------------------------------
    def quotes(self, symbol: str, exchange: str) -> dict[str, Any]:
        """One quote snapshot via ``POST /api/v1/quotes``."""
        payload = {
            "apikey": self.api_key,
            "symbol": self._require_symbol(symbol),
            "exchange": normalize_openalgo_exchange(exchange),
        }
        return self._post_json("/api/v1/quotes", payload)

    def _history_payload(
        self,
        symbol: str,
        exchange: str,
        interval: str,
        start_date: Any,
        end_date: Any,
    ) -> dict[str, str]:
        return {
            "apikey": self.api_key,
            "symbol": _clean_str(symbol),
            "exchange": normalize_openalgo_exchange(exchange),
            "interval": _normalize_interval(interval),
            "start_date": _as_ymd(start_date),
            "end_date": _as_ymd(end_date),
        }

    def history(
        self,
        symbol: str,
        exchange: str,
        interval: str = "D",
        start_date: str | None = None,
        end_date: str | None = None,
        lookback_days: int = 10,
    ) -> dict[str, Any]:
        """``POST /api/v1/history``. Optional for live; the runner can pass bars itself.

        Dates are ``YYYY-MM-DD``. When either date is omitted, the missing side
        is filled from ``lookback_days`` ending today in IST.
        """
        self._require_symbol(symbol)
        if start_date is None or end_date is None:
            days = max(1, int(lookback_days or 10))
            end_dt = datetime.now(_IST).date()
            start_dt = end_dt - timedelta(days=days)
            if start_date is None:
                start_date = start_dt.strftime("%Y-%m-%d")
            if end_date is None:
                end_date = end_dt.strftime("%Y-%m-%d")
        payload = self._history_payload(symbol, exchange, interval, start_date, end_date)
        return self._post_json("/api/v1/history", payload)

    def open_history(
        self,
        session: Any,
        symbol: str,
        exchange: str,
        interval: str,
        start_date: Any,
        end_date: Any,
    ) -> Any:
        """Return the aiohttp context manager for one history POST.

        The download path owns the session and the candle DataFrame. The URL
        and the strict six-key body are built here.
        """
        payload = self._history_payload(symbol, exchange, interval, start_date, end_date)
        url = f"{self.host_url}/api/v1/history"
        self._refuse_account_close(url)
        return session.post(url, json=payload)

    def fetch_recent_bars(
        self,
        symbol: str,
        exchange: str,
        interval: str = "15m",
        lookback_days: int = 10,
    ) -> pd.DataFrame:
        """Recent OHLCV bars as a tz-naive IST DataFrame. Empty when history fails."""
        clean_symbol = _clean_str(symbol)
        if not clean_symbol or not self.api_key:
            return _empty_bars_frame()

        body = self.history(
            symbol=clean_symbol,
            exchange=exchange,
            interval=interval,
            lookback_days=lookback_days,
        )
        if body.get("status") == "error":
            log.warning(
                "OpenAlgo history error for %s:%s (%s): %s",
                normalize_openalgo_exchange(exchange),
                clean_symbol,
                _normalize_interval(interval),
                body.get("error", ""),
            )
            return _empty_bars_frame()

        rows = body.get("data", [])
        if not isinstance(rows, list) or not rows:
            return _empty_bars_frame()

        raw = pd.DataFrame(rows)
        if "timestamp" not in raw.columns:
            return _empty_bars_frame()

        ts_num = pd.to_numeric(raw["timestamp"], errors="coerce")
        if ts_num.notna().any():
            ts_parsed = pd.to_datetime(ts_num, unit="s", utc=True, errors="coerce")
            if ts_num.isna().any():
                str_ts = pd.to_datetime(raw.loc[ts_num.isna(), "timestamp"], errors="coerce", utc=True)
                ts_parsed = ts_parsed.fillna(str_ts)
            ts_ist = ts_parsed.dt.tz_convert(_IST).dt.tz_localize(None)
        else:
            ts_parsed = pd.to_datetime(raw["timestamp"], errors="coerce")
            if getattr(ts_parsed.dt, "tz", None) is not None:
                ts_ist = ts_parsed.dt.tz_convert(_IST).dt.tz_localize(None)
            else:
                ts_ist = ts_parsed

        out = pd.DataFrame(
            {
                "Timestamp": ts_ist,
                "Open": pd.to_numeric(raw.get("open"), errors="coerce"),
                "High": pd.to_numeric(raw.get("high"), errors="coerce"),
                "Low": pd.to_numeric(raw.get("low"), errors="coerce"),
                "Close": pd.to_numeric(raw.get("close"), errors="coerce"),
                "Volume": pd.to_numeric(
                    raw["volume"] if "volume" in raw.columns else 0, errors="coerce"
                ).fillna(0.0),
            }
        )
        out = (
            out.dropna(subset=["Timestamp", "Open", "High", "Low", "Close"])
            .sort_values("Timestamp")
            .drop_duplicates(subset=["Timestamp"], keep="last")
            .set_index("Timestamp")
        )
        out.index.name = "Timestamp"
        return out[_OHLCV_COLS]

    def resolve_option_symbol(
        self,
        underlying: str,
        option_type: str,
        strike_offset: int = 0,
        expiry_date: str | None = None,
        exchange: str | None = None,
    ) -> dict[str, Any]:
        """Resolve a live NIFTY or SENSEX contract at ATM±n via ``/api/v1/optionsymbol``.

        ``strike_offset`` ``0`` is ATM, positive is n strikes above the spot,
        negative is n below. The OpenAlgo ``offset`` (ATM / ITM / OTM) is
        derived from that step and the option type. ``expiry_date`` is
        ``DDMMMYY`` when the caller has one; otherwise OpenAlgo requires the
        expiry to be implied by the underlying. ``strike_int`` is omitted so
        the instrument master supplies the strike step.
        """
        name = _clean_str(underlying).upper()
        if name not in _UNDERLYING_EXCHANGE:
            raise OpenAlgoAdapterError(
                f"underlying must be NIFTY or SENSEX for live strike resolution, got {underlying!r}"
            )
        side = _clean_str(option_type).upper()
        offset = option_strike_offset(strike_offset, side)
        if exchange is None or not _clean_str(exchange):
            exch = _UNDERLYING_EXCHANGE[name]
        else:
            exch = normalize_openalgo_exchange(exchange)
        payload: dict[str, Any] = {
            "apikey": self.api_key,
            "underlying": name,
            "exchange": exch,
            "offset": offset,
            "option_type": side,
        }
        if expiry_date is not None and _clean_str(expiry_date):
            expiry = _clean_str(expiry_date).upper()
            if not _EXPIRY_RE.match(expiry):
                raise OpenAlgoAdapterError(
                    f"expiry_date must be DDMMMYY, got {expiry_date!r}"
                )
            payload["expiry_date"] = expiry
        body = self._post_json("/api/v1/optionsymbol", payload)
        out = dict(body)
        out.setdefault("requested_offset", offset)
        out.setdefault("underlying", name)
        return out

    def search(self, query: str, exchange: str = "") -> list[dict[str, Any]]:
        """``POST /api/v1/search``. Empty key or query returns no hits and does not post."""
        clean_query = _clean_str(query)
        if not self.api_key or not clean_query:
            return []

        payload: dict[str, str] = {"apikey": self.api_key, "query": clean_query}
        clean_exch = _clean_str(exchange)
        if clean_exch:
            payload["exchange"] = _EXCHANGE_MAP.get(clean_exch.upper(), clean_exch.upper())

        try:
            resp = self._call_post(f"{self.host_url}/api/v1/search", payload)
            if getattr(resp, "status_code", 200) != 200:
                log.warning("OpenAlgo search HTTP %s for query=%r", resp.status_code, clean_query)
                return []
            body = resp.json()
        except Exception as exc:  # noqa: BLE001
            log.warning("OpenAlgo search error for query=%r: %s", clean_query, exc)
            return []

        if isinstance(body, dict) and body.get("status") == "error":
            log.warning("OpenAlgo search error response: %s", body.get("message", ""))
            return []

        raw_hits = body.get("data", []) if isinstance(body, dict) else body
        if not isinstance(raw_hits, list):
            return []

        normalized: list[dict[str, Any]] = []
        for item in raw_hits:
            if not isinstance(item, dict):
                continue
            sym = _clean_str(item.get("tradingsymbol")) or _clean_str(item.get("symbol"))
            if not sym:
                continue
            lot_raw = item.get("lotsize") if item.get("lotsize") is not None else item.get("lot_size", 1)
            tick = item.get("tick_size")
            if tick is None:
                tick = item.get("ticksize")
            normalized.append(
                {
                    "tradingsymbol": sym,
                    "symbol": _clean_str(item.get("symbol")) or sym,
                    "brsymbol": _clean_str(item.get("brsymbol")) or sym,
                    "exchange": _clean_str(item.get("exchange")) or payload.get("exchange", ""),
                    "brexchange": _clean_str(item.get("brexchange")),
                    "name": _clean_str(item.get("name")) or sym,
                    "instrumenttype": _clean_str(
                        item.get("instrumenttype") or item.get("instrument_type")
                    ),
                    "lotsize": lot_raw,
                    "token": _clean_str(item.get("token")),
                    "tick_size": tick,
                    "expiry": _clean_str(item.get("expiry")),
                    "strike": item.get("strike"),
                }
            )
        return normalized

    # --- Orders -------------------------------------------------------------
    def place_order(
        self,
        symbol: str,
        exchange: str,
        action: str,
        quantity: int,
        product: str = "MIS",
        pricetype: str = "MARKET",
        price: float | None = None,
        trigger_price: float | None = None,
        strategy: str = "QuantDesk",
        disclosed_quantity: int | None = None,
    ) -> dict[str, Any]:
        """Place an order via ``POST /api/v1/placeorder`` with strict Marshmallow keys."""
        clean_symbol = self._require_symbol(symbol)
        clean_action, clean_pricetype, clean_product = self._order_enums(action, pricetype, product)
        qty = _validate_positive_int(quantity, "quantity")
        clean_exchange = normalize_openalgo_exchange(exchange)
        clean_strategy = _clean_str(strategy) or "QuantDesk"

        if clean_pricetype in ("LIMIT", "SL") and price is None:
            raise OpenAlgoAdapterError(f"price is required for {clean_pricetype} orders")
        if clean_pricetype in ("SL", "SL-M") and trigger_price is None:
            raise OpenAlgoAdapterError(f"trigger_price is required for {clean_pricetype} orders")

        payload: dict[str, Any] = {
            "apikey": self.api_key,
            "strategy": clean_strategy,
            "symbol": clean_symbol,
            "action": clean_action,
            "exchange": clean_exchange,
            "pricetype": clean_pricetype,
            "product": clean_product,
            "quantity": str(qty),
        }

        if clean_pricetype in ("LIMIT", "SL", "SL-M"):
            if price is not None:
                payload["price"] = str(_validate_finite_float(price, "price"))
            if trigger_price is not None:
                payload["trigger_price"] = str(_validate_finite_float(trigger_price, "trigger_price"))
            if disclosed_quantity is not None:
                if isinstance(disclosed_quantity, bool):
                    raise OpenAlgoAdapterError("disclosed_quantity must be an integer >= 0")
                try:
                    disc = int(disclosed_quantity)
                except (TypeError, ValueError) as exc:
                    raise OpenAlgoAdapterError(
                        f"disclosed_quantity must be an integer >= 0, got {disclosed_quantity!r}"
                    ) from exc
                if disc < 0:
                    raise OpenAlgoAdapterError(f"disclosed_quantity must be >= 0, got {disc}")
                payload["disclosed_quantity"] = str(disc)

        return self._post_json("/api/v1/placeorder", payload)

    def modify_order(
        self,
        orderid: str,
        symbol: str,
        exchange: str,
        action: str,
        quantity: int,
        product: str,
        pricetype: str,
        price: float = 0,
        trigger_price: float = 0,
        disclosed_quantity: int = 0,
        strategy: str = "QuantDesk",
    ) -> dict[str, Any]:
        """Modify one order via ``POST /api/v1/modifyorder``.

        ModifyOrderSchema requires all twelve fields and rejects any other key.
        Unused price, trigger, and disclosed quantity are sent as ``0``.
        """
        clean_order = self._require_symbol(orderid, field="orderid")
        clean_symbol = self._require_symbol(symbol)
        clean_action, clean_pricetype, clean_product = self._order_enums(action, pricetype, product)
        qty = _validate_positive_int(quantity, "quantity")
        payload = {
            "apikey": self.api_key,
            "orderid": clean_order,
            "strategy": _clean_str(strategy) or "QuantDesk",
            "symbol": clean_symbol,
            "action": clean_action,
            "exchange": normalize_openalgo_exchange(exchange),
            "pricetype": clean_pricetype,
            "product": clean_product,
            "quantity": qty,
            "price": _json_number(price, "price", allow_zero=True),
            "trigger_price": _json_number(trigger_price, "trigger_price", allow_zero=True),
            "disclosed_quantity": _json_number(
                disclosed_quantity, "disclosed_quantity", allow_zero=True
            ),
        }
        if set(payload) != set(_MODIFY_KEYS):
            raise OpenAlgoAdapterError("modify_order payload drifted from ModifyOrderSchema")
        if isinstance(payload["disclosed_quantity"], float):
            raise OpenAlgoAdapterError("disclosed_quantity must be a whole number")
        return self._post_json("/api/v1/modifyorder", payload)

    def cancel_order(self, orderid: str, strategy: str = "QuantDesk") -> dict[str, Any]:
        """Cancel one order via ``POST /api/v1/cancelorder``."""
        payload = {
            "apikey": self.api_key,
            "orderid": self._require_symbol(orderid, field="orderid"),
            "strategy": _clean_str(strategy) or "QuantDesk",
        }
        return self._post_json("/api/v1/cancelorder", payload)

    def cancel_all_orders(self, strategy: str = "QuantDesk") -> dict[str, Any]:
        """Cancel pending orders labeled with ``strategy`` via ``/api/v1/cancelallorder``.

        This is not a position exit. Account-wide ``/closeposition`` stays refused.
        """
        return self._post_json(
            "/api/v1/cancelallorder",
            {"apikey": self.api_key, "strategy": _clean_str(strategy) or "QuantDesk"},
        )

    def close_position(
        self,
        strategy: str = "QuantDesk",
        symbol: str | None = None,
        exchange: str | None = None,
        product: str | None = None,
    ) -> dict[str, Any]:
        """Close the open position in ``symbol`` only.

        ``POST /api/v1/closeposition`` squares off every open position on the
        account (``strategy`` is only a label). This method never calls it.
        A missing symbol, or a symbol of ``*`` / ``ALL`` / ``ACCOUNT``, is
        refused before any HTTP call. Otherwise the position book is read and
        one offsetting MARKET order is sent for the matching symbol.
        """
        clean_symbol = _clean_str(symbol).upper()
        if clean_symbol in _ACCOUNT_WIDE_SYMBOLS:
            raise OpenAlgoAdapterError(
                "symbol is required to close a position; refusing to flatten every open position"
            )
        if not _clean_str(exchange):
            raise OpenAlgoAdapterError("exchange is required to close a single symbol")

        book = self.positionbook()
        rows = _position_rows(book)
        if rows is None:
            return {
                "status": "error",
                "error": "Could not read broker positions; no close order was sent.",
                "closed": 0,
                "symbol": clean_symbol,
            }

        clean_exchange = normalize_openalgo_exchange(exchange)
        clean_product = _clean_str(product).upper()
        orders: list[dict[str, Any]] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            row_sym = _clean_str(row.get("symbol") or row.get("tradingsymbol")).upper()
            if row_sym != clean_symbol:
                continue
            row_ex = _clean_str(row.get("exchange")).upper()
            if row_ex:
                if normalize_openalgo_exchange(row_ex) != clean_exchange and row_ex != clean_exchange:
                    continue
            row_prod = _clean_str(row.get("product")).upper()
            if clean_product and row_prod and row_prod != clean_product:
                continue
            qty = _position_qty(row)
            if qty == 0:
                continue
            action = "SELL" if qty > 0 else "BUY"
            orders.append(
                self.place_order(
                    symbol=clean_symbol,
                    exchange=exchange,
                    action=action,
                    quantity=abs(qty),
                    product=row_prod or clean_product or "MIS",
                    pricetype="MARKET",
                    strategy=strategy,
                )
            )

        failed = [o for o in orders if isinstance(o, dict) and o.get("status") == "error"]
        if orders and len(failed) == len(orders):
            status = "error"
        else:
            status = "success"
        return {
            "status": status,
            "closed": len(orders) - len(failed),
            "orders": orders,
            "symbol": clean_symbol,
            "message": "No open position for this symbol" if not orders else "Closed symbol position",
            "error": failed[0].get("error") if failed and status == "error" else None,
        }
