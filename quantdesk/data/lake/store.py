"""DuckDB catalog + partitioned Parquet bar store for the QuantDesk data lake.

Bars live under ``datalake/bars/exchange=.../timeframe=.../year=.../*.parquet``.
Instrument metadata, aliases, corporate actions, and universes live in
``datalake/lake.duckdb``. The catalog never stores OHLCV blobs; DuckDB scans the
Parquet files for cross-sectional queries.
"""
from __future__ import annotations

import os
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

import duckdb
import pandas as pd

from quantdesk.config import DATALAKE_DIR
from quantdesk.core.logging import get_logger

log = get_logger("data.lake.store")

BAR_COLUMNS = [
    "isin",
    "exchange",
    "symbol",
    "timeframe",
    "timestamp",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "turnover",
]

_SCHEMA_SQL = [
    """
    CREATE TABLE IF NOT EXISTS instruments (
        isin VARCHAR PRIMARY KEY,
        name VARCHAR,
        sector VARCHAR,
        industry VARCHAR,
        listing_date DATE,
        delisting_date DATE,
        primary_exchange VARCHAR,
        updated_at TIMESTAMP DEFAULT current_timestamp
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS listings (
        isin VARCHAR,
        exchange VARCHAR,
        symbol VARCHAR,
        listed_from DATE,
        listed_to DATE,
        PRIMARY KEY (isin, exchange, symbol, listed_from)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS symbol_aliases (
        isin VARCHAR,
        exchange VARCHAR,
        symbol VARCHAR,
        valid_from DATE,
        valid_to DATE,
        reason VARCHAR,
        PRIMARY KEY (isin, exchange, symbol, valid_from)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS corporate_actions (
        id INTEGER PRIMARY KEY,
        isin VARCHAR,
        ex_date DATE,
        action_type VARCHAR,
        ratio VARCHAR,
        amount DOUBLE,
        notes VARCHAR,
        created_at TIMESTAMP DEFAULT current_timestamp
    )
    """,
    """
    CREATE SEQUENCE IF NOT EXISTS corporate_actions_id_seq START 1
    """,
    """
    CREATE TABLE IF NOT EXISTS universes (
        name VARCHAR PRIMARY KEY,
        description VARCHAR,
        created_at TIMESTAMP DEFAULT current_timestamp
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS universe_members (
        universe VARCHAR,
        isin VARCHAR,
        symbol VARCHAR,
        exchange VARCHAR,
        effective_from DATE,
        effective_to DATE,
        PRIMARY KEY (universe, isin, effective_from)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS ingest_log (
        id INTEGER PRIMARY KEY,
        source VARCHAR,
        path VARCHAR,
        rows_in INTEGER,
        rows_upserted INTEGER,
        started_at TIMESTAMP,
        finished_at TIMESTAMP,
        status VARCHAR,
        detail VARCHAR
    )
    """,
    """
    CREATE SEQUENCE IF NOT EXISTS ingest_log_id_seq START 1
    """,
]


def default_lake_root() -> Path:
    return Path(DATALAKE_DIR)


