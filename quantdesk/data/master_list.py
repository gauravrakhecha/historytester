"""
quantdesk.data.master_list — unified instrument master list + asset classifiers.

Port of upstox_app.py:286-393. The original used ``@st.cache_data`` and ``st.error``; here we
use the Streamlit-or-not cache shim and the logger so the module is importable outside the app.
The Upstox master files are PUBLIC gzipped JSON (no auth) — so this is testable without login.
"""
from __future__ import annotations

import io
import time as _time

import numpy as np
import pandas as pd
import requests

from quantdesk.brokers.openalgo import _EXCHANGE_MAP as _OPENALGO_EXCHANGE_MAP
from quantdesk.config import BANK_NIFTY_LIST, NIFTY_50_LIST, ROOT_DIR
from quantdesk.core.cache import cache_resource
from quantdesk.core.logging import get_logger

log = get_logger("data.master_list")

_HEADERS = {"User-Agent": "Mozilla/5.0"}

# On-disk master-list cache (PERF): survives app restarts so startup doesn't re-download ~10s of
# instrument files every time. Refreshed when older than 24h.
_CACHE_DIR = ROOT_DIR / ".master_cache"
_DISK_TTL = 24 * 3600
try:
    _CACHE_DIR.mkdir(exist_ok=True)
except Exception:  # noqa: BLE001
    pass


_CACHE_SCHEMA = 2  # v2 = OpenAlgo-style complete.json.gz master with [segment] labels
_UPSTOX_COMPLETE_URL = "https://assets.upstox.com/market-quote/instruments/exchange/complete.json.gz"
# Fallback only if complete.json.gz is unavailable (NSE_COM deliberately excluded, as OpenAlgo does).
_UPSTOX_FALLBACK_URLS = [
    "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz",
    "https://assets.upstox.com/market-quote/instruments/exchange/NSE_FO.json.gz",
    "https://assets.upstox.com/market-quote/instruments/exchange/BSE.json.gz",
    "https://assets.upstox.com/market-quote/instruments/exchange/MCX.json.gz",
    "https://assets.upstox.com/market-quote/instruments/exchange/NCD_FO.json.gz",
]
_UPSTOX_SOURCE_BROKERS = ("Upstox", "OpenAlgo")


def _cache_path(broker: str):
    return _CACHE_DIR / f"master_{broker}.parquet"


def _meta_path(broker: str):
    return _CACHE_DIR / f"master_{broker}.meta.json"


