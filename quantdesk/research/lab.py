"""High-level research lab: DNA, events, pattern store, analogs, guardrails."""
from __future__ import annotations

from pathlib import Path
from typing import Optional, Sequence

import pandas as pd

from quantdesk.data.lake.api import DataLake
from quantdesk.research.analogs import scan_analogs, scan_universe_analogs
from quantdesk.research.dna import profile_symbol, profile_universe
from quantdesk.research.events import EventSpec, detect_events, detect_universe_events
from quantdesk.research.features import build_event_dataset
from quantdesk.research.guardrails import (
    promote_patterns,
    scenario_slice,
    tag_events_with_regime,
    validate_patterns,
)
from quantdesk.research.pattern_store import PatternStore


class ResearchLab:
    """Self-sufficient research layer on top of the DuckDB + Parquet lake."""

    def __init__(self, root: Optional[str | Path] = None):
        self.lake = DataLake(root)
        self.patterns = PatternStore(self.lake.root)

    @property
    def root(self) -> Path:
        return self.lake.root

    def load_symbol(
        self,
        symbol: str,
        *,
        timeframe: str = "1d",
        exchange: str = "NSE",
        start=None,
        end=None,
    ) -> pd.DataFrame:
        return self.lake.load_bars(
            symbols=[symbol], timeframe=timeframe, exchange=exchange, start=start, end=end
        )

    def load_universe(self, universe: str, *, timeframe: str = "1d", start=None, end=None) -> pd.DataFrame:
        return self.lake.load_bars(universe=universe, timeframe=timeframe, start=start, end=end)

    def profile(self, bars: pd.DataFrame, *, symbol: str = "", cost_bps: float = 8.0) -> dict:
        return profile_symbol(bars, symbol=symbol, cost_bps=cost_bps)

    def profile_universe_bars(self, bars: pd.DataFrame, *, cost_bps: float = 8.0) -> pd.DataFrame:
        return profile_universe(bars, cost_bps=cost_bps)

    def scan_events(
        self,
        bars: pd.DataFrame,
        spec: Optional[EventSpec] = None,
        *,
        symbol: str = "",
    ) -> pd.DataFrame:
        if bars is None or bars.empty:
            return detect_events(pd.DataFrame(), spec, symbol=symbol)
        if "symbol" in bars.columns and bars["symbol"].nunique() > 1:
            return detect_universe_events(bars, spec)
        return detect_events(bars, spec, symbol=symbol)

    def build_and_store(
        self,
        bars: pd.DataFrame,
        *,
        spec: Optional[EventSpec] = None,
        lookback: int = 20,
        cost_bps: float = 8.0,
        promote: bool = True,
        notes: str = "",
        symbol: str = "",
    ) -> dict:
        spec = spec or EventSpec()
        params = {
            "flash_atr_mult": spec.flash_atr_mult,
            "flash_bars": spec.flash_bars,
            "lookback": lookback,
            "cost_bps": cost_bps,
        }
        run_id = self.patterns.start_run(params, notes=notes)
        events = self.scan_events(bars, spec, symbol=symbol)
        dataset = _dataset_from_bars(bars, events, lookback=lookback)
        if dataset.empty:
            self.patterns.finish_run(run_id, n_events=0, n_promoted=0)
            return {"run_id": run_id, "events": events, "dataset": dataset, "scores": pd.DataFrame(), "stored": 0}
        pieces = []
        if "symbol" in bars.columns and bars["symbol"].nunique() > 1:
            for symbol, grp in dataset.groupby("symbol"):
                src = bars[bars["symbol"] == symbol]
                tagged = tag_events_with_regime(src, grp)
                pieces.append(tagged)
            dataset = pd.concat(pieces, ignore_index=True) if pieces else dataset
        else:
            dataset = tag_events_with_regime(bars, dataset)
        stressed = scenario_slice(dataset, bars if "symbol" not in bars.columns or bars["symbol"].nunique() == 1 else None)
        base = stressed[stressed["scenario"] == "base"] if "scenario" in stressed.columns else dataset
        scores = validate_patterns(base) if promote else pd.DataFrame()
        labelled = promote_patterns(base, scores) if promote else base.assign(promoted=False)
        stored = self.patterns.insert_vectors(run_id, labelled, params=params)
        n_prom = int(labelled["promoted"].sum()) if "promoted" in labelled.columns else 0
        self.patterns.finish_run(run_id, n_events=int(len(labelled)), n_promoted=n_prom)
        return {
            "run_id": run_id,
            "events": events,
            "dataset": labelled,
            "scores": scores,
            "scenarios": stressed,
            "stored": stored,
            "promoted": n_prom,
        }

    def analogs(self, query, *, metric: str = "cosine", k: int = 10, promoted_only: bool = False) -> dict:
        return scan_analogs(query, self.patterns, metric=metric, k=k, promoted_only=promoted_only)

    def universe_analogs(
        self,
        bars: pd.DataFrame,
        *,
        metric: str = "cosine",
        k: int = 5,
        promoted_only: bool = False,
    ) -> pd.DataFrame:
        return scan_universe_analogs(
            bars, self.patterns, metric=metric, k=k, promoted_only=promoted_only
        )


def _dataset_from_bars(bars: pd.DataFrame, events: pd.DataFrame, *, lookback: int) -> pd.DataFrame:
    if events is None or events.empty:
        return pd.DataFrame()
    if "symbol" in bars.columns and bars["symbol"].nunique() > 1:
        frames = []
        for symbol, ev in events.groupby("symbol"):
            src = bars[bars["symbol"] == symbol]
            built = build_event_dataset(src, ev, lookback=lookback)
            if not built.empty:
                frames.append(built)
        return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    return build_event_dataset(bars, events, lookback=lookback)
