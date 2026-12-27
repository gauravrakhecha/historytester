"""Regression tests for the remaining ML Finder and Backtest Results UI bugs."""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pytest


def _canned_ml_result():
    return {
        "error": None,
        "warning": None,
        "baseline_win_rate": 55.0,
        "baseline_win_rate_oos": 52.0,
        "n_train": 70,
        "n_test": 30,
        "validation": "Time-ordered holdout (70/30)",
        "importance": pd.DataFrame({"Feature": ["Entry_EMA_fast"], "Importance": [0.42]}),
        "rules": [{
            "rule": "EMA_fast > 0.5",
            "prob": 68.0,
            "wilson_lb": 60.0,
            "samples": 25,
            "train_prob": 71.0,
            "q_value": 0.012,
        }],
        "candidate_rules": [{
            "rule": "Close > 100",
            "prob": 51.0,
            "samples": 12,
            "train_prob": 66.0,
            "reason": "not significant after multiple-testing (FDR) correction",
        }],
        "tree_text": "|--- EMA_fast <= 0.50\n|   |--- class: 0\n",
    }


@pytest.fixture()
def tmp_db(tmp_path, monkeypatch):
    from quantdesk.core import db

    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "t.db"))
    monkeypatch.setattr(db, "_initialised", False)
    db.init_db()
    return db


def _ml_finder_app(db_path, default_folder):
    return (
        "from quantdesk.core import db\n"
        f"db.DB_FILE = {str(db_path)!r}\n"
        "db._initialised = False\n"
        "db.init_db()\n"
        "import streamlit as st\n"
        "from types import SimpleNamespace\n"
        "from quantdesk.ui.pages import ml_finder\n"
        "st.session_state.setdefault('custom_strategy_code', 'def next(self):\\n    pass\\n')\n"
        "st.session_state.setdefault('indicators', ["
        "{'name': 'EMA_fast', 'type': 'EMA', 'source': 'Close', 'params': {'period': 10}}])\n"
        f"ml_finder.render(SimpleNamespace(default_parquet_dir={str(default_folder)!r}))\n"
    )


def _results_app(db_path):
    return (
        "from quantdesk.core import db\n"
        f"db.DB_FILE = {str(db_path)!r}\n"
        "db._initialised = False\n"
        "db.init_db()\n"
        "from types import SimpleNamespace\n"
        "from quantdesk.ui.pages import results\n"
        "results.render(SimpleNamespace())\n"
    )


def _seed_download(db, path):
    db.log_download("test", "RELIANCE", "k", "5Minute", "2026-01-01", "2026-01-31", str(path))


