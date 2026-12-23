"""Idempotent incremental ingestion into the ISIN-keyed data lake.

Sources:
* QuantDesk Parquet/CSV OHLCV files already on disk
* NSE/BSE Bhavcopy-style EOD CSVs
* a downloads_log folder produced by the Upstox / OpenAlgo adapters
"""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Iterable, Optional

import pandas as pd

from quantdesk.core.logging import get_logger
from quantdesk.data.lake.isin import canonical_isin, is_valid_isin, normalize_isin
from quantdesk.data.lake.store import BAR_COLUMNS, LakeStore, _coerce_bars
from quantdesk.data.loader import normalize_timestamps

log = get_logger("data.lake.ingest")

_OHLCV_ALIASES = {
    "timestamp": ("timestamp", "datetime", "date", "time", "dt"),
    "open": ("open", "open_price", "o"),
    "high": ("high", "high_price", "h"),
    "low": ("low", "low_price", "l"),
    "close": ("close", "close_price", "c", "ltp", "last"),
    "volume": ("volume", "vol", "tottrdqty", "ttl_trd_qnty", "no_of_shrs", "qty"),
    "turnover": ("turnover", "tottrdval", "ttl_trd_val", "net_turnov", "value"),
    "symbol": ("symbol", "tradingsymbol", "ticker", "sc_name", "sc_code"),
    "isin": ("isin", "isin_code", "isin_number"),
    "exchange": ("exchange", "exch"),
    "series": ("series", "sc_group", "sc_type"),
}

_NSE_BHAV_HINTS = {"tottrdqty", "tottrdval", "isin"}
_BSE_BHAV_HINTS = {"sc_code", "sc_name", "isin_code"}


def _lower_map(columns) -> dict[str, str]:
    return {str(c).strip().lower(): c for c in columns}


def _pick(frame: pd.DataFrame, names: tuple[str, ...]) -> Optional[str]:
    lookup = _lower_map(frame.columns)
    for name in names:
        if name in lookup:
            return lookup[name]
    return None


def infer_symbol_from_path(path: str | Path) -> str:
    """Guess a ticker from a QuantDesk filename such as ``RELIANCE_Day_....parquet``."""
    stem = Path(path).stem
    parent = Path(path).parent.name
    token = stem.split("_")[0] if stem else parent
    if token.upper() in {"BARS", "DATA"} and parent:
        token = parent
    return str(token).replace(" ", "_").upper()


def infer_timeframe_from_path(path: str | Path, default: str = "1d") -> str:
    text = str(path).lower()
    if re.search(r"(^|[_/\\-])(day|1d|daily|eod)([_/\\.-]|$)", text):
        return "1d"
    m = re.search(r"(\d+)\s*(minute|min|m)\b", text)
    if m:
        return f"{int(m.group(1))}m"
    if "1hour" in text or "60minute" in text:
        return "1h"
    return default


def normalize_ohlcv_frame(
    df: pd.DataFrame,
    *,
    symbol: Optional[str] = None,
    isin: Optional[str] = None,
    exchange: str = "NSE",
    timeframe: str = "1d",
) -> pd.DataFrame:
    """Map a heterogeneous OHLCV frame onto the lake bar schema."""
    if df is None or df.empty:
        return pd.DataFrame(columns=BAR_COLUMNS)
    src = df.copy()
    if isinstance(src.index, pd.DatetimeIndex) and "Timestamp" not in src.columns and "timestamp" not in {c.lower() for c in src.columns}:
        src = src.reset_index().rename(columns={src.index.name or "index": "Timestamp"})

    ts_col = _pick(src, _OHLCV_ALIASES["timestamp"])
    if ts_col is None:
        raise ValueError("OHLCV frame is missing a timestamp/date column.")
    out = pd.DataFrame()
    out["timestamp"] = normalize_timestamps(src[ts_col])
    for dest in ("open", "high", "low", "close", "volume"):
        col = _pick(src, _OHLCV_ALIASES[dest])
        if col is None and dest != "volume":
            raise ValueError(f"OHLCV frame is missing {dest}.")
        out[dest] = pd.to_numeric(src[col], errors="coerce") if col else 0.0
    tcol = _pick(src, _OHLCV_ALIASES["turnover"])
    if tcol:
        out["turnover"] = pd.to_numeric(src[tcol], errors="coerce")
    else:
        out["turnover"] = out["close"] * out["volume"]

    scol = _pick(src, _OHLCV_ALIASES["symbol"])
    icol = _pick(src, _OHLCV_ALIASES["isin"])
    ecol = _pick(src, _OHLCV_ALIASES["exchange"])
    out["symbol"] = (
        src[scol].astype(str).str.strip() if scol else (symbol or "")
    )
    if symbol:
        out.loc[out["symbol"].isin(["", "nan", "None"]), "symbol"] = symbol
    out["exchange"] = (
        src[ecol].astype(str).str.upper() if ecol else str(exchange or "NSE").upper()
    )
    raw_isin = src[icol] if icol else isin
    keys = []
    for i, row_symbol in enumerate(out["symbol"].tolist()):
        candidate = None
        if icol:
            candidate = raw_isin.iloc[i] if hasattr(raw_isin, "iloc") else raw_isin
        elif isin:
            candidate = isin
        keys.append(
            canonical_isin(
                candidate,
                symbol=str(row_symbol or symbol or ""),
                exchange=str(out["exchange"].iloc[i] or exchange),
                allow_placeholder=True,
            )
        )
    out["isin"] = keys
    out["timeframe"] = str(timeframe or "1d").lower()
    out["symbol"] = out["symbol"].astype(str).str.strip()
    return _coerce_bars(out)


