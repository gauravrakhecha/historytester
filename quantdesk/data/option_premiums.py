"""Parquet store for expired index-option premiums.

Layout under ``root``::

    {SYMBOL}/expiries.json
    {SYMBOL}/{YYYY-MM-DD}/{strike}CE.parquet
    {SYMBOL}/{YYYY-MM-DD}/{strike}PE.parquet

Each parquet file has columns ``time, open, high, low, close, volume``. Times are
tz-naive IST wall-clock, the same convention as :mod:`quantdesk.data.loader`.

``UpstoxExpiredSource`` is the only network adapter. It calls the existing
expired-instruments helpers in :mod:`quantdesk.brokers.upstox` (expiries, option
contract, historical candles). Tests pass a fake source. This module does not
read tokens from the environment and does not log them.
"""
from __future__ import annotations

import json
import os
import tempfile
from datetime import date, datetime
from pathlib import Path
from typing import Optional, Protocol

import pandas as pd

from quantdesk.costs.reference import normalize_symbol
from quantdesk.data.loader import normalize_timestamps

__all__ = [
    "PremiumStore",
    "ExpiredOptionsSource",
    "UpstoxExpiredSource",
    "candles_frame",
    "sync_premiums",
]

_COLUMNS = ("time", "open", "high", "low", "close", "volume")


def _as_date(value) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    return date.fromisoformat(text[:10])


def _iso(value) -> str:
    return _as_date(value).isoformat()


def _right_of(contract: dict) -> Optional[str]:
    for key in ("instrument_type", "option_type", "right"):
        raw = str(contract.get(key) or "").strip().upper()
        if raw in {"CE", "CALL"}:
            return "CE"
        if raw in {"PE", "PUT"}:
            return "PE"
    symbol = str(contract.get("trading_symbol") or contract.get("tradingsymbol") or "").upper()
    if symbol.endswith("CE"):
        return "CE"
    if symbol.endswith("PE"):
        return "PE"
    return None


def _strike_of(contract: dict) -> Optional[int]:
    for key in ("strike_price", "strike"):
        raw = contract.get(key)
        if raw is None or str(raw).strip() == "":
            continue
        try:
            return int(round(float(raw)))
        except (TypeError, ValueError):
            return None
    return None


def candles_frame(candles) -> pd.DataFrame:
    """Upstox candle rows to a ``time, open, high, low, close, volume`` frame.

    Accepts lists ``[time, open, high, low, close, volume, ...]`` or dicts with
    those keys. Empty input returns an empty frame with the columns.
    """
    empty = pd.DataFrame(columns=list(_COLUMNS))
    if not candles:
        return empty
    rows = []
    for candle in candles:
        if isinstance(candle, dict):
            rows.append({
                "time": candle.get("time") or candle.get("timestamp") or candle.get("Timestamp"),
                "open": candle.get("open", candle.get("Open")),
                "high": candle.get("high", candle.get("High")),
                "low": candle.get("low", candle.get("Low")),
                "close": candle.get("close", candle.get("Close")),
                "volume": candle.get("volume", candle.get("Volume", 0)),
            })
        else:
            padded = list(candle) + [None] * 6
            rows.append({
                "time": padded[0],
                "open": padded[1],
                "high": padded[2],
                "low": padded[3],
                "close": padded[4],
                "volume": padded[5] if padded[5] is not None else 0,
            })
    frame = pd.DataFrame(rows)
    frame["time"] = normalize_timestamps(frame["time"])
    for col in ("open", "high", "low", "close", "volume"):
        frame[col] = pd.to_numeric(frame[col], errors="coerce")
    frame = frame.dropna(subset=["time", "open", "high", "low", "close"])
    frame = frame.sort_values("time").drop_duplicates("time", keep="last")
    return frame.loc[:, list(_COLUMNS)].reset_index(drop=True)