def test_ml_finder_persists_mining_results_across_widget_rerun(tmp_db, tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest
    from quantdesk.ui.pages import ml_finder

    data_file = tmp_path / "RELIANCE_5Minute.csv"
    data_file.write_text("Timestamp,Open,High,Low,Close,Volume\n2026-01-01,1,1,1,1,1\n")
    _seed_download(tmp_db, data_file)

    trades = pd.DataFrame({"ReturnPct": [0.01, -0.02, 0.03], "Entry_EMA_fast": [0.1, 0.2, 0.3]})
    monkeypatch.setattr(ml_finder.batch_mod, "extract_trades", lambda *a, **k: [trades])
    monkeypatch.setattr(ml_finder, "mine_patterns", lambda *a, **k: _canned_ml_result())

    at = AppTest.from_string(
        _ml_finder_app(tmp_path / "t.db", tmp_path),
        default_timeout=60,
    )
    at.run()
    assert not at.exception, at.exception
    mine = [b for b in at.button if "Mine Strategy for AI Patterns" in b.label]
    assert mine, [b.label for b in at.button]
    mine[0].click().run()
    assert not at.exception, at.exception

    stored = at.session_state["ml_finder_last_result"]
    assert stored["n_trades"] == 3
    assert stored["result"]["rules"][0]["rule"] == "EMA_fast > 0.5"
    metrics_before = [m.value for m in at.metric]
    assert any("55.0%" in str(v) for v in metrics_before)
    successes = " ".join(s.value for s in at.success)
    assert "EMA_fast > 0.5" in successes
    infos = " ".join(i.value for i in at.info)
    assert "Close > 100" in infos
    codes = " ".join(c.value for c in at.code)
    assert "EMA_fast" in codes
    assert len(at.get("plotly_chart")) >= 1

    # Changing a widget reruns the script; results must still be on screen.
    at.number_input[0].set_value(25).run()
    assert not at.exception, at.exception
    metrics_after = [m.value for m in at.metric]
    assert any("55.0%" in str(v) for v in metrics_after)
    successes_after = " ".join(s.value for s in at.success)
    assert "EMA_fast > 0.5" in successes_after
    infos_after = " ".join(i.value for i in at.info)
    assert "Close > 100" in infos_after
    codes_after = " ".join(c.value for c in at.code)
    assert "EMA_fast" in codes_after
    assert at.session_state["ml_finder_last_result"]["result"]["tree_text"]


def test_ml_finder_missing_bulk_folder_shows_error(tmp_db, tmp_path):
    from streamlit.testing.v1 import AppTest

    data_file = tmp_path / "RELIANCE_5Minute.csv"
    data_file.write_text("Timestamp,Open,High,Low,Close,Volume\n2026-01-01,1,1,1,1,1\n")
    _seed_download(tmp_db, data_file)
    missing = tmp_path / "no_such_bulk_folder"

    at = AppTest.from_string(
        _ml_finder_app(tmp_path / "t.db", missing),
        default_timeout=60,
    )
    at.run()
    assert not at.exception, at.exception
    at.radio[0].set_value("Bulk Folder Aggregation").run()
    assert not at.exception, at.exception
    errors = " ".join(e.value for e in at.error)
    warnings = " ".join(w.value for w in at.warning)
    assert "does not exist" in errors or "does not exist" in warnings, (errors, warnings)
    assert str(missing) in errors or str(missing) in warnings


def test_delete_confirmation_checkbox_is_scoped_to_run_id(tmp_db, tmp_path):
    from streamlit.testing.v1 import AppTest

    fs = json.dumps({"Initial Capital [\u20b9]": 100000.0})
    tmp_db.insert_backtest({
        "strategy_name": "alpha", "symbol": "RELIANCE", "timeframe": "5Minute",
        "return_pct": 1.0, "net_return_pct": 0.9, "total_charges": 100.0, "full_stats": fs,
    })
    tmp_db.insert_backtest({
        "strategy_name": "beta", "symbol": "INFY", "timeframe": "5Minute",
        "return_pct": 2.0, "net_return_pct": 1.8, "total_charges": 200.0, "full_stats": fs,
    })
    at = AppTest.from_string(_results_app(tmp_path / "t.db"), default_timeout=60)
    at.run()
    assert not at.exception, at.exception

    opts = list(at.selectbox[0].options)
    alpha_i = next(i for i, o in enumerate(opts) if "alpha" in o)
    beta_i = next(i for i, o in enumerate(opts) if "beta" in o)

    at.selectbox[0].set_value(alpha_i).run()
    confirm = [c for c in at.checkbox if "permanently delete" in c.label]
    assert confirm, [c.label for c in at.checkbox]
    assert confirm[0].key.startswith("confirm_delete_run_")
    alpha_key = confirm[0].key
    confirm[0].check().run()
    assert [c for c in at.checkbox if c.key == alpha_key][0].value is True

    at.selectbox[0].set_value(beta_i).run()
    assert not at.exception, at.exception
    confirm_beta = [c for c in at.checkbox if "permanently delete" in c.label]
    assert confirm_beta
    assert confirm_beta[0].key.startswith("confirm_delete_run_")
    assert confirm_beta[0].key != alpha_key
    assert confirm_beta[0].value is False


def test_legacy_gross_reconstructs_when_gap_exceeds_old_threshold():
    from quantdesk.ui.pages.results import reconcile_gross_net

    # Coarsely rounded legacy return_pct: |gross - net| = 0.043 > 0.005, still stored net.
    g, n = reconcile_gross_net(-3.3, -3.257406, 525.25, 100000)
    assert n == pytest.approx(-3.257406)
    assert g == pytest.approx(-3.257406 + 0.52525)

    # New rows already store gross and must stay on that stored gross.
    g2, _ = reconcile_gross_net(-2.732, -3.257406, 525.25, 100000)
    assert g2 == pytest.approx(-2.732)

    # Small-charge new run: stored gross is closer to reconstructed gross than to net.
    g3, n3 = reconcile_gross_net(-0.500, -0.504, 4.0, 100000)
    assert n3 == pytest.approx(-0.504)
    assert g3 == pytest.approx(-0.500)


def test_comparison_table_stringify_avoids_arrow_mixed_types():
    from quantdesk.ui.pages.results import comparison_table_for_display

    comp = pd.DataFrame({
        "strategy_name": ["legacy", "new"],
        "symbol": ["RELIANCE", "INFY"],
        "timeframe": ["5Minute", "15Minute"],
        "return_pct": [-2.732, -0.5],
        "net_return_pct": [-3.257, -0.6],
        "num_trades": [10, 12],
        "quality_score": [80.0, None],
    }, index=pd.Index([1, 2], name="id"))
    metric_cols = ["strategy_name", "symbol", "timeframe", "return_pct", "net_return_pct",
                   "num_trades", "quality_score"]

    raw = comp[metric_cols].T
    with pytest.raises(Exception):
        pa.Table.from_pandas(raw)

    view = comparison_table_for_display(comp, metric_cols)
    table = pa.Table.from_pandas(view)
    assert table.num_rows == len(metric_cols)
    assert all(pa.types.is_string(table.schema.field(name).type) or
               pa.types.is_large_string(table.schema.field(name).type)
               for name in table.schema.names if name != "__index_level_0__")
    assert view.loc["strategy_name", 1] == "legacy"
    assert view.loc["quality_score", 2] == ""