def parse_bhavcopy(df: pd.DataFrame, *, exchange: Optional[str] = None, trade_date=None) -> pd.DataFrame:
    """Parse an NSE or BSE Bhavcopy-style EOD CSV into lake bars."""
    if df is None or df.empty:
        return pd.DataFrame(columns=BAR_COLUMNS)
    cols = {str(c).strip().lower() for c in df.columns}
    exch = (exchange or "").strip().upper()
    if not exch:
        if cols & _BSE_BHAV_HINTS and "sc_code" in cols:
            exch = "BSE"
        else:
            exch = "NSE"
    frame = df.copy()
    frame.columns = [str(c).strip() for c in frame.columns]
    lookup = _lower_map(frame.columns)

    if exch == "NSE" and "series" in lookup:
        series = frame[lookup["series"]].astype(str).str.upper()
        frame = frame[series.isin(["EQ", "BE", "BZ", "SM", "ST", ""])]

    ts_col = lookup.get("timestamp") or lookup.get("trad_dt") or lookup.get("date1") or lookup.get("date")
    if ts_col is None:
        if trade_date is None:
            raise ValueError("Bhavcopy is missing a TIMESTAMP/date column.")
        frame = frame.copy()
        frame["_trade_date"] = pd.to_datetime(trade_date)
        ts_col = "_trade_date"

    rename = {}
    mapping = {
        "open": ("open", "open_price"),
        "high": ("high", "high_price"),
        "low": ("low", "low_price"),
        "close": ("close", "close_price"),
        "volume": ("tottrdqty", "ttl_trd_qnty", "no_of_shrs", "volume"),
        "turnover": ("tottrdval", "ttl_trd_val", "net_turnov", "turnover"),
        "symbol": ("symbol", "sc_name", "ticker"),
        "isin": ("isin", "isin_code"),
    }
    for dest, options in mapping.items():
        for opt in options:
            if opt in lookup:
                rename[lookup[opt]] = dest
                break
    parsed = frame.rename(columns=rename)
    raw_ts = parsed[ts_col] if ts_col in parsed.columns else parsed.get("timestamp")
    parsed["timestamp"] = pd.to_datetime(raw_ts, format="%d-%b-%Y", errors="coerce")
    if parsed["timestamp"].isna().all():
        parsed["timestamp"] = pd.to_datetime(raw_ts, errors="coerce", dayfirst=True)
    if parsed["timestamp"].isna().all():
        parsed["timestamp"] = pd.to_datetime(raw_ts, errors="coerce")
    parsed["exchange"] = exch
    return normalize_ohlcv_frame(parsed, exchange=exch, timeframe="1d")


def read_source_file(path: str | Path) -> pd.DataFrame:
    p = Path(path)
    if p.suffix.lower() == ".parquet":
        return pd.read_parquet(p)
    return pd.read_csv(p)