class PremiumStore:
    """Read and write one parquet file per expired option contract."""

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self._cache: dict[tuple, pd.DataFrame] = {}

    def clear_cache(self) -> None:
        self._cache.clear()

    def _symbol_dir(self, symbol: str) -> Path:
        return self.root / normalize_symbol(symbol)

    def _contract_path(self, symbol: str, expiry, strike: int, right: str) -> Path:
        side = str(right).strip().upper()
        if side not in {"CE", "PE"}:
            raise ValueError('right must be "CE" or "PE".')
        return self._symbol_dir(symbol) / _iso(expiry) / f"{int(strike)}{side}.parquet"

    def write_expiries(self, symbol: str, expiries) -> None:
        name = normalize_symbol(symbol)
        folder = self._symbol_dir(name)
        folder.mkdir(parents=True, exist_ok=True)
        payload = sorted({_iso(item) for item in expiries})
        target = folder / "expiries.json"
        _atomic_text(target, json.dumps(payload))

    def expiries(self, symbol: str) -> list[date]:
        """Expiry dates recorded for ``symbol``, or the dates that have contract folders."""
        name = normalize_symbol(symbol)
        folder = self._symbol_dir(name)
        listed: set[date] = set()
        path = folder / "expiries.json"
        if path.exists():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                raw = []
            for item in raw or []:
                try:
                    listed.add(_as_date(item))
                except ValueError:
                    continue
        if folder.exists():
            for child in folder.iterdir():
                if child.is_dir():
                    try:
                        listed.add(date.fromisoformat(child.name))
                    except ValueError:
                        continue
        return sorted(listed)

    def write_contract(self, symbol: str, expiry, strike: int, right: str, frame: pd.DataFrame) -> Path:
        """Write one contract. ``frame`` may use ``time`` or ``Timestamp`` plus OHLC."""
        path = self._contract_path(symbol, expiry, strike, right)
        candles = frame
        if "time" not in candles.columns:
            renamed = candles.reset_index()
            first = renamed.columns[0]
            renamed = renamed.rename(columns={first: "time"})
            candles = renamed
        rename = {col: col.lower() for col in candles.columns}
        candles = candles.rename(columns=rename)
        if "timestamp" in candles.columns and "time" not in candles.columns:
            candles = candles.rename(columns={"timestamp": "time"})
        out = candles_frame(candles.to_dict("records"))
        path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_parquet(path, out)
        self._cache.pop((normalize_symbol(symbol), _iso(expiry), int(strike), str(right).upper()), None)
        known = set(self.expiries(symbol))
        known.add(_as_date(expiry))
        self.write_expiries(symbol, known)
        return path

    def read_contract(self, symbol: str, expiry, strike: int, right: str) -> Optional[pd.DataFrame]:
        """Contract bars indexed by time, or ``None`` when the file is missing or empty."""
        name = normalize_symbol(symbol)
        side = str(right).strip().upper()
        key = (name, _iso(expiry), int(strike), side)
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        path = self._contract_path(name, expiry, strike, side)
        if not path.exists():
            return None
        frame = pd.read_parquet(path, engine="pyarrow")
        frame = candles_frame(frame.to_dict("records"))
        if frame.empty:
            return None
        indexed = frame.set_index("time").sort_index()
        indexed = indexed[~indexed.index.duplicated(keep="last")]
        if len(self._cache) > 4000:
            self._cache.clear()
        self._cache[key] = indexed
        return indexed


class ExpiredOptionsSource(Protocol):
    """Expired-contract reader. Implementations may call the network; fakes must not."""

    def expiries(self, instrument_key: str) -> list[str]:
        ...

    def option_contracts(self, instrument_key: str, expiry: str) -> list[dict]:
        ...

    def historical_candles(self, instrument_key: str, start: str, end: str) -> list:
        ...