class LakeStore:
    """Process-local handle to one lake directory."""

    def __init__(self, root: Optional[os.PathLike | str] = None):
        self.root = Path(root) if root is not None else default_lake_root()
        self.bars_dir = self.root / "bars"
        self.db_path = self.root / "lake.duckdb"
        self._lock = threading.RLock()
        self._ensure_layout()
        self._init_schema()

    def _ensure_layout(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.bars_dir.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def connect(self) -> Iterator[duckdb.DuckDBPyConnection]:
        with self._lock:
            con = duckdb.connect(str(self.db_path))
            try:
                yield con
            finally:
                con.close()

    def _init_schema(self) -> None:
        with self.connect() as con:
            for stmt in _SCHEMA_SQL:
                con.execute(stmt)

    def partition_path(self, exchange: str, timeframe: str, year: int) -> Path:
        exch = str(exchange or "NSE").strip().upper() or "NSE"
        tf = str(timeframe or "1d").strip().lower() or "1d"
        return self.bars_dir / f"exchange={exch}" / f"timeframe={tf}" / f"year={int(year)}" / "bars.parquet"

    def parquet_glob(self) -> str:
        return str(self.bars_dir / "**" / "*.parquet")

    def has_bars(self) -> bool:
        return any(self.bars_dir.rglob("*.parquet"))

    def read_partition(self, exchange: str, timeframe: str, year: int) -> pd.DataFrame:
        path = self.partition_path(exchange, timeframe, year)
        if not path.exists():
            return pd.DataFrame(columns=BAR_COLUMNS)
        df = pd.read_parquet(path)
        return _coerce_bars(df)

    def write_partition(self, exchange: str, timeframe: str, year: int, df: pd.DataFrame) -> Path:
        path = self.partition_path(exchange, timeframe, year)
        path.parent.mkdir(parents=True, exist_ok=True)
        frame = _coerce_bars(df)
        frame = frame.sort_values(["isin", "timestamp"]).drop_duplicates(
            subset=["isin", "exchange", "timeframe", "timestamp"], keep="last"
        )
        fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".bars.", suffix=".parquet.tmp")
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            frame.to_parquet(tmp_path, index=False, engine="pyarrow")
            os.replace(tmp_path, path)
        except BaseException:
            tmp_path.unlink(missing_ok=True)
            raise
        return path

    def scan_bars_sql(self, con: duckdb.DuckDBPyConnection) -> str:
        """Register a ``bars`` view over every partition. Empty lake -> empty view."""
        if not self.has_bars():
            con.execute(
                """
                CREATE OR REPLACE TEMP VIEW bars AS
                SELECT
                    CAST(NULL AS VARCHAR) AS isin,
                    CAST(NULL AS VARCHAR) AS exchange,
                    CAST(NULL AS VARCHAR) AS symbol,
                    CAST(NULL AS VARCHAR) AS timeframe,
                    CAST(NULL AS TIMESTAMP) AS timestamp,
                    CAST(NULL AS DOUBLE) AS open,
                    CAST(NULL AS DOUBLE) AS high,
                    CAST(NULL AS DOUBLE) AS low,
                    CAST(NULL AS DOUBLE) AS close,
                    CAST(NULL AS DOUBLE) AS volume,
                    CAST(NULL AS DOUBLE) AS turnover
                WHERE 1=0
                """
            )
            return "bars"
        glob = self.parquet_glob().replace("'", "''")
        con.execute(
            f"""
            CREATE OR REPLACE TEMP VIEW bars AS
            SELECT
                CAST(isin AS VARCHAR) AS isin,
                CAST(exchange AS VARCHAR) AS exchange,
                CAST(symbol AS VARCHAR) AS symbol,
                CAST(timeframe AS VARCHAR) AS timeframe,
                CAST(timestamp AS TIMESTAMP) AS timestamp,
                CAST(open AS DOUBLE) AS open,
                CAST(high AS DOUBLE) AS high,
                CAST(low AS DOUBLE) AS low,
                CAST(close AS DOUBLE) AS close,
                CAST(volume AS DOUBLE) AS volume,
                CAST(turnover AS DOUBLE) AS turnover
            FROM read_parquet('{glob}', union_by_name=true)
            """
        )
        return "bars"


def _coerce_bars(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame(columns=BAR_COLUMNS)
    out = df.copy()
    rename = {c: c.lower() for c in out.columns}
    out = out.rename(columns=rename)
    for col in BAR_COLUMNS:
        if col not in out.columns:
            out[col] = pd.NA
    out = out[BAR_COLUMNS]
    out["isin"] = out["isin"].astype(str).str.upper()
    out["exchange"] = out["exchange"].astype(str).str.upper()
    out["symbol"] = out["symbol"].astype(str)
    out["timeframe"] = out["timeframe"].astype(str).str.lower()
    out["timestamp"] = pd.to_datetime(out["timestamp"], errors="coerce")
    for col in ("open", "high", "low", "close", "volume", "turnover"):
        out[col] = pd.to_numeric(out[col], errors="coerce")
    out = out.dropna(subset=["isin", "timestamp", "close"])
    return out.reset_index(drop=True)
