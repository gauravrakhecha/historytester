"""Flash-trend events, zero-lookahead vectors, DuckDB pattern store, analogs, guardrails."""
from __future__ import annotations

import numpy as np
import pandas as pd

from quantdesk.research.analogs import scan_analogs
from quantdesk.research.events import EventSpec, detect_events
from quantdesk.research.features import (
    FEATURE_NAMES,
    attach_forward_outcomes,
    build_event_dataset,
    extract_pre_event_vector,
)
from quantdesk.research.guardrails import (
    apply_scenario_stress,
    promote_patterns,
    purged_walk_forward_scores,
    regime_label,
    validate_patterns,
)
from quantdesk.research.lab import ResearchLab
from quantdesk.research.pattern_store import PatternStore


def _base_series(n=180, seed=3):
    rng = np.random.default_rng(seed)
    close = 100 + np.cumsum(rng.normal(0, 0.3, n))
    idx = pd.bdate_range("2023-01-02", periods=n)
    return pd.DataFrame(
        {
            "open": close,
            "high": close + 0.4,
            "low": close - 0.4,
            "close": close,
            "volume": np.full(n, 1000.0),
        },
        index=idx,
    )


def _with_flash(frame: pd.DataFrame, at: int = 120, jump: float = 12.0) -> pd.DataFrame:
    out = frame.copy()
    out.iloc[at:, out.columns.get_loc("close")] = out["close"].iloc[at:] + jump
    out.iloc[at:, out.columns.get_loc("open")] = out["open"].iloc[at:] + jump
    out.iloc[at:, out.columns.get_loc("high")] = out["high"].iloc[at:] + jump
    out.iloc[at:, out.columns.get_loc("low")] = out["low"].iloc[at:] + jump
    out.iloc[at, out.columns.get_loc("high")] = out["close"].iloc[at] + 0.5
    return out


def test_flash_trend_detector_finds_atr_multiple_move():
    frame = _with_flash(_base_series(), at=120, jump=15.0)
    events = detect_events(frame, EventSpec(flash_atr_mult=2.0, flash_bars=5), symbol="TEST")
    assert not events.empty
    flash = events[events["event_type"] == "flash_trend"]
    assert not flash.empty
    assert set(flash["direction"]).issubset({-1, 1})


def test_pre_event_vector_is_strictly_zero_lookahead():
    frame = _with_flash(_base_series(), at=120, jump=15.0)
    event_index = 120
    before = extract_pre_event_vector(frame, event_index, lookback=20)
    tampered = frame.copy()
    tampered.iloc[event_index, tampered.columns.get_loc("close")] = 10_000.0
    tampered.iloc[event_index, tampered.columns.get_loc("high")] = 10_050.0
    tampered.iloc[event_index, tampered.columns.get_loc("volume")] = 9_999_999.0
    tampered.iloc[event_index + 1 :, tampered.columns.get_loc("close")] = 20_000.0
    after = extract_pre_event_vector(tampered, event_index, lookback=20)
    for name in FEATURE_NAMES:
        left, right = before[name], after[name]
        if pd.isna(left) and pd.isna(right):
            continue
        assert left == right, name
    assert pd.Timestamp(before["asof_time"]) == frame.index[event_index - 1]


def test_forward_outcomes_use_bars_after_the_event():
    frame = _base_series()
    out = attach_forward_outcomes(frame, 50, 1)
    assert "fwd_ret_5" in out and "fwd_ret_60" in out
    assert "mfe" in out and "mae" in out


def test_pattern_store_persists_vectors_in_duckdb(tmp_path):
    frame = _with_flash(_base_series(n=220), at=140, jump=18.0)
    lab = ResearchLab(tmp_path / "datalake")
    result = lab.build_and_store(frame, spec=EventSpec(flash_atr_mult=2.0, flash_bars=5), lookback=20)
    assert result["stored"] >= 1
    store = PatternStore(tmp_path / "datalake")
    loaded = store.vectors()
    assert len(loaded) == result["stored"]
    assert (tmp_path / "datalake" / "lake.duckdb").exists()
    runs = store.runs()
    assert len(runs) == 1
    summary = store.summary()
    assert summary["vectors"] == result["stored"]


def test_cosine_analog_scan_returns_the_stored_twin(tmp_path):
    frame = _with_flash(_base_series(n=220), at=140, jump=18.0)
    lab = ResearchLab(tmp_path / "datalake")
    result = lab.build_and_store(frame, spec=EventSpec(flash_atr_mult=2.0, flash_bars=5), lookback=20, promote=False)
    dataset = result["dataset"]
    assert not dataset.empty
    query = {name: dataset.iloc[0][name] for name in FEATURE_NAMES}
    found = scan_analogs(query, lab.patterns, metric="cosine", k=3, promoted_only=False)
    assert not found["analogs"].empty
    assert found["analogs"].iloc[0]["similarity"] > 0.99
    assert found["forecast"]["n"] >= 1
    euclid = scan_analogs(query, lab.patterns, metric="euclidean", k=3, promoted_only=False)
    assert euclid["analogs"].iloc[0]["distance"] < 1e-6


def test_purged_wfo_fdr_and_regime_guardrails():
    frame = _with_flash(_base_series(n=260), at=80, jump=10.0)
    frame = _with_flash(frame, at=160, jump=-12.0)
    events = detect_events(frame, EventSpec(flash_atr_mult=1.8, flash_bars=5), symbol="TEST")
    dataset = build_event_dataset(frame, events, lookback=20)
    assert not dataset.empty
    labels = regime_label(frame)
    assert set(labels.unique()).issubset({"Bull-LowVol", "Bull-HighVol", "Bear/Crash", "Sideways-Chop"})
    dataset = dataset.copy()
    dataset["regime"] = "Sideways-Chop"
    wfo = purged_walk_forward_scores(dataset, n_windows=3, purge=5, embargo=2)
    assert "folds" in wfo
    scores = validate_patterns(dataset, min_samples=3, fdr_alpha=0.2, dsr_min=0.0)
    assert "promoted" in scores.columns
    assert "fdr_q" in scores.columns
    assert "dsr" in scores.columns
    labelled = promote_patterns(dataset, scores)
    assert "promoted" in labelled.columns
    stressed = apply_scenario_stress(dataset, scenario="slippage_stress", slippage_bps=10)
    assert (stressed["fwd_ret_15"].fillna(0) <= dataset["fwd_ret_15"].fillna(0) + 1e-12).all()
    gapped = apply_scenario_stress(dataset, scenario="gap_stress", gap_atr_frac=0.5, atr_pct=0.01)
    assert "scenario" in gapped.columns


def test_research_backend_has_no_streamlit():
    from pathlib import Path
    import quantdesk.research.pattern_store as store
    import quantdesk.research.features as feats
    import quantdesk.backtest.underlying_fo as ufo

    for mod in (store, feats, ufo):
        src = Path(mod.__file__).read_text(encoding="utf-8")
        assert "import streamlit" not in src
