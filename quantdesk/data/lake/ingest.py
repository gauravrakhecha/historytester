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


_DATE_TOKEN = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TF_TOKEN = re.compile(
    r"^(?:(\d+)\s*(?:minute|minutes|min|m)|day|daily|eod|1d|1h|60m|1hour|60minute)$",
    re.IGNORECASE,
)
_INTRADAY_STEM = re.compile(
    r"(?:^|[_\-])(\d+)\s*(minute|minutes|min|m)(?:[_\-.]|$)",
    re.IGNORECASE,
)
_HOUR_STEM = re.compile(r"(?:^|[_\-])(?:1h|60m|1hour|60minute)(?:[_\-.]|$)", re.IGNORECASE)
_DAILY_STEM = re.compile(r"(?:^|[_\-])(?:day|1d|daily|eod)(?:[_\-.]|$)", re.IGNORECASE)


def canonical_timeframe(value, default: str = "1d") -> str:
    """Map download-log / filename labels onto lake timeframes.

    Canonical forms: ``1m``, ``3m``, ``5m``, ``10m``, ``15m``, ``30m``, ``1h``, ``1d``.
    ``5Minute``, ``5 Min`` and ``5min`` all become ``5m``. ``60Minute`` becomes ``1h``.
    """
    text = str(value or "").strip().lower().replace(" ", "").replace("_", "").replace("-", "")
    if not text:
        return default
    if text in {"day", "1d", "d", "daily", "eod"}:
        return "1d"
    if text in {"1h", "60m", "1hour", "60minute", "60min", "hour"}:
        return "1h"
    m = re.fullmatch(r"(\d+)(?:minute|minutes|min|m)?", text)
    if m:
        minutes = int(m.group(1))
        if minutes == 60:
            return "1h"
        if minutes > 0:
            return f"{minutes}m"
    return default


def infer_symbol_from_path(path: str | Path) -> str:
    """Guess a ticker from a QuantDesk filename such as ``RELIANCE_Day_....parquet``.

    Timeframe and date tokens are stripped from the right so symbols that contain
    underscores (``FOO_BAR_5Min_...``) stay intact.
    """
    stem = Path(path).stem
    parent = Path(path).parent.name
    parts = [p for p in stem.split("_") if p] if stem else []
    while parts:
        tail = parts[-1]
        if _DATE_TOKEN.match(tail) or tail.lower() == "to" or _TF_TOKEN.match(tail):
            parts.pop()
            continue
        break
    token = "_".join(parts) if parts else parent
    if str(token).upper() in {"BARS", "DATA"} and parent:
        token = parent
    return str(token).replace(" ", "_").upper()


def infer_timeframe_from_path(path: str | Path, default: str = "1d") -> str:
    """Read the timeframe from the filename stem. Intraday tokens win over daily."""
    stem = Path(path).stem
    text = stem if stem else str(path)
    m = _INTRADAY_STEM.search(text)
    if m:
        return canonical_timeframe(f"{int(m.group(1))}m", default=default)
    if _HOUR_STEM.search(text):
        return "1h"
    if _DAILY_STEM.search(text):
        return "1d"
    # Fall back to the full path only after the stem had no timeframe token.
    lowered = str(path)
    m = _INTRADAY_STEM.search(lowered)
    if m:
        return canonical_timeframe(f"{int(m.group(1))}m", default=default)
    if _HOUR_STEM.search(lowered):
        return "1h"
    if _DAILY_STEM.search(lowered):
        return "1d"
    return canonical_timeframe(default, default="1d")


def lookup_master_isin(symbol: str, exchange: str = "NSE") -> Optional[str]:
    """Resolve a ticker to an ISIN from the on-disk master cache. No network."""
    sym = str(symbol or "").strip().upper().replace(" ", "_")
    if not sym:
        return None
    exch = str(exchange or "NSE").strip().upper() or "NSE"
    try:
        from quantdesk.data.master_list import _disk_load
    except Exception:  # noqa: BLE001
        return None
    frames = []
    for broker in ("Upstox", "OpenAlgo"):
        try:
            cached = _disk_load(broker)
        except Exception:  # noqa: BLE001
            cached = None
        if cached is not None and not cached.empty:
            frames.append(cached)
            break
    if not frames:
        return None
    df = frames[0]
    if "tradingsymbol" not in df.columns or "instrument_key" not in df.columns:
        return None
    names = df["tradingsymbol"].astype(str).str.strip().str.upper().str.replace(" ", "_")
    hits = df[names == sym]
    if hits.empty:
        return None
    if "segment" in hits.columns:
        seg = hits["segment"].fillna("").astype(str).str.upper()
        preferred = hits[seg.str.startswith(exch)]
        if not preferred.empty:
            hits = preferred
    for key in hits["instrument_key"].astype(str):
        if "|" not in key:
            continue
        maybe = key.split("|", 1)[1].strip()
        if is_valid_isin(maybe):
            return normalize_isin(maybe)
    if "isin" in hits.columns:
        for raw in hits["isin"].tolist():
            if is_valid_isin(raw):
                return normalize_isin(raw)
    return None