class UpstoxExpiredSource:
    """Upstox expired-instruments adapter. The token stays on the instance and out of errors."""

    def __init__(self, token: str):
        text = str(token or "").strip()
        if not text:
            raise ValueError("An Upstox access token is required to download expired premiums.")
        self._token = text

    def __repr__(self) -> str:
        return "UpstoxExpiredSource(token=***)"

    def _scrub(self, message) -> str:
        return str(message).replace(self._token, "***")

    def expiries(self, instrument_key: str) -> list[str]:
        from quantdesk.brokers.upstox import get_available_expiries

        data, err = get_available_expiries(instrument_key, self._token)
        if err:
            raise RuntimeError(self._scrub(err))
        return [str(item)[:10] for item in (data or [])]

    def option_contracts(self, instrument_key: str, expiry: str) -> list[dict]:
        from quantdesk.brokers.upstox import get_expired_contracts

        data, err = get_expired_contracts(instrument_key, str(expiry)[:10], self._token)
        if err:
            raise RuntimeError(self._scrub(err))
        return list(data or [])

    def historical_candles(self, instrument_key: str, start: str, end: str) -> list:
        from quantdesk.brokers.upstox import run_options_download

        try:
            rows = run_options_download(
                [{"instrument_key": instrument_key}], self._token, str(start)[:10], str(end)[:10],
            )
        except Exception as exc:  # noqa: BLE001 — surface a scrubbed message, never the header
            raise RuntimeError(self._scrub(exc)) from None
        if not rows:
            return []
        return list(rows[0][1] or [])


def sync_premiums(
    store: PremiumStore,
    *,
    symbol: str,
    instrument_key: str,
    source: ExpiredOptionsSource,
    expiries=None,
    expiry_from=None,
    expiry_to=None,
    lookback_days: int = 8,
    max_contracts: Optional[int] = None,
) -> dict:
    """Download expired option candles into ``store``.

    ``source`` supplies expiries, contracts and candles. Pass a fake in tests.
    ``max_contracts`` stops after that many candle files (including empty responses
    in the count of attempts). Returns counts only — no instrument payloads.
    """
    name = normalize_symbol(symbol)
    if expiries is None:
        chosen = list(source.expiries(instrument_key))
    else:
        chosen = [_iso(item) for item in expiries]
    start_bound = _as_date(expiry_from) if expiry_from is not None else None
    end_bound = _as_date(expiry_to) if expiry_to is not None else None
    kept: list[date] = []
    for item in chosen:
        try:
            day = _as_date(item)
        except ValueError:
            continue
        if start_bound is not None and day < start_bound:
            continue
        if end_bound is not None and day > end_bound:
            continue
        kept.append(day)
    kept = sorted(set(kept))

    written = 0
    empty = 0
    attempted = 0
    for expiry in kept:
        if max_contracts is not None and attempted >= max_contracts:
            break
        contracts = source.option_contracts(instrument_key, expiry.isoformat())
        window_start = expiry.fromordinal(expiry.toordinal() - int(lookback_days))
        for contract in contracts:
            if max_contracts is not None and attempted >= max_contracts:
                break
            right = _right_of(contract)
            strike = _strike_of(contract)
            key = str(contract.get("instrument_key") or "").strip()
            if right is None or strike is None or not key:
                continue
            attempted += 1
            candles = source.historical_candles(key, window_start.isoformat(), expiry.isoformat())
            frame = candles_frame(candles)
            if frame.empty:
                empty += 1
                continue
            store.write_contract(name, expiry, strike, right, frame)
            written += 1
    if kept:
        store.write_expiries(name, list(store.expiries(name)) + kept)
    return {
        "symbol": name,
        "expiries": len(kept),
        "attempted": attempted,
        "written": written,
        "empty": empty,
        "root": str(store.root),
    }


def _atomic_text(target: Path, text: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(target.parent), prefix=f".{target.stem}.", suffix=".tmp")
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _atomic_parquet(target: Path, frame: pd.DataFrame) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(target.parent), prefix=f".{target.stem}.", suffix=".parquet.tmp")
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        frame.to_parquet(tmp, engine="pyarrow", index=False)
        os.replace(tmp, target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
