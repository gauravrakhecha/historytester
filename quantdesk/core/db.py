"""
quantdesk.core.db — the ONE database layer.

The original app opened ``sqlite3.connect(DB_FILE, timeout=10)`` inline in ~20 places and
created the schema in ``init_db()``. This centralises:

- schema creation (identical tables to the original: downloads_log, bulk_templates,
  backtests, settings, ml_patterns) so an existing DB is 100% compatible,
- a single ``connect()`` context manager (WAL + busy timeout for fewer "database is locked"),
- thin repository helpers for the download log, templates and backtests.

All SQL that the original performed is reproduced here so behaviour is unchanged.
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from typing import Iterator

import pandas as pd

from quantdesk.config import DB_FILE

_SCHEMA = [
    """CREATE TABLE IF NOT EXISTS downloads_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        broker TEXT, symbol TEXT, instrument_key TEXT,
        interval TEXT, start_date TEXT, end_date TEXT,
        file_path TEXT, downloaded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)""",
    """CREATE TABLE IF NOT EXISTS bulk_templates (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT UNIQUE, symbols TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)""",
    """CREATE TABLE IF NOT EXISTS backtests (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        strategy_name TEXT, symbol TEXT, timeframe TEXT, start_date TEXT, end_date TEXT,
        parameters TEXT, return_pct REAL, max_drawdown_pct REAL, win_rate_pct REAL, plot_file TEXT,
        num_trades INTEGER DEFAULT 0, sharpe_ratio REAL DEFAULT 0, strategy_config TEXT, full_stats TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)""",
    """CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)""",
    """CREATE TABLE IF NOT EXISTS ml_patterns (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        strategy_name TEXT, target_metric TEXT, dataset_path TEXT,
        pattern_rules TEXT, win_rate REAL, samples INTEGER,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)""",
]

# Columns added in v5 (NOW bucket). Added idempotently to an existing backtests table so old
# DBs keep working: buried metrics (#5), data-quality (#3), real charges (#2), repro hashes (#9),
# and a daily equity curve for the Results leaderboard / tearsheets (#4/#6).
_BACKTEST_EXTRA_COLS = {
    "profit_factor": "REAL",
    "expectancy_pct": "REAL",
    "sqn": "REAL",
    "buy_hold_return_pct": "REAL",
    "quality_score": "REAL",
    "segment": "TEXT",
    "net_return_pct": "REAL",
    "total_charges": "REAL",
    "dataset_hash": "TEXT",
    "config_hash": "TEXT",
    "strategy_hash": "TEXT",
    "code_hash": "TEXT",
    "equity_curve_json": "TEXT",
    # Per-trade log (compact JSON records) so the Results page can rebuild the India tax
    # breakdown CSV for a saved run. Older runs simply have NULL here.
    "trades_json": "TEXT",
}

_initialised = False


_DOWNLOAD_EXTRA_COLS = {
    "corp_actions": "INTEGER",  # 1 if this file was adjusted for splits/dividends/rights
    "empty_days": "TEXT",       # comma-separated dates fetched and confirmed to have no bars
}


def _migrate(conn) -> None:
    """Add any missing columns (idempotent)."""
    existing = {r[1] for r in conn.execute("PRAGMA table_info(backtests)").fetchall()}
    for col, typ in _BACKTEST_EXTRA_COLS.items():
        if col not in existing:
            conn.execute(f"ALTER TABLE backtests ADD COLUMN {col} {typ}")
    downloads = {r[1] for r in conn.execute("PRAGMA table_info(downloads_log)").fetchall()}
    for col, typ in _DOWNLOAD_EXTRA_COLS.items():
        if col not in downloads:
            conn.execute(f"ALTER TABLE downloads_log ADD COLUMN {col} {typ}")


@contextmanager
def connect(timeout: float = 10.0) -> Iterator[sqlite3.Connection]:
    """Yield a sqlite connection (WAL, foreign keys on). Commits on clean exit."""
    conn = sqlite3.connect(DB_FILE, timeout=timeout)
    try:
        # WAL is a persistent file-level setting (set once in init_db); only per-connection
        # PRAGMAs belong here. Re-running journal_mode=WAL on every connect() was wasted work.
        conn.execute("PRAGMA foreign_keys=ON")
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    """Create all tables if missing. Idempotent; safe to call on every import path."""
    global _initialised
    if _initialised:
        return
    with connect() as conn:
        conn.execute("PRAGMA journal_mode=WAL")  # persistent; set once here, not per-connect
        for stmt in _SCHEMA:
            conn.execute(stmt)
        _migrate(conn)
    _initialised = True


# Full ordered column set the inserts/leaderboard use (legacy + v5 extras).
_BACKTEST_COLUMNS = [
    "strategy_name", "symbol", "timeframe", "start_date", "end_date", "parameters",
    "return_pct", "max_drawdown_pct", "win_rate_pct", "num_trades", "sharpe_ratio",
    "plot_file", "full_stats", "strategy_config",
] + list(_BACKTEST_EXTRA_COLS.keys())


def insert_backtest(row: dict) -> None:
    """Insert one backtests row from a dict (missing keys default to None). Single-writer safe."""
    init_db()
    cols = _BACKTEST_COLUMNS
    placeholders = ", ".join("?" for _ in cols)
    vals = [row.get(c) for c in cols]
    with connect() as conn:
        conn.execute(
            f"INSERT INTO backtests ({', '.join(cols)}) VALUES ({placeholders})", vals
        )


def trades_to_json(trades) -> str | None:
    """Serialise a backtesting.py ``_trades`` frame (or enriched trades) to compact JSON.

    Keeps only the columns the India tax breakdown / blotter need. Returns None when there is
    nothing to store so older code paths keep writing NULL.
    """
    import json as _json
    try:
        if trades is None or getattr(trades, "empty", True):
            return None
        cols = [c for c in ("EntryTime", "ExitTime", "Size", "EntryPrice", "ExitPrice", "PnL",
                            "ReturnPct", "EntryBar", "ExitBar") if c in trades.columns]
        if not {"Size", "EntryPrice", "ExitPrice"}.issubset(cols):
            return None
        sub = trades[cols].copy()
        for c in ("EntryTime", "ExitTime"):
            if c in sub.columns:
                sub[c] = sub[c].astype(str)
        return _json.dumps(_json.loads(sub.to_json(orient="records", double_precision=6)))
    except Exception:  # noqa: BLE001 - persistence extras must never fail a save
        return None


# --- download log -----------------------------------------------------------
def _canonical_interval(interval) -> str:
    """Lazy import so ``catalog`` and ``db`` can call each other without an import cycle."""
    from quantdesk.data.catalog import canonical_interval_label
    return canonical_interval_label(interval)


def log_download(broker, symbol, key, interval, start, end, path, *, corp_actions=None, empty_days=None) -> None:
    """Insert one download-log row. Interval text is stored in canonical form (``15Minute``)."""
    try:
        init_db()
        with connect() as conn:
            conn.execute(
                """INSERT INTO downloads_log
                   (broker, symbol, instrument_key, interval, start_date, end_date, file_path,
                    corp_actions, empty_days)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    broker, symbol, str(key), _canonical_interval(interval),
                    str(start), str(end), path, corp_actions, empty_days,
                ),
            )
    except Exception as e:  # noqa: BLE001 — mirror original best-effort logging
        print(f"DB Log Error: {e}")


