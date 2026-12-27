"""
quantdesk.brokers.upstox — Upstox candle fetch + options endpoints.

Ports the Upstox branch of ``fetch_chunk_async`` (upstox_app.py:528-540) and the options
helpers ``get_available_expiries`` (659-677) and ``get_expired_contracts`` (679-693). The
options helpers returned via ``st.error/st.warning`` in the monolith; here they return
``(data, error_message)`` so the UI layer decides how to display it.
"""
from __future__ import annotations

import asyncio

import aiohttp
import pandas as pd
import requests

from quantdesk.brokers.base import CANDLE_COLUMNS, raise_for_broker_status
from quantdesk.core.logging import get_logger
from quantdesk.data.loader import normalize_timestamps

log = get_logger("brokers.upstox")


def candles_to_frame(candles) -> pd.DataFrame:
    """Build an OHLCV frame from Upstox candle rows, as tz-naive IST wall-clock.

    Upstox stamps candles with an offset (``+05:30``, sometimes ``+00:00``).
    Dropping the offset with ``tz_localize(None)`` keeps the UTC wall-clock and
    shifts a midnight IST daily bar onto the previous evening. Convert to
    Asia/Kolkata first, then drop the timezone.
    """
    if not candles:
        return pd.DataFrame()
    df = pd.DataFrame(candles, columns=CANDLE_COLUMNS[: len(candles[0])])
    df["Timestamp"] = normalize_timestamps(df["Timestamp"])
    return df


async def fetch_single(session, row, interval, start_dt, end_dt, auth_dict) -> pd.DataFrame:
    start_str = start_dt.strftime("%Y-%m-%d")
    end_str = end_dt.strftime("%Y-%m-%d")
    v3_interval = "1minute" if interval == "1 Minute" else "day"
    url = (
        f"https://api.upstox.com/v2/historical-candle/"
        f"{row['instrument_key']}/{v3_interval}/{end_str}/{start_str}"
    )
    headers = {"Accept": "application/json", "Authorization": f"Bearer {auth_dict['access_token']}"}
    async with session.get(url, headers=headers) as resp:
        if resp.status == 200:
            data = await resp.json()
            candles = data.get("data", {}).get("candles", [])
            if candles:
                return candles_to_frame(candles)
            return pd.DataFrame()
        raise_for_broker_status("Upstox", resp.status, resp.headers)


# --- options endpoints (sync; used by the Options Chain page) ----------------
def get_available_expiries(instrument_key, token):
    """Return (expiries_list, error_message_or_None)."""
    url = "https://api.upstox.com/v2/expired-instruments/expiries"
    headers = {"Accept": "application/json", "Authorization": f"Bearer {token}"}
    try:
        resp = requests.get(
            url, headers=headers, params={"instrument_key": instrument_key}, timeout=15
        )
        if resp.status_code == 200:
            data = resp.json().get("data", [])
            if data:
                data.sort(reverse=True)
            return data, None
        try:
            msg = resp.json().get("errors", [{}])[0].get("message", "Unknown Error")
        except Exception:
            msg = f"API Error: {resp.status_code}"
        return [], msg
    except Exception as e:  # noqa: BLE001
        return [], f"Connection Error: {e}"


def get_expired_contracts(instrument_key, expiry_date, token):
    """Return (contracts_list, error_message_or_None)."""
    url = "https://api.upstox.com/v2/expired-instruments/option/contract"
    headers = {"Accept": "application/json", "Authorization": f"Bearer {token}"}
    try:
        resp = requests.get(
            url, headers=headers,
            params={"instrument_key": instrument_key, "expiry_date": expiry_date},
            timeout=15,
        )
        if resp.status_code == 200:
            return resp.json().get("data", []), None
        try:
            msg = resp.json().get("errors", [{}])[0].get("message", "Unknown API Error")
        except Exception:
            msg = f"API Error: {resp.status_code}"
        return [], msg
    except Exception as e:  # noqa: BLE001
        return [], f"Connection Error: {e}"


# --- historical options candle download (used by the Options Chain page) -----
def _option_error_message(status: int | None, body: str = "", exc: Exception | None = None) -> str:
    if status in (401, 403):
        return f"Upstox authentication failed (HTTP {status}). Refresh the access token and retry."
    if status:
        detail = (body or "").strip()
        if detail:
            return f"Upstox API error HTTP {status}: {detail[:240]}"
        return f"Upstox API error HTTP {status}."
    if exc is not None:
        return f"Upstox network error: {exc}"
    return "Upstox options history request failed."


async def _fetch_opt_history(session, c, auth_token, from_d, to_d):
    url = (
        f"https://api.upstox.com/v2/expired-instruments/historical-candle/"
        f"{c['instrument_key']}/1minute/{to_d}/{from_d}"
    )
    headers = {"Accept": "application/json", "Authorization": f"Bearer {auth_token}"}
    last_err: str | Exception | None = None
    last_status: int | None = None
    last_body = ""
    for attempt in range(3):
        try:
            async with session.get(url, headers=headers) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    return c, data.get("data", {}).get("candles", []), None
                last_status = int(resp.status)
                try:
                    payload = await resp.json()
                    last_body = str(
                        (payload.get("errors") or [{}])[0].get("message")
                        or payload.get("message")
                        or ""
                    )
                except Exception:  # noqa: BLE001
                    last_body = ""
                last_err = f"HTTP {resp.status}"
                if resp.status in (401, 403):
                    log.warning(
                        "Options history auth error (%s) for %s; stopping retries.",
                        last_err, c.get("instrument_key", "?"),
                    )
                    break
        except Exception as exc:  # noqa: BLE001
            last_err = exc
        if attempt < 2:
            await asyncio.sleep(0.5)
    else:
        log.warning(
            "Options history fetch failed for %s after 3 attempts: %r",
            c.get("instrument_key", "?"), last_err,
        )
    message = _option_error_message(
        last_status, last_body, last_err if isinstance(last_err, Exception) else None
    )
    return c, [], message


def run_options_download(items, auth_token, from_d, to_d, progress_cb=None):
    """Download 1-minute candles for many option contracts concurrently.

    Returns a list of ``(contract_dict, candles_list, error_or_None)``. Callers
    that still unpack two values will fail loudly rather than treating API
    errors as empty candle lists.
    """
    total = len(items)

    async def _download_all():
        results = []
        sem = asyncio.Semaphore(10)

        async with aiohttp.ClientSession() as session:
            async def bound_fetch(c):
                async with sem:
                    return await _fetch_opt_history(session, c, auth_token, from_d, to_d)

            tasks = [bound_fetch(c) for c in items]
            for i, coro in enumerate(asyncio.as_completed(tasks)):
                res = await coro
                results.append(res)
                if progress_cb and total:
                    pct = (i + 1) / total
                    progress_cb(pct, f"Fetching Options: {int(pct * 100)}% ({i+1}/{total})")
        return results

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(_download_all())
    finally:
        loop.close()
