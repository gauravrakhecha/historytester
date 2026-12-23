"""Persistent DuckDB vector pattern store under the gitignored datalake/ root."""
from __future__ import annotations

import json
import uuid
from datetime import datetime
from pathlib import Path
from typing import Optional, Sequence

import numpy as np
import pandas as pd

from quantdesk.config import DATALAKE_DIR
from quantdesk.data.lake.store import LakeStore
from quantdesk.research.features import FEATURE_NAMES, vector_array

_PATTERN_SQL = [
    """
    CREATE TABLE IF NOT EXISTS pattern_runs (
        run_id VARCHAR PRIMARY KEY,
        created_at TIMESTAMP,
        params_json VARCHAR,
        n_events INTEGER,
        n_promoted INTEGER,
        notes VARCHAR
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS pattern_vectors (
        vector_id VARCHAR PRIMARY KEY,
        run_id VARCHAR,
        isin VARCHAR,
        symbol VARCHAR,
        event_type VARCHAR,
        event_time TIMESTAMP,
        direction INTEGER,
        regime VARCHAR,
        scenario VARCHAR,
        features_json VARCHAR,
        feature_blob VARCHAR,
        fwd_ret_5 DOUBLE,
        fwd_ret_15 DOUBLE,
        fwd_ret_30 DOUBLE,
        fwd_ret_60 DOUBLE,
        mfe DOUBLE,
        mae DOUBLE,
        hit INTEGER,
        profit_factor DOUBLE,
        promoted BOOLEAN,
        dsr DOUBLE,
        fdr_q DOUBLE,
        params_json VARCHAR
    )
    """,
]


class PatternStore:
    """Labeled pre-event vectors and run metadata in ``datalake/lake.duckdb``."""

    def __init__(self, root: Optional[str | Path] = None):
        self.root = Path(root) if root is not None else Path(DATALAKE_DIR)
        self.store = LakeStore(self.root)
        self._init_schema()

    def _init_schema(self) -> None:
        with self.store.connect() as con:
            for stmt in _PATTERN_SQL:
                con.execute(stmt)

    def start_run(self, params: Optional[dict] = None, notes: str = "") -> str:
        run_id = uuid.uuid4().hex
        with self.store.connect() as con:
            con.execute(
                """
                INSERT INTO pattern_runs (run_id, created_at, params_json, n_events, n_promoted, notes)
                VALUES (?, ?, ?, 0, 0, ?)
                """,
                [run_id, datetime.now(), json.dumps(params or {}, default=str), notes],
            )
        return run_id

    def finish_run(self, run_id: str, *, n_events: int, n_promoted: int) -> None:
        with self.store.connect() as con:
            con.execute(
                "UPDATE pattern_runs SET n_events = ?, n_promoted = ? WHERE run_id = ?",
                [int(n_events), int(n_promoted), run_id],
            )

    def insert_vectors(self, run_id: str, rows: pd.DataFrame, *, params: Optional[dict] = None) -> int:
        if rows is None or rows.empty:
            return 0
        payload = []
        params_json = json.dumps(params or {}, default=str)
        for rec in rows.to_dict("records"):
            feats = {name: rec.get(name) for name in FEATURE_NAMES}
            blob = json.dumps([_finite(feats[name]) for name in FEATURE_NAMES])
            payload.append((
                uuid.uuid4().hex,
                run_id,
                str(rec.get("isin") or ""),
                str(rec.get("symbol") or ""),
                str(rec.get("event_type") or ""),
                pd.Timestamp(rec.get("event_time")).to_pydatetime() if rec.get("event_time") is not None else None,
                int(rec.get("direction") or 0),
                str(rec.get("regime") or ""),
                str(rec.get("scenario") or ""),
                json.dumps(feats, default=str),
                blob,
                _finite(rec.get("fwd_ret_5")),
                _finite(rec.get("fwd_ret_15")),
                _finite(rec.get("fwd_ret_30")),
                _finite(rec.get("fwd_ret_60")),
                _finite(rec.get("mfe")),
                _finite(rec.get("mae")),
                int(rec.get("hit") or 0),
                _finite(rec.get("profit_factor")),
                bool(rec.get("promoted", False)),
                _finite(rec.get("dsr")),
                _finite(rec.get("fdr_q")),
                params_json,
            ))
        with self.store.connect() as con:
            con.executemany(
                """
                INSERT INTO pattern_vectors (
                    vector_id, run_id, isin, symbol, event_type, event_time, direction,
                    regime, scenario, features_json, feature_blob,
                    fwd_ret_5, fwd_ret_15, fwd_ret_30, fwd_ret_60, mfe, mae, hit,
                    profit_factor, promoted, dsr, fdr_q, params_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                payload,
            )
        return len(payload)

    def vectors(self, *, promoted_only: bool = False, run_id: Optional[str] = None) -> pd.DataFrame:
        clauses = []
        params: list = []
        if promoted_only:
            clauses.append("promoted = TRUE")
        if run_id:
            clauses.append("run_id = ?")
            params.append(run_id)
        sql = "SELECT * FROM pattern_vectors"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY event_time"
        with self.store.connect() as con:
            df = con.execute(sql, params).df()
        return df

    def runs(self) -> pd.DataFrame:
        with self.store.connect() as con:
            return con.execute("SELECT * FROM pattern_runs ORDER BY created_at DESC").df()

    def feature_matrix(self, *, promoted_only: bool = False) -> tuple[pd.DataFrame, np.ndarray]:
        df = self.vectors(promoted_only=promoted_only)
        if df.empty:
            return df, np.zeros((0, len(FEATURE_NAMES)))
        mats = []
        for blob in df["feature_blob"].tolist():
            try:
                mats.append(np.asarray(json.loads(blob), dtype=float))
            except (TypeError, json.JSONDecodeError):
                mats.append(np.zeros(len(FEATURE_NAMES)))
        return df, np.vstack(mats)

    def summary(self) -> dict:
        with self.store.connect() as con:
            n_vec = con.execute("SELECT count(*) FROM pattern_vectors").fetchone()[0]
            n_prom = con.execute("SELECT count(*) FROM pattern_vectors WHERE promoted = TRUE").fetchone()[0]
            n_runs = con.execute("SELECT count(*) FROM pattern_runs").fetchone()[0]
        return {
            "root": str(self.root),
            "runs": int(n_runs),
            "vectors": int(n_vec),
            "promoted": int(n_prom),
        }


def row_vector(row: dict | pd.Series) -> np.ndarray:
    if isinstance(row, pd.Series):
        row = row.to_dict()
    if "feature_blob" in row and row["feature_blob"]:
        try:
            return np.asarray(json.loads(row["feature_blob"]), dtype=float)
        except (TypeError, json.JSONDecodeError):
            pass
    return vector_array(row)


def _finite(value):
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if np.isfinite(out) else None