def resolve_ingest_isin(
    symbol: str,
    *,
    exchange: str = "NSE",
    isin: Optional[str] = None,
    isin_map: Optional[dict] = None,
    store=None,
) -> Optional[str]:
    """Pick a real ISIN from the caller, map, lake aliases, or master contract."""
    if isin and (is_valid_isin(isin) or str(isin).upper().startswith("LOCAL:")):
        token = normalize_isin(isin) if is_valid_isin(isin) else str(isin).strip()
        if is_valid_isin(token):
            return token
        if str(isin).upper().startswith("LOCAL:"):
            # Keep looking for a real ISIN before accepting a placeholder.
            pass
        elif token:
            return token
    mapped = None
    if isin_map:
        mapped = isin_map.get(str(symbol).upper()) or isin_map.get(str(symbol).upper().replace(" ", "_"))
        if mapped and is_valid_isin(mapped):
            return normalize_isin(mapped)
    if store is not None:
        found = _alias_isin(store, symbol, exchange)
        if found:
            return found
    master = lookup_master_isin(symbol, exchange)
    if master:
        return master
    if mapped:
        return str(mapped)
    if isin:
        return str(isin)
    return None


def _alias_isin(store, symbol: str, exchange: str) -> Optional[str]:
    sym = str(symbol or "").strip().upper()
    exch = str(exchange or "NSE").strip().upper() or "NSE"
    if not sym:
        return None
    try:
        with store.connect() as con:
            row = con.execute(
                """
                SELECT isin FROM symbol_aliases
                WHERE symbol = ? AND exchange = ?
                ORDER BY valid_from DESC
                LIMIT 1
                """,
                [sym, exch],
            ).fetchone()
            if row and row[0]:
                return str(row[0])
            row = con.execute(
                """
                SELECT isin FROM symbol_aliases
                WHERE symbol = ?
                ORDER BY valid_from DESC
                LIMIT 1
                """,
                [sym],
            ).fetchone()
            return str(row[0]) if row and row[0] else None
    except Exception:  # noqa: BLE001
        return None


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
    out["timeframe"] = canonical_timeframe(timeframe or "1d")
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
        self._register_instruments(frame)
        self._log(source, path, int(len(frame)), upserted, started, "ok", f"{partitions} partitions")
        return {"rows_in": int(len(frame)), "rows_upserted": upserted, "partitions": partitions}

    def _register_instruments(self, bars: pd.DataFrame) -> None:
        """Ensure every ingested ISIN/symbol pair exists in the catalog."""
        if bars is None or bars.empty:
            return
        needed = [c for c in ("isin", "symbol", "exchange") if c in bars.columns]
        if "isin" not in needed:
            return
        rows = bars[needed].drop_duplicates()
        try:
            with self.store.connect() as con:
                for rec in rows.itertuples(index=False):
                    isin = str(getattr(rec, "isin", "") or "").strip()
                    if not isin:
                        continue
                    symbol = str(getattr(rec, "symbol", "") or "").strip().upper()
                    exchange = str(getattr(rec, "exchange", "") or "NSE").strip().upper() or "NSE"
                    exists = con.execute("SELECT 1 FROM instruments WHERE isin = ?", [isin]).fetchone()
                    if not exists:
                        con.execute(
                            """
                            INSERT INTO instruments (isin, name, sector, industry, listing_date, delisting_date, primary_exchange)
                            VALUES (?, ?, '', '', NULL, NULL, ?)
                            """,
                            [isin, symbol or isin, exchange],
                        )
                    if symbol:
                        alias = con.execute(
                            """
                            SELECT 1 FROM symbol_aliases
                            WHERE isin = ? AND exchange = ? AND symbol = ?
                            LIMIT 1
                            """,
                            [isin, exchange, symbol],
                        ).fetchone()
                        if not alias:
                            con.execute(
                                """
                                INSERT INTO symbol_aliases (isin, exchange, symbol, valid_from, valid_to, reason)
                                VALUES (?, ?, ?, DATE '1990-01-01', NULL, 'ingest')
                                """,
                                [isin, exchange, symbol],
                            )
                            listing = con.execute(
                                """
                                SELECT 1 FROM listings
                                WHERE isin = ? AND exchange = ? AND symbol = ?
                                LIMIT 1
                                """,
                                [isin, exchange, symbol],
                            ).fetchone()
                            if not listing:
                                con.execute(
                                    """
                                    INSERT INTO listings (isin, exchange, symbol, listed_from, listed_to)
                                    VALUES (?, ?, ?, DATE '1990-01-01', NULL)
                                    """,
                                    [isin, exchange, symbol],
                                )
        except Exception as exc:  # noqa: BLE001
            log.debug("instrument registration skipped: %s", exc)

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
        isin_map: Optional[dict] = None,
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
            resolved_symbol = symbol or infer_symbol_from_path(p)
            resolved_isin = resolve_ingest_isin(
                resolved_symbol,
                exchange=exchange,
                isin=isin,
                isin_map=isin_map,
                store=self.store,
            )
            tf = canonical_timeframe(timeframe, default="") if timeframe else infer_timeframe_from_path(p)
            bars = normalize_ohlcv_frame(
                raw,
                symbol=resolved_symbol,
                isin=resolved_isin,
                exchange=exchange,
                timeframe=tf or infer_timeframe_from_path(p),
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
                isin = resolve_ingest_isin(
                    symbol, exchange=exchange, isin=isin_map.get(symbol), isin_map=isin_map, store=self.store
                )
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
                        path,
                        symbol=symbol,
                        isin=isin,
                        exchange=exchange,
                        timeframe=timeframe,
                        isin_map=isin_map,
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
                timeframe = canonical_timeframe(tf) if tf else None
                if not isin:
                    isin = resolve_ingest_isin(symbol, exchange=exchange, store=self.store)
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