def _read_meta(broker: str) -> dict:
    import json
    try:
        data = json.loads(_meta_path(broker).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _write_meta(broker: str, df: pd.DataFrame, source: str) -> None:
    import datetime as _dt
    import json
    try:
        meta = {
            "schema": _CACHE_SCHEMA,
            "source": source,
            "count": int(len(df)),
            "updated_at": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            "segments": {str(k): int(v) for k, v in df["segment"].value_counts().items()}
            if "segment" in df.columns else {},
            "duplicates_removed": int(df.attrs.get("duplicates_removed", 0) or 0),
            "raw_rows": int(df.attrs.get("raw_rows", len(df)) or len(df)),
        }
        _meta_path(broker).write_text(json.dumps(meta, indent=2), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def _disk_load(broker: str):
    p = _cache_path(broker)
    try:
        if p.exists() and (_time.time() - p.stat().st_mtime) < _DISK_TTL:
            # Upstox-derived caches written by older versions (6 files, NSE_COM, no segment
            # badge) are stale for the new schema — refetch once so labels are consistent.
            if broker in _UPSTOX_SOURCE_BROKERS and _read_meta(broker).get("schema") != _CACHE_SCHEMA:
                return None
            return pd.read_parquet(p)
    except Exception:  # noqa: BLE001
        return None
    return None


def _disk_save(broker: str, df: pd.DataFrame, source: str | None = None) -> None:
    try:
        df.to_parquet(_cache_path(broker))
        if source is None:
            source = _UPSTOX_COMPLETE_URL if broker in _UPSTOX_SOURCE_BROKERS else "broker instruments"
        _write_meta(broker, df, source)
    except Exception:  # noqa: BLE001
        pass


def _upstox_classes_vec(df: pd.DataFrame) -> np.ndarray:
    """Vectorised equivalent of ``get_upstox_class`` applied row-wise (≈30× faster on 141k rows).

    Uses ``np.select`` with the SAME precedence as the row function (equity→index→fut→opt→com→cur),
    so the output is identical (verified in tests). Avoids a 3s per-build ``apply(axis=1)``.
    """
    seg = df.get("segment", pd.Series("", index=df.index)).fillna("").astype(str).str.upper()
    inst = df.get("instrument_type", pd.Series("", index=df.index)).fillna("").astype(str).str.upper()
    sym = df.get("tradingsymbol", pd.Series("", index=df.index)).fillna("").astype(str).str.upper()
    name = df.get("name", pd.Series("", index=df.index)).fillna("").astype(str).str.upper()

    is_etf = sym.str.contains("ETF") | sym.str.contains("BEES") | name.str.contains("ETF")
    equity = (inst == "EQUITY") | seg.str.contains("EQ")
    conditions = [
        equity & is_etf,
        equity & ~is_etf,
        seg.str.contains("INDEX"),
        inst == "FUT",
        inst.isin(["CE", "PE"]) | inst.str.contains("OPT"),
        seg.str.contains("COM") | seg.str.contains("MCX"),
        seg.str.contains("CUR") | seg.str.contains("NCD"),
    ]
    choices = ["ETF", "Stock", "Index", "Futures", "Options", "Commodity", "Currency"]
    return np.select(conditions, choices, default="Other")


# --- asset classifiers (verbatim) ------------------------------------------
def get_upstox_class(row) -> str:
    seg = str(row.get("segment", "")).upper()
    inst = str(row.get("instrument_type", "")).upper()
    sym = str(row.get("tradingsymbol", "")).upper()
    name = str(row.get("name", "")).upper()
    if inst == "EQUITY" or "EQ" in seg:
        if "ETF" in sym or "BEES" in sym or "ETF" in name:
            return "ETF"
        return "Stock"
    if "INDEX" in seg:
        return "Index"
    if inst == "FUT":
        return "Futures"
    if inst in ["CE", "PE"] or "OPT" in inst:
        return "Options"
    if "COM" in seg or "MCX" in seg:
        return "Commodity"
    if "CUR" in seg or "NCD" in seg:
        return "Currency"
    return "Other"


def get_zerodha_class(row) -> str:
    inst = str(row.get("instrument_type", "")).upper()
    seg = str(row.get("segment", "")).upper()
    sym = str(row.get("tradingsymbol", "")).upper()
    name = str(row.get("name", "")).upper()
    if inst == "EQ" or "EQ" in seg:
        if "ETF" in sym or "BEES" in sym or "ETF" in name:
            return "ETF"
        return "Stock"
    if seg == "INDICES":
        return "Index"
    if inst == "FUT":
        return "Futures"
    if inst in ["CE", "PE"] or "OPT" in inst:
        return "Options"
    if "MCX" in seg:
        return "Commodity"
    if "CDS" in seg:
        return "Currency"
    return "Other"


def get_dhan_class(row) -> str:
    inst = str(row.get("instrument_type", "")).upper()
    sym = str(row.get("tradingsymbol", "")).upper()
    name = str(row.get("name", "")).upper()
    exch = str(row.get("exchange", "")).upper()
    if inst in ["EQUITY"] or "EQ" in exch:
        if "ETF" in sym or "BEES" in sym or "ETF" in name:
            return "ETF"
        return "Stock"
    if inst in ["INDEX"]:
        return "Index"
    if inst in ["FUTIDX", "FUTSTK", "FUTCOM", "FUTCUR"]:
        return "Futures"
    if inst in ["OPTIDX", "OPTSTK", "OPTCOM", "OPTCUR"]:
        return "Options"
    return "Other"


def get_dhan_exchange_segment(exch, inst) -> str:
    exch, inst = str(exch).upper(), str(inst).upper()
    if exch == "NSE":
        if inst in ["EQUITY", "INDEX"]:
            return "NSE_EQ"
        elif inst in ["FUTIDX", "OPTIDX", "FUTSTK", "OPTSTK"]:
            return "NSE_FNO"
        elif inst in ["FUTCUR", "OPTCUR"]:
            return "NSE_CURRENCY"
    elif exch == "BSE":
        if inst in ["EQUITY", "INDEX"]:
            return "BSE_EQ"
    elif exch == "MCX":
        return "MCX_COMM"
    return "NSE_EQ"


def _clean_upstox_master(df: pd.DataFrame) -> pd.DataFrame:
    """OpenAlgo-style clean-up of the raw Upstox instrument dump.

    * drop ``NSE_COM`` (OpenAlgo filters it out too) and rows without an instrument key/symbol,
    * deduplicate on ``instrument_key`` (keep first),
    * normalise ``trading_symbol`` -> ``tradingsymbol`` (stripped),
    * keep lot_size / tick_size / expiry / strike_price / segment / exchange / instrument_type /
      underlying_symbol untouched,
    * add ``openalgo_exchange`` via the same segment map OpenAlgo uses,
    * build a ``label`` carrying the segment badge so NSE/BSE listings are never ambiguous.
    """
    raw_rows = int(len(df))
    if df.empty:
        return df
    if "trading_symbol" in df.columns and "tradingsymbol" not in df.columns:
        df = df.rename(columns={"trading_symbol": "tradingsymbol"})
    elif "trading_symbol" in df.columns:
        df = df.drop(columns={"trading_symbol"})
    for col in ("instrument_key", "tradingsymbol"):
        if col not in df.columns:
            return pd.DataFrame()
    if "segment" not in df.columns:
        df["segment"] = ""
    df["instrument_key"] = df["instrument_key"].fillna("").astype(str).str.strip()
    df["tradingsymbol"] = df["tradingsymbol"].fillna("").astype(str).str.strip()
    seg = df["segment"].fillna("").astype(str).str.strip()
    df["segment"] = seg
    keep = (seg.str.upper() != "NSE_COM") & (df["instrument_key"] != "") & (df["tradingsymbol"] != "")
    keep &= ~df["instrument_key"].str.lower().isin(["nan", "none"])
    keep &= ~df["tradingsymbol"].str.lower().isin(["nan", "none"])
    df = df[keep]
    before = len(df)
    df = df.drop_duplicates(subset=["instrument_key"], keep="first").reset_index(drop=True)
    duplicates_removed = int(before - len(df))

    if "name" not in df.columns:
        df["name"] = df["tradingsymbol"]
    name = df["name"].fillna("").astype(str).str.strip()
    name = name.where(~name.str.lower().isin(["nan", "none"]), "")
    badge = df["segment"].where(df["segment"] != "", df.get("exchange", pd.Series("", index=df.index)).fillna("").astype(str))
    label = df["tradingsymbol"] + " [" + badge + "]"
    df["label"] = label.where(name == "", label + " — " + name)
    df["asset_class"] = _upstox_classes_vec(df)
    df["openalgo_exchange"] = _assign_openalgo_exchange(df)
    df.attrs["raw_rows"] = raw_rows
    df.attrs["duplicates_removed"] = duplicates_removed
    return df


def _fetch_upstox_json(url: str) -> pd.DataFrame | None:
    try:
        resp = requests.get(url, headers=_HEADERS, timeout=60)
        if resp.status_code == 200 and resp.content:
            return pd.read_json(io.BytesIO(resp.content), compression="gzip")
        log.warning("Master contract fetch %s returned HTTP %s", url, resp.status_code)
    except Exception as e:  # noqa: BLE001
        log.warning("Master contract fetch failed for %s: %s", url, e)
    return None


def _download_upstox_master() -> tuple[pd.DataFrame, str]:
    """Download Upstox's single complete master contract (fallback: per-exchange files)."""
    raw = _fetch_upstox_json(_UPSTOX_COMPLETE_URL)
    source = _UPSTOX_COMPLETE_URL
    if raw is None or raw.empty:
        frames = [f for f in (_fetch_upstox_json(u) for u in _UPSTOX_FALLBACK_URLS) if f is not None]
        raw = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
        source = "per-exchange Upstox files (fallback)"
    if raw is None or raw.empty:
        return pd.DataFrame(), source
    return _clean_upstox_master(raw), source


def _load_upstox_master() -> pd.DataFrame:
    """Load the public Upstox master contract (complete.json.gz), disk-cached for 24h."""
    cached = _disk_load("Upstox")
    if cached is not None and not cached.empty:
        return cached
    df, source = _download_upstox_master()
    if not df.empty:
        _disk_save("Upstox", df)
        _write_meta("Upstox", df, source)
    return df


def _openalgo_fallback_master() -> pd.DataFrame:
    """Offline fallback master list built from NIFTY 50 & NIFTY BANK symbols."""
    symbols = list(dict.fromkeys([*NIFTY_50_LIST, *BANK_NIFTY_LIST]))
    return pd.DataFrame(
        {
            "tradingsymbol": symbols,
            "name": symbols,
            "segment": "NSE_EQ",
            "exchange": "NSE",
            "openalgo_exchange": "NSE",
            "instrument_type": "EQUITY",
            "instrument_key": [f"NSE_EQ|{s}" for s in symbols],
            "label": [f"{s} ({s})" for s in symbols],
            "asset_class": "Stock",
        }
    )


def _assign_openalgo_exchange(df: pd.DataFrame) -> pd.Series:
    """Vectorised mapping from ``segment``/``exchange`` columns to OpenAlgo exchange codes."""
    seg_s = (
        df.get("segment", pd.Series("", index=df.index))
        .fillna("")
        .astype(str)
        .str.strip()
        .str.upper()
    )
    exch_s = (
        df.get("exchange", pd.Series("", index=df.index))
        .fillna("")
        .astype(str)
        .str.strip()
        .str.upper()
    )
    seg_mapped = seg_s.map(_OPENALGO_EXCHANGE_MAP)
    exch_mapped = exch_s.map(_OPENALGO_EXCHANGE_MAP)
    return seg_mapped.fillna(exch_mapped).fillna("NSE")


@cache_resource
def get_unified_master_list(broker: str) -> pd.DataFrame:
    """Fetch & normalise the instrument master for a broker.

    Cached with ``cache_resource`` (PERF): the master list is a ~53MB read-only reference table,
    so we share ONE object across reruns/sessions instead of ``cache_data`` deep-copying it on
    every rerun (~176ms each). Callers only ever filter it (never mutate), so sharing is safe.
    A 24h on-disk parquet cache also makes app startup near-instant after the first fetch.
    """
    cached = _disk_load(broker)
    if cached is not None and not cached.empty:
        return cached

    if broker == "Upstox":
        return _load_upstox_master()

    elif broker == "OpenAlgo":
        base_df = _load_upstox_master()
        if not base_df.empty:
            df = base_df.copy()
            df["openalgo_exchange"] = _assign_openalgo_exchange(df)
            _disk_save(broker, df)
            _write_meta(broker, df, _read_meta("Upstox").get("source") or _UPSTOX_COMPLETE_URL)
            return df
        return _openalgo_fallback_master()

    elif broker == "Zerodha":
        try:
            resp = requests.get(
                "https://api.kite.trade/instruments", headers=_HEADERS, timeout=5
            )
            df = pd.read_csv(io.BytesIO(resp.content))
            df = df.rename(columns={"instrument_token": "instrument_key"})
            df["label"] = df["tradingsymbol"] + " (" + df["name"].fillna(df["tradingsymbol"]) + ")"
            df["asset_class"] = df.apply(get_zerodha_class, axis=1)
            _disk_save(broker, df)
            return df
        except Exception as e:  # noqa: BLE001
            log.error("Zerodha Master Error: %s", e)

    elif broker == "Dhan":
        try:
            resp = requests.get(
                "https://images.dhan.co/api-data/api-scrip-master.csv",
                headers=_HEADERS,
                timeout=5,
            )
            df = pd.read_csv(io.BytesIO(resp.content), low_memory=False)
            df = df.rename(
                columns={
                    "SEM_SMST_SECURITY_ID": "instrument_key",
                    "SEM_CUSTOM_SYMBOL": "tradingsymbol",
                    "SEM_EXM_EXCH_ID": "exchange",
                    "SEM_INSTRUMENT_NAME": "instrument_type",
                    "SEM_ENGLISH_NAME": "name",
                },
            )
            df["dhan_exchange_segment"] = df.apply(
                lambda r: get_dhan_exchange_segment(r["exchange"], r["instrument_type"]), axis=1
            )
            df["label"] = df["tradingsymbol"] + " (" + df["name"].astype(str) + ")"
            df["asset_class"] = df.apply(get_dhan_class, axis=1)
            _disk_save(broker, df)
            return df
        except Exception as e:  # noqa: BLE001
            log.error("Dhan Master Error: %s", e)

    return pd.DataFrame()


def _clear_memory_cache() -> None:
    """Drop the in-process master cache (``cache_resource``/lru fallback both expose cache_clear)."""
    for attr in ("clear", "cache_clear"):
        fn = getattr(get_unified_master_list, attr, None)
        if callable(fn):
            try:
                fn()
            except Exception:  # noqa: BLE001
                pass


get_unified_master_list.clear = _clear_memory_cache  # type: ignore[attr-defined]


def _delete_disk_cache(broker: str) -> None:
    for p in (_cache_path(broker), _meta_path(broker)):
        try:
            if p.exists():
                p.unlink()
        except Exception:  # noqa: BLE001
            pass


def get_master_contract_info(broker: str) -> dict:
    """Return ``{"exists", "updated_at", "count", "source"}`` for a broker's cached master."""
    import datetime as _dt
    p = _cache_path(broker)
    if not p.exists():
        return {"exists": False, "updated_at": None, "count": 0, "source": ""}
    meta = _read_meta(broker)
    updated = meta.get("updated_at") or _dt.datetime.fromtimestamp(p.stat().st_mtime).astimezone().isoformat(timespec="seconds")
    count = meta.get("count")
    if count is None:
        try:
            count = int(len(pd.read_parquet(p, columns=["tradingsymbol"])))
        except Exception:  # noqa: BLE001
            count = 0
    source = meta.get("source") or ("legacy Upstox master (6 files)" if broker in _UPSTOX_SOURCE_BROKERS else "broker instruments")
    info = {"exists": True, "updated_at": updated, "count": int(count), "source": source}
    if meta.get("segments"):
        info["segments"] = meta["segments"]
    if "duplicates_removed" in meta:
        info["duplicates_removed"] = meta["duplicates_removed"]
    return info


def refresh_master_contract(broker: str) -> pd.DataFrame:
    """Force a fresh master-contract download for ``broker`` and replace the caches.

    The previous cache is only replaced when the fresh download succeeds, so a network
    failure never leaves the app without an instrument list.
    """
    _clear_memory_cache()
    if broker in _UPSTOX_SOURCE_BROKERS:
        df, source = _download_upstox_master()
        if df.empty:
            log.warning("Master contract refresh failed for %s; keeping previous cache.", broker)
            return _disk_load_any(broker)
        _delete_disk_cache("Upstox")
        _delete_disk_cache("OpenAlgo")
        _disk_save("Upstox", df)
        _write_meta("Upstox", df, source)
        if broker == "OpenAlgo":
            df = df.copy()
            df["openalgo_exchange"] = _assign_openalgo_exchange(df)
            _disk_save("OpenAlgo", df)
            _write_meta("OpenAlgo", df, source)
        _clear_memory_cache()
        return df
    _delete_disk_cache(broker)
    return get_unified_master_list(broker)


def _disk_load_any(broker: str) -> pd.DataFrame:
    """Read the on-disk cache ignoring TTL (used to keep the old list after a failed refresh)."""
    for b in (broker, "Upstox"):
        p = _cache_path(b)
        try:
            if p.exists():
                return pd.read_parquet(p)
        except Exception:  # noqa: BLE001
            continue
    return pd.DataFrame()
