"""Regression tests for the v10 audit fixes. Synthetic only. No broker calls."""
from __future__ import annotations

import ast
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _isolate(tmp_path, monkeypatch):
    from quantdesk import config as cfg
    from quantdesk.core import db as db_mod
    from quantdesk.core import settings_repo
    from quantdesk.costs import instruments

    monkeypatch.setattr(cfg, "DB_FILE", str(tmp_path / "v10.db"))
    monkeypatch.setattr(db_mod, "DB_FILE", str(tmp_path / "v10.db"))
    monkeypatch.setattr(db_mod, "_initialised", False)
    monkeypatch.setattr(settings_repo, "_cache", None)
    instruments._compiled_key = None
    instruments._compiled_value = None
    db_mod.init_db()


def test_backtester_widgets_accept_every_saved_trading_rule(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    from quantdesk.costs.trading_rules import (
        OPTIMIZER_TRIALS_MAX,
        OPTIMIZER_TRIALS_MIN,
        WFO_OOS_MAX,
        WFO_OOS_MIN,
        WFO_WINDOWS_MAX,
        WFO_WINDOWS_MIN,
        clip_float,
        clip_int,
        default_trading_rules,
        optimizer_trials,
        save_trading_rules,
        wfo_oos_fraction,
        wfo_windows,
    )
    import quantdesk.ui.pages.backtester as backtester

    assert backtester.OPTIMIZER_TRIALS_MAX == OPTIMIZER_TRIALS_MAX == 5000
    assert backtester.WFO_WINDOWS_MAX == WFO_WINDOWS_MAX == 24
    assert backtester.WFO_OOS_MIN == WFO_OOS_MIN == 0.05
    assert backtester.WFO_OOS_MAX == WFO_OOS_MAX == 0.9

    high = default_trading_rules()
    high["optimizer_n_trials"] = str(OPTIMIZER_TRIALS_MAX)
    high["wfo_n_windows"] = str(WFO_WINDOWS_MAX)
    high["wfo_oos_frac"] = str(WFO_OOS_MAX)
    assert save_trading_rules(high) == []
    assert clip_int(optimizer_trials(), OPTIMIZER_TRIALS_MIN, OPTIMIZER_TRIALS_MAX) == 5000
    assert clip_int(wfo_windows(), WFO_WINDOWS_MIN, WFO_WINDOWS_MAX) == 24
    assert clip_float(wfo_oos_fraction(), WFO_OOS_MIN, WFO_OOS_MAX) == pytest.approx(0.9)

    low = default_trading_rules()
    low["optimizer_n_trials"] = str(OPTIMIZER_TRIALS_MIN)
    low["wfo_n_windows"] = str(WFO_WINDOWS_MIN)
    low["wfo_oos_frac"] = str(WFO_OOS_MIN)
    assert save_trading_rules(low) == []
    assert clip_int(optimizer_trials(), OPTIMIZER_TRIALS_MIN, OPTIMIZER_TRIALS_MAX) == 1
    assert clip_int(wfo_windows(), WFO_WINDOWS_MIN, WFO_WINDOWS_MAX) == 2
    assert clip_float(wfo_oos_fraction(), WFO_OOS_MIN, WFO_OOS_MAX) == pytest.approx(0.05)


def test_saving_instrument_grid_keeps_openalgo_status_off_quant_desk_status(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    from quantdesk.costs import instruments
    from quantdesk.costs.reference import reference_source

    before = reference_source("lot_size", "NIFTY", "2024-11-21", expiry="2025-01-09")
    assert before["status"] == "unverified"
    assert before["openalgo_status"] == "verified"
    checked = reference_source("lot_size", "NIFTY", "2024-04-25")
    assert checked["status"] == "verified"

    rules = instruments.default_instrument_rules()
    assert all(row["verified"] is False for row in rules["rows"])
    assert any(row["openalgo_status"] == "verified" for row in rules["rows"])
    assert instruments.save_instrument_rules(rules) == []

    saved = reference_source("lot_size", "NIFTY", "2024-11-21", expiry="2025-01-09")
    assert saved["status"] == "unverified"
    assert saved["openalgo_status"] == "verified"
    assert saved["checked_against"] == ""
    still = reference_source("lot_size", "NIFTY", "2024-04-25")
    assert still["status"] == "verified"
    assert "NSE/FAOP/61415" in still["checked_against"]

    edited = instruments.load_instrument_rules()
    marked = 0
    for row in edited["rows"]:
        if row["underlying"] == "SENSEX" and row["segment"] == "Options" and row.get("lot_size"):
            row["verified"] = True
            marked += 1
    assert marked
    assert instruments.save_instrument_rules(edited) == []
    sensex = reference_source("lot_size", "SENSEX", "2025-01-07")
    assert sensex["status"] == "verified"
    assert sensex["checked_against"] == "Marked verified in Settings."
    assert sensex["openalgo_status"] == "verified"


def test_legacy_verified_flag_is_kept_as_openalgo_status(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    from quantdesk.costs import instruments
    from quantdesk.costs.reference import reference_source

    legacy = {
        "version": 1,
        "rows": [{
            "underlying": "NIFTY",
            "exchange": "NFO",
            "segment": "Options",
            "effective_from": "2024-11-21",
            "effective_to": "2025-01-23",
            "expiry_from": "2025-01-02",
            "expiry_to": "2025-01-23",
            "lot_size": "75",
            "verified": True,
            "source": "OpenAlgo seed",
            "notes": "legacy row",
        }],
    }
    assert "openalgo_status" not in legacy["rows"][0]
    assert instruments.save_instrument_rules(legacy) == []
    stored = instruments.load_instrument_rules()["rows"][0]
    assert stored["openalgo_status"] == "verified"
    assert stored["verified"] is False
    looked = reference_source("lot_size", "NIFTY", "2024-11-21", expiry="2025-01-09")
    assert looked["status"] == "unverified"
    assert looked["openalgo_status"] == "verified"
    assert looked["value"] == 75


def test_connection_mode_label_does_not_call_a_failed_probe_live():
    from quantdesk.brokers.openalgo import connection_mode_label

    assert connection_mode_label(
        {"analyzer_active": False, "mode": "unknown"}, reachable=True, ping_ok=True,
    ) == "Unknown"
    assert connection_mode_label(
        {"analyzer_active": False, "mode": ""}, reachable=True, ping_ok=True,
    ) == "Unknown"
    assert connection_mode_label(
        {"analyzer_active": False, "mode": "live"}, reachable=True, ping_ok=True,
    ) == "Live"
    assert connection_mode_label(
        {"analyzer_active": True, "mode": "analyze"}, reachable=True, ping_ok=True,
    ) == "Paper"
    assert connection_mode_label({}, reachable=False, ping_ok=False) == "Unreachable"
    assert connection_mode_label(
        {"message": "OpenAlgo HTTP 401"}, reachable=True, ping_ok=False,
    ) == "Error"


def test_config_does_not_load_a_parent_env_or_personal_data_path(tmp_path, monkeypatch):
    config_text = (ROOT / "quantdesk" / "config.py").read_text(encoding="utf-8")
    sidebar = (ROOT / "quantdesk" / "ui" / "components.py").read_text(encoding="utf-8")
    assert "simpleton" not in config_text
    assert "LEGACY_DIR" not in config_text
    assert "load_dotenv(ROOT_DIR" in config_text
    assert "load_dotenv(ROOT_DIR.parent" not in config_text
    assert "d:\\historytester" not in sidebar.lower()
    assert "simpleton" not in sidebar

    parent = tmp_path / "parent"
    repo = parent / "repo"
    repo.mkdir(parents=True)
    (parent / ".env").write_text('QUANTDESK_PARENT_MARKER="from-parent"\n', encoding="utf-8")
    (repo / ".env").write_text('QUANTDESK_REPO_MARKER="from-repo"\n', encoding="utf-8")
    monkeypatch.delenv("QUANTDESK_PARENT_MARKER", raising=False)
    monkeypatch.delenv("QUANTDESK_REPO_MARKER", raising=False)
    from dotenv import load_dotenv
    import os
    load_dotenv(repo / ".env")
    assert "QUANTDESK_PARENT_MARKER" not in os.environ
    assert os.environ["QUANTDESK_REPO_MARKER"] == "from-repo"
    os.environ.pop("QUANTDESK_REPO_MARKER", None)


def test_data_path_has_no_inplace_true():
    paths = [
        ROOT / "quantdesk" / "brokers" / "downloader.py",
        ROOT / "quantdesk" / "data" / "master_list.py",
        ROOT / "quantdesk" / "data" / "loader.py",
        ROOT / "quantdesk" / "backtest" / "worker.py",
    ]
    for path in paths:
        text = path.read_text(encoding="utf-8")
        assert "inplace=True" not in text
        assert "inplace = True" not in text
        ast.parse(text)


def test_drop_duplicates_assignment_keeps_last_row():
    import pandas as pd
    frame = pd.DataFrame({"Timestamp": ["a", "a", "b"], "Close": [1, 2, 3]})
    frame = frame.drop_duplicates(subset=["Timestamp"], keep="last")
    frame = frame.sort_values("Timestamp")
    assert frame["Close"].tolist() == [2, 3]


def test_wheel_includes_holiday_file_and_chart_bundle(tmp_path):
    import tomllib
    meta = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    patterns = meta["tool"]["setuptools"]["package-data"]["quantdesk"]
    assert "data/*.csv" in patterns
    assert any("openalgo-charts" in item for item in patterns)

    completed = subprocess.run(
        [
            sys.executable, "-m", "pip", "wheel",
            "--no-deps", "--no-build-isolation",
            "-w", str(tmp_path), str(ROOT),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr[-2000:]
    wheels = list(tmp_path.glob("*.whl"))
    assert len(wheels) == 1
    with zipfile.ZipFile(wheels[0]) as archive:
        names = archive.namelist()
    assert any(name.endswith("quantdesk/data/nse_holidays.csv") for name in names)
    assert any(name.endswith("openalgo-charts.standalone.js") for name in names)
    assert any(name.endswith("openalgo-charts/LICENSE") for name in names)