def upsert_download(
    broker,
    symbol,
    key,
    interval,
    start,
    end,
    path,
    *,
    corp_actions=None,
    empty_days=None,
    match_paths=None,
    insert_if_missing: bool = True,
) -> str | None:
    """Update the existing dataset row, or insert one when this is a new file.

    Matches on the previous/new ``file_path`` first, then on broker + symbol + canonical
    interval. Other log rows that point at the same file are removed so a top-up does
    not leave a duplicate. Returns ``"updated"``, ``"inserted"``, or ``None`` when
    nothing was inserted because ``insert_if_missing`` is false.
    """
    try:
        init_db()
        canon = _canonical_interval(interval)
        paths = []
        for candidate in list(match_paths or []) + [path]:
            text = str(candidate or "").strip()
            if text and text not in paths:
                paths.append(text)
        with connect() as conn:
            row_id = None
            for candidate in paths:
                found = conn.execute(
                    "SELECT id FROM downloads_log WHERE file_path = ? ORDER BY id DESC LIMIT 1",
                    (candidate,),
                ).fetchone()
                if found:
                    row_id = found[0]
                    break
            if row_id is None:
                for rid, stored in conn.execute(
                    "SELECT id, interval FROM downloads_log WHERE broker = ? AND symbol = ? ORDER BY id DESC",
                    (broker, symbol),
                ):
                    if _canonical_interval(stored) == canon:
                        row_id = rid
                        break
            if row_id is None:
                if not insert_if_missing:
                    return None
                conn.execute(
                    """INSERT INTO downloads_log
                       (broker, symbol, instrument_key, interval, start_date, end_date, file_path,
                        corp_actions, empty_days)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (broker, symbol, str(key), canon, str(start), str(end), str(path), corp_actions, empty_days),
                )
                return "inserted"
            conn.execute(
                """UPDATE downloads_log
                   SET broker = ?, symbol = ?, instrument_key = ?, interval = ?,
                       start_date = ?, end_date = ?, file_path = ?,
                       corp_actions = ?, empty_days = ?,
                       downloaded_at = CURRENT_TIMESTAMP
                   WHERE id = ?""",
                (
                    broker, symbol, str(key), canon, str(start), str(end), str(path),
                    corp_actions, empty_days, row_id,
                ),
            )
            if paths:
                marks = ",".join("?" for _ in paths)
                conn.execute(
                    f"DELETE FROM downloads_log WHERE file_path IN ({marks}) AND id != ?",
                    (*paths, row_id),
                )
            return "updated"
    except Exception as e:  # noqa: BLE001
        print(f"DB Log Error: {e}")
        return None


def get_download_history() -> pd.DataFrame:
    try:
        with connect() as conn:
            return pd.read_sql_query(
                "SELECT * FROM downloads_log ORDER BY downloaded_at DESC", conn
            )
    except Exception:
        return pd.DataFrame()


# --- templates --------------------------------------------------------------
def get_templates() -> pd.DataFrame:
    try:
        with connect() as conn:
            return pd.read_sql_query(
                "SELECT name, symbols FROM bulk_templates ORDER BY name", conn
            )
    except Exception:
        return pd.DataFrame(columns=["name", "symbols"])


def save_template(name: str, symbols_str: str):
    if not name or not symbols_str:
        return False, "Name or Symbols empty"
    try:
        with connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO bulk_templates (name, symbols) VALUES (?, ?)",
                (name, symbols_str),
            )
        return True, "Saved successfully"
    except Exception as e:  # noqa: BLE001
        return False, str(e)


def delete_template(name: str) -> bool:
    try:
        with connect() as conn:
            conn.execute("DELETE FROM bulk_templates WHERE name = ?", (name,))
        return True
    except Exception:
        return False


def gross_return_before_charges(net_return_pct, total_charges, initial_capital) -> float | None:
    """Charge-free gross return (%) = net return (%) + charges / initial capital (%).

    The engine applies India charges inside the simulation, so its ``Return [%]`` is already
    NET. ``return_pct`` in the results DB is meant to be the gross figure the Results page
    compares against ``net_return_pct``; this converts one to the other.
    """
    try:
        if net_return_pct is None:
            return None
        net = float(net_return_pct)
        ch = float(total_charges or 0.0)
        cap = float(initial_capital or 0.0)
        if cap <= 0 or ch != ch:
            return net
        return net + ch / cap * 100.0
    except (TypeError, ValueError):
        return None
