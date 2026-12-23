"""Research intelligence on the DuckDB + Parquet data lake.

Market DNA profiling, flash-trend / event forensics, a persistent vector
pattern store, analog forecasting, and anti-overfitting guardrails.
Backend modules here never import Streamlit.
"""
from quantdesk.research.analogs import scan_analogs, scan_universe_analogs
from quantdesk.research.dna import profile_symbol, profile_universe, recommend_strategies
from quantdesk.research.events import detect_events
from quantdesk.research.features import FEATURE_NAMES, extract_pre_event_vector
from quantdesk.research.guardrails import promote_patterns, regime_label, validate_patterns
from quantdesk.research.lab import ResearchLab
from quantdesk.research.pattern_store import PatternStore

__all__ = [
    "FEATURE_NAMES",
    "PatternStore",
    "ResearchLab",
    "detect_events",
    "extract_pre_event_vector",
    "profile_symbol",
    "profile_universe",
    "promote_patterns",
    "recommend_strategies",
    "regime_label",
    "scan_analogs",
    "scan_universe_analogs",
    "validate_patterns",
]
