"""Public DataLake facade: instruments, aliases, actions, universes, queries."""
from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from typing import Optional, Sequence

import pandas as pd

from quantdesk.config import BANK_NIFTY_LIST, NIFTY_50_LIST
from quantdesk.core.logging import get_logger
from quantdesk.data.lake.adjust import actions_for_isin, apply_adjustment
from quantdesk.data.lake.ingest import LakeIngestor
from quantdesk.data.lake.isin import canonical_isin, is_valid_isin, normalize_isin
from quantdesk.data.lake.store import LakeStore
from quantdesk.data.quality import effective_holidays

log = get_logger("data.lake")


def _as_date(value) -> Optional[date]:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    ts = pd.to_datetime(value, errors="coerce")
    if pd.isna(ts):
        return None
    return ts.date()


class DataLake:
    """ISIN-keyed DuckDB + Parquet analytical lake."""

    def __init__(self, root: Optional[str | Path] = None):
        self.store = LakeStore(root)
        self.ingest = LakeIngestor(self.store)

    @property
    def root(self) -> Path:
        return self.store.root

    # --- instruments / aliases -------------------------------------------------
    def upsert_instrument(
        self,
        isin: str,
        *,
        name: str = "",
        sector: str = "",
        industry: str = "",
        listing_date=None,
        delisting_date=None,
        primary_exchange: str = "NSE",
        symbol: Optional[str] = None,
        exchange: Optional[str] = None,
    ) -> str:
        key = canonical_isin(isin, symbol=symbol, exchange=exchange or primary_exchange)
        with self.store.connect() as con:
            con.execute(
                """
                INSERT INTO instruments (isin, name, sector, industry, listing_date, delisting_date, primary_exchange, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, now())
                ON CONFLICT (isin) DO UPDATE SET
                    name = COALESCE(NULLIF(excluded.name, ''), instruments.name),
                    sector = COALESCE(NULLIF(excluded.sector, ''), instruments.sector),
                    industry = COALESCE(NULLIF(excluded.industry, ''), instruments.industry),
                    listing_date = COALESCE(excluded.listing_date, instruments.listing_date),
                    delisting_date = COALESCE(excluded.delisting_date, instruments.delisting_date),
                    primary_exchange = COALESCE(NULLIF(excluded.primary_exchange, ''), instruments.primary_exchange),
                    updated_at = now()
                """,
                [
                    key,
                    name or "",
                    sector or "",
                    industry or "",
                    _as_date(listing_date),
                    _as_date(delisting_date),
                    (primary_exchange or "NSE").upper(),
                ],
            )
        if symbol:
            self.add_alias(
                key,
                symbol,
                exchange=exchange or primary_exchange or "NSE",
                valid_from=listing_date,
                valid_to=delisting_date,
                reason="listing",
            )
        return key

    def add_alias(
        self,
        isin: str,
        symbol: str,
        *,
        exchange: str = "NSE",
        valid_from=None,
        valid_to=None,
        reason: str = "alias",
    ) -> None:
        key = canonical_isin(isin, symbol=symbol, exchange=exchange)
        start = _as_date(valid_from) or date(1990, 1, 1)
        end = _as_date(valid_to)
        exch = str(exchange or "NSE").upper()
        sym = str(symbol).strip().upper()
        with self.store.connect() as con:
            con.execute(
                """
                INSERT INTO symbol_aliases (isin, exchange, symbol, valid_from, valid_to, reason)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT (isin, exchange, symbol, valid_from) DO UPDATE SET
                    valid_to = excluded.valid_to,
                    reason = excluded.reason
                """,
                [key, exch, sym, start, end, reason],
            )
            con.execute(
                """
                INSERT INTO listings (isin, exchange, symbol, listed_from, listed_to)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT (isin, exchange, symbol, listed_from) DO UPDATE SET
                    listed_to = excluded.listed_to
                """,
                [key, exch, sym, start, end],
            )
            exists = con.execute("SELECT 1 FROM instruments WHERE isin = ?", [key]).fetchone()
            if not exists:
                con.execute(
                    """
                    INSERT INTO instruments (isin, name, sector, industry, listing_date, delisting_date, primary_exchange)
                    VALUES (?, ?, '', '', ?, ?, ?)
                    """,
                    [key, sym, start, end, exch],
                )

    def resolve_isin(
        self,
        symbol: str,
        *,
        exchange: str = "NSE",
        as_of=None,
    ) -> Optional[str]:
        """Map a ticker (current or historical) to its canonical ISIN."""
        sym = str(symbol or "").strip().upper()
        exch = str(exchange or "NSE").upper()
        if not sym:
            return None
        if is_valid_isin(sym):
            return normalize_isin(sym)
        day = _as_date(as_of)
        with self.store.connect() as con:
            if day is None:
                row = con.execute(
                    """
                    SELECT isin FROM symbol_aliases
                    WHERE symbol = ? AND exchange = ?
                    ORDER BY valid_from DESC
                    LIMIT 1
                    """,
                    [sym, exch],
                ).fetchone()
            else:
                row = con.execute(
                    """
                    SELECT isin FROM symbol_aliases
                    WHERE symbol = ? AND exchange = ?
                      AND valid_from <= ?
                      AND (valid_to IS NULL OR valid_to >= ?)
                    ORDER BY valid_from DESC
                    LIMIT 1
                    """,
                    [sym, exch, day, day],
                ).fetchone()
            if row:
                return row[0]
            # Dual listing: same ticker on the other exchange still maps by symbol.
            row = con.execute(
                """
                SELECT isin FROM symbol_aliases
                WHERE symbol = ?
                ORDER BY valid_from DESC
                LIMIT 1
                """,
                [sym],
            ).fetchone()
            return row[0] if row else None

    def instruments(self, *, include_delisted: bool = True) -> pd.DataFrame:
        with self.store.connect() as con:
            df = con.execute("SELECT * FROM instruments ORDER BY isin").df()
        if df.empty or include_delisted:
            return df
        today = date.today()
        mask = df["delisting_date"].isna() | (pd.to_datetime(df["delisting_date"]).dt.date >= today)
        return df[mask].reset_index(drop=True)

    def _latest_symbol(self, isin: str, *, exchange: str = "NSE") -> Optional[str]:
        aliases = self.aliases(isin)
        if aliases.empty:
            return None
        exch = str(exchange or "NSE").upper()
        same = aliases[aliases["exchange"].astype(str).str.upper() == exch]
        pool = same if not same.empty else aliases
        current = pool[pool["valid_to"].isna()]
        pick = current if not current.empty else pool
        return str(pick.iloc[-1]["symbol"])

    def aliases(self, isin: Optional[str] = None) -> pd.DataFrame:
        with self.store.connect() as con:
            if isin:
                return con.execute(
                    "SELECT * FROM symbol_aliases WHERE isin = ? ORDER BY valid_from",
                    [canonical_isin(isin)],
                ).df()
            return con.execute("SELECT * FROM symbol_aliases ORDER BY isin, valid_from").df()

    def mark_delisted(self, isin: str, delisting_date) -> None:
        key = canonical_isin(isin)
        day = _as_date(delisting_date)
        with self.store.connect() as con:
            con.execute(
                "UPDATE instruments SET delisting_date = ?, updated_at = now() WHERE isin = ?",
                [day, key],
            )
            con.execute(
                "UPDATE symbol_aliases SET valid_to = ? WHERE isin = ? AND valid_to IS NULL",
                [day, key],
            )

    # --- corporate actions -----------------------------------------------------
    def add_corporate_action(
        self,
        isin: str,
        ex_date,
        action_type: str,
        *,
        ratio: Optional[str] = None,
        amount: Optional[float] = None,
        notes: str = "",
    ) -> int:
        key = canonical_isin(isin)
        with self.store.connect() as con:
            con.execute(
                """
                INSERT INTO corporate_actions (id, isin, ex_date, action_type, ratio, amount, notes)
                VALUES (nextval('corporate_actions_id_seq'), ?, ?, ?, ?, ?, ?)
                """,
                [key, _as_date(ex_date), str(action_type).upper(), ratio, amount, notes],
            )
            row = con.execute("SELECT max(id) FROM corporate_actions").fetchone()
            return int(row[0])

    def corporate_actions(self, isin: Optional[str] = None) -> pd.DataFrame:
        with self.store.connect() as con:
            if isin:
                return con.execute(
                    "SELECT * FROM corporate_actions WHERE isin = ? ORDER BY ex_date",
                    [canonical_isin(isin)],
                ).df()
            return con.execute("SELECT * FROM corporate_actions ORDER BY isin, ex_date").df()

    # --- universes -------------------------------------------------------------
    def define_universe(
        self,
        name: str,
        members: Sequence[dict] | Sequence[str],
        *,
        description: str = "",
        exchange: str = "NSE",
        effective_from=None,
        effective_to=None,
    ) -> int:
        uname = str(name).strip()
        if not uname:
            raise ValueError("Universe name is required.")
        start = _as_date(effective_from) or date(1990, 1, 1)
        end = _as_date(effective_to)
        rows = []
        for item in members:
            if isinstance(item, str):
                token = item.strip().upper()
                if is_valid_isin(token):
                    isin = canonical_isin(token)
                    symbol = self._latest_symbol(isin, exchange=exchange) or token
                else:
                    symbol = token
                    isin = self.resolve_isin(symbol, exchange=exchange) or canonical_isin(
                        None, symbol=symbol, exchange=exchange
                    )
                rows.append((uname, isin, symbol, exchange.upper(), start, end))
            else:
                symbol = str(item.get("symbol") or "").strip().upper()
                exch = str(item.get("exchange") or exchange).upper()
                isin = item.get("isin") or self.resolve_isin(symbol, exchange=exch)
                isin = canonical_isin(isin, symbol=symbol, exchange=exch)
                rows.append(
                    (
                        uname,
                        isin,
                        symbol,
                        exch,
                        _as_date(item.get("effective_from")) or start,
                        _as_date(item.get("effective_to")) or end,
                    )
                )
        with self.store.connect() as con:
            con.execute(
                """
                INSERT INTO universes (name, description) VALUES (?, ?)
                ON CONFLICT (name) DO UPDATE SET description = excluded.description
                """,
                [uname, description],
            )
            con.execute("DELETE FROM universe_members WHERE universe = ?", [uname])
            if rows:
                con.executemany(
                    """
                    INSERT INTO universe_members (universe, isin, symbol, exchange, effective_from, effective_to)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    rows,
                )
        return len(rows)

    def seed_index_universes(self) -> None:
        """Install NIFTY 50 and NIFTY BANK membership from the config symbol lists."""
        self.define_universe("NIFTY 50", NIFTY_50_LIST, description="NSE NIFTY 50 symbols from config")
        self.define_universe("NIFTY BANK", BANK_NIFTY_LIST, description="NSE NIFTY BANK symbols from config")

    def list_universes(self) -> pd.DataFrame:
        with self.store.connect() as con:
            return con.execute(
                """
                SELECT u.name, u.description, u.created_at, COUNT(m.isin) AS members
                FROM universes u
                LEFT JOIN universe_members m ON m.universe = u.name
                GROUP BY 1, 2, 3
                ORDER BY u.name
                """
            ).df()

    def universe_members(self, name: str, *, as_of=None) -> pd.DataFrame:
        day = _as_date(as_of)
        with self.store.connect() as con:
            if day is None:
                return con.execute(
                    "SELECT * FROM universe_members WHERE universe = ? ORDER BY symbol",
                    [name],
                ).df()
            return con.execute(
                """
                SELECT * FROM universe_members
                WHERE universe = ?
                  AND effective_from <= ?
                  AND (effective_to IS NULL OR effective_to >= ?)
                ORDER BY symbol
                """,
                [name, day, day],
            ).df()

    # --- queries ---------------------------------------------------------------
    def query(self, sql: str, params: Optional[Sequence] = None) -> pd.DataFrame:
        """Run SQL against the lake. The Parquet bars are exposed as view ``bars``."""
        with self.store.connect() as con:
            self.store.scan_bars_sql(con)
            if params:
                return con.execute(sql, list(params)).df()
            return con.execute(sql).df()

    def load_bars(
        self,
        *,
        isins: Optional[Sequence[str]] = None,
        symbols: Optional[Sequence[str]] = None,
        universe: Optional[str] = None,
        exchange: Optional[str] = None,
        timeframe: str = "1d",
        start=None,
        end=None,
        adjusted: bool = False,
        adjust_dividends: bool = False,
        as_of=None,
        include_delisted: bool = True,
    ) -> pd.DataFrame:
        keys: list[str] = []
        if universe:
            members = self.universe_members(universe, as_of=as_of or end)
            keys.extend(members["isin"].astype(str).tolist() if not members.empty else [])
        if isins:
            keys.extend(canonical_isin(x) for x in isins)
        if symbols:
            for sym in symbols:
                resolved = self.resolve_isin(sym, exchange=exchange or "NSE", as_of=as_of or end)
                keys.append(resolved or canonical_isin(None, symbol=sym, exchange=exchange or "NSE"))
        keys = list(dict.fromkeys(keys))

        clauses = ["timeframe = ?"]
        params: list = [str(timeframe).lower()]
        if exchange:
            clauses.append("exchange = ?")
            params.append(str(exchange).upper())
        if keys:
            placeholders = ",".join(["?"] * len(keys))
            clauses.append(f"isin IN ({placeholders})")
            params.extend(keys)
        if start is not None:
            clauses.append("timestamp >= ?")
            params.append(pd.Timestamp(start).to_pydatetime())
        if end is not None:
            clauses.append("timestamp <= ?")
            params.append(pd.Timestamp(end).to_pydatetime())
        sql = "SELECT * FROM bars WHERE " + " AND ".join(clauses) + " ORDER BY isin, timestamp"
        bars = self.query(sql, params)
        if bars.empty:
            return bars
        if not include_delisted:
            inst = self.instruments(include_delisted=False)
            if not inst.empty:
                live = set(inst["isin"].astype(str))
                bars = bars[bars["isin"].isin(live)]
        if not adjusted:
            return bars.reset_index(drop=True)
        actions = self.corporate_actions()
        frames = []
        for isin, grp in bars.groupby("isin", sort=False):
            frames.append(
                apply_adjustment(
                    grp.sort_values("timestamp"),
                    actions_for_isin(actions, str(isin)),
                    adjust_dividends=adjust_dividends,
                )
            )
        return pd.concat(frames, ignore_index=True) if frames else bars

    def coverage(self, *, timeframe: str = "1d") -> pd.DataFrame:
        df = self.query(
            """
            SELECT
                b.isin,
                b.exchange,
                b.timeframe,
                any_value(b.symbol) AS symbol,
                min(b.timestamp) AS start_ts,
                max(b.timestamp) AS end_ts,
                count(*) AS bars,
                count(DISTINCT CAST(b.timestamp AS DATE)) AS sessions
            FROM bars b
            WHERE b.timeframe = ?
            GROUP BY 1, 2, 3
            ORDER BY b.isin, b.exchange
            """,
            [str(timeframe).lower()],
        )
        if df.empty:
            return df
        inst = self.instruments(include_delisted=True)
        if not inst.empty:
            df = df.merge(
                inst[["isin", "name", "sector", "industry", "listing_date", "delisting_date"]],
                on="isin",
                how="left",
            )
        holidays = effective_holidays()
        gaps = []
        for _, row in df.iterrows():
            start = pd.Timestamp(row["start_ts"]).date()
            end = pd.Timestamp(row["end_ts"]).date()
            expected = [
                d.date()
                for d in pd.bdate_range(start, end)
                if d.date() not in holidays
            ]
            missing = max(0, len(expected) - int(row["sessions"]))
            gaps.append(missing)
        df["missing_sessions"] = gaps
        return df

    def cross_section(self, as_of, *, timeframe: str = "1d", exchange: Optional[str] = None, adjusted: bool = False) -> pd.DataFrame:
        """One row per ISIN on ``as_of`` (or the last session on/before that date)."""
        day = pd.Timestamp(as_of)
        bars = self.load_bars(
            timeframe=timeframe,
            exchange=exchange,
            end=day,
            adjusted=adjusted,
            include_delisted=True,
        )
        if bars.empty:
            return bars
        bars["timestamp"] = pd.to_datetime(bars["timestamp"])
        bars = bars[bars["timestamp"] <= day]
        idx = bars.groupby("isin")["timestamp"].idxmax()
        return bars.loc[idx].sort_values("isin").reset_index(drop=True)

    def summary(self) -> dict:
        inst = self.instruments(include_delisted=True)
        with self.store.connect() as con:
            n_actions = con.execute("SELECT count(*) FROM corporate_actions").fetchone()[0]
            n_univ = con.execute("SELECT count(*) FROM universes").fetchone()[0]
            n_alias = con.execute("SELECT count(*) FROM symbol_aliases").fetchone()[0]
        bars = 0
        isins = 0
        if self.store.has_bars():
            stats = self.query("SELECT count(*) AS n, count(DISTINCT isin) AS i FROM bars")
            if not stats.empty:
                bars = int(stats.iloc[0]["n"])
                isins = int(stats.iloc[0]["i"])
        delisted = 0
        if not inst.empty and "delisting_date" in inst.columns:
            delisted = int(inst["delisting_date"].notna().sum())
        return {
            "root": str(self.root),
            "instruments": int(len(inst)),
            "delisted": delisted,
            "aliases": int(n_alias),
            "corporate_actions": int(n_actions),
            "universes": int(n_univ),
            "bars": bars,
            "isins_with_bars": isins,
        }