class LakeIngestor:
    """Write bars into partitioned Parquet with last-write-wins upsert."""

    def __init__(self, store: LakeStore):
        self.store = store

    def upsert_bars(self, bars: pd.DataFrame, *, source: str = "upsert", path: str = "") -> dict:
        frame = _coerce_bars(bars)
        started = datetime.now()
        if frame.empty:
            self._log(source, path, 0, 0, started, "empty", "no rows")
            return {"rows_in": 0, "rows_upserted": 0, "partitions": 0}

        frame["year"] = pd.to_datetime(frame["timestamp"]).dt.year
        upserted = 0
        partitions = 0
        for (exchange, timeframe, year), grp in frame.groupby(["exchange", "timeframe", "year"], sort=False):
            existing = self.store.read_partition(str(exchange), str(timeframe), int(year))
            incoming = grp.drop(columns=["year"])
            if existing.empty:
                merged = incoming
            else:
                merged = pd.concat([existing, incoming], ignore_index=True)
            before = 0 if existing.empty else len(existing)
            merged = merged.sort_values(["isin", "timestamp"]).drop_duplicates(
                subset=["isin", "exchange", "timeframe", "timestamp"], keep="last"
            )
            self.store.write_partition(str(exchange), str(timeframe), int(year), merged)
            upserted += int(len(incoming))
            partitions += 1
            log.debug("Upserted %s rows into %s/%s/%s (partition %s -> %s)",
                      len(incoming), exchange, timeframe, year, before, len(merged))
        self._log(source, path, int(len(frame)), upserted, started, "ok", f"{partitions} partitions")
        return {"rows_in": int(len(frame)), "rows_upserted": upserted, "partitions": partitions}

    def ingest_frame(self, df: pd.DataFrame, **kwargs) -> dict:
        bars = normalize_ohlcv_frame(df, **kwargs)
        return self.upsert_bars(bars, source="frame")

    def ingest_file(
        self,
        path: str | Path,
        *,
        symbol: Optional[str] = None,
        isin: Optional[str] = None,
        exchange: str = "NSE",
        timeframe: Optional[str] = None,
    ) -> dict:
        p = Path(path)
        raw = read_source_file(p)
        cols = {str(c).strip().lower() for c in raw.columns}
        is_bhav = (
            bool(cols & (_NSE_BHAV_HINTS | _BSE_BHAV_HINTS))
            and "open" in cols
            and ("tottrdqty" in cols or "no_of_shrs" in cols or "isin" in cols or "isin_code" in cols)
            and ("timestamp" in cols or "trad_dt" in cols or "date" in cols)
        )
        if is_bhav:
            bars = parse_bhavcopy(raw, exchange=exchange if exchange else None)
        else:
            bars = normalize_ohlcv_frame(
                raw,
                symbol=symbol or infer_symbol_from_path(p),
                isin=isin,
                exchange=exchange,
                timeframe=timeframe or infer_timeframe_from_path(p),
            )
        result = self.upsert_bars(bars, source="file", path=str(p))
        result["path"] = str(p)
        return result

    def ingest_bhavcopy(
        self,
        path: str | Path,
        *,
        exchange: Optional[str] = None,
        trade_date=None,
    ) -> dict:
        raw = read_source_file(path)
        bars = parse_bhavcopy(raw, exchange=exchange, trade_date=trade_date)
        result = self.upsert_bars(bars, source="bhavcopy", path=str(path))
        result["path"] = str(path)
        return result

    def ingest_folder(
        self,
        folder: str | Path,
        *,
        exchange: str = "NSE",
        timeframe: Optional[str] = None,
        isin_map: Optional[dict] = None,
    ) -> dict:
        root = Path(folder)
        files = sorted(
            [p for p in root.rglob("*") if p.suffix.lower() in {".csv", ".parquet"} and p.is_file()]
        )
        totals = {"files": 0, "rows_in": 0, "rows_upserted": 0, "failed": []}
        isin_map = {str(k).upper(): v for k, v in (isin_map or {}).items()}
        for path in files:
            try:
                symbol = infer_symbol_from_path(path)
                isin = isin_map.get(symbol)
                raw_cols = set()
                try:
                    sample = read_source_file(path)
                    raw_cols = {str(c).strip().lower() for c in sample.columns}
                except Exception:
                    sample = None
                if sample is not None and (
                    ("tottrdqty" in raw_cols or "no_of_shrs" in raw_cols)
                    and ("isin" in raw_cols or "isin_code" in raw_cols)
                ):
                    res = self.ingest_bhavcopy(path, exchange=exchange)
                else:
                    res = self.ingest_file(
                        path, symbol=symbol, isin=isin, exchange=exchange, timeframe=timeframe
                    )
                totals["files"] += 1
                totals["rows_in"] += int(res.get("rows_in") or 0)
                totals["rows_upserted"] += int(res.get("rows_upserted") or 0)
            except Exception as exc:  # noqa: BLE001
                totals["failed"].append({"path": str(path), "error": str(exc)})
                log.warning("Lake ingest failed for %s: %s", path, exc)
        return totals

    def ingest_download_log(self, rows: Iterable[dict], *, exchange: str = "NSE") -> dict:
        totals = {"files": 0, "rows_in": 0, "rows_upserted": 0, "failed": []}
        for row in rows:
            path = row.get("file_path") or row.get("path")
            if not path or not Path(path).exists():
                continue
            try:
                symbol = str(row.get("symbol") or infer_symbol_from_path(path))
                key = str(row.get("instrument_key") or "")
                isin = None
                if "|" in key:
                    maybe = key.split("|", 1)[1]
                    if is_valid_isin(maybe) or normalize_isin(maybe).startswith("INE"):
                        isin = maybe
                tf = row.get("interval")
                timeframe = None
                if tf:
                    t = str(tf).strip().lower().replace(" ", "")
                    timeframe = "1d" if t in {"day", "1d", "daily"} else t
                res = self.ingest_file(
                    path, symbol=symbol, isin=isin, exchange=exchange, timeframe=timeframe
                )
                totals["files"] += 1
                totals["rows_in"] += int(res.get("rows_in") or 0)
                totals["rows_upserted"] += int(res.get("rows_upserted") or 0)
            except Exception as exc:  # noqa: BLE001
                totals["failed"].append({"path": str(path), "error": str(exc)})
        return totals

    def _log(self, source, path, rows_in, rows_upserted, started, status, detail) -> None:
        try:
            with self.store.connect() as con:
                con.execute(
                    """
                    INSERT INTO ingest_log (id, source, path, rows_in, rows_upserted, started_at, finished_at, status, detail)
                    VALUES (nextval('ingest_log_id_seq'), ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [source, path, int(rows_in), int(rows_upserted), started, datetime.now(), status, detail],
                )
        except Exception as exc:  # noqa: BLE001
            log.debug("ingest_log write skipped: %s", exc)
