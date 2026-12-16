"""Editable India charge schedules and broker presets."""
from __future__ import annotations

import copy

import pytest

from quantdesk.costs import india


def _isolate(tmp_path, monkeypatch):
    from quantdesk import config as cfg
    from quantdesk.core import db as db_mod
    from quantdesk.core import settings_repo

    monkeypatch.setattr(cfg, "DB_FILE", str(tmp_path / "charges.db"))
    monkeypatch.setattr(db_mod, "DB_FILE", str(tmp_path / "charges.db"))
    monkeypatch.setattr(db_mod, "_initialised", False)
    monkeypatch.setattr(settings_repo, "_cache", None)
    db_mod.init_db()


def test_defaults_match_the_seeded_reference_totals():
    cfg = india.default_charge_config()
    assert india.validate_charge_config(cfg) == []
    assert india.schedule_for("2026-03-31", cfg) == "pre-2026-04-01"
    assert india.schedule_for("2026-04-01", cfg) == "2026-04-01"
    # Same inputs as the regression table, computed from the seeded config only.
    pre = india.compute_trade_charges(
        "Futures", 65 * 24000, 65 * 24100, preset="zerodha", trade_date="2026-03-31",
    )
    post = india.compute_trade_charges(
        "Futures", 65 * 24000, 65 * 24100, preset="upstox", trade_date="2026-04-01",
    )
    assert pre["stt"] == pytest.approx(0.0002 * 65 * 24100, abs=1e-6)
    assert post["total"] == pytest.approx(932.852911, abs=1e-6)


def test_user_schedule_and_custom_broker_persist(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    cfg = india.default_charge_config()
    born = copy.deepcopy(cfg["schedules"][-1])
    born["id"] = "2027-04-01"
    born["effective_from"] = "2027-04-01"
    born["segments"]["Futures"]["stt_sell"] = "0.001"
    cfg["schedules"].append(born)
    cfg["brokers"]["desk"] = {
        "label": "Desk",
        "dp": "10",
        "segments": {
            "Equity Intraday": {"kind": "flat", "cap": "7", "pct": "0"},
            "Equity Delivery": {"kind": "zero", "cap": "0", "pct": "0"},
            "Futures": {"kind": "cap_pct", "cap": "15", "pct": "0.0001"},
            "Options": {"kind": "zero", "cap": "0", "pct": "0"},
        },
    }
    assert india.save_charge_config(cfg) == []

    from quantdesk.core import settings_repo
    settings_repo._cache = None
    loaded = india.load_charge_config()
    assert loaded["brokers"]["desk"]["label"] == "Desk"
    assert india.schedule_for("2027-06-01") == "2027-04-01"
    assert india.schedule_for("2026-06-01") == "2026-04-01"

    sell = 65 * 24100
    old = india.compute_trade_charges("Futures", 65 * 24000, sell, trade_date="2026-06-01")
    new = india.compute_trade_charges("Futures", 65 * 24000, sell, trade_date="2027-06-01")
    assert old["stt"] == pytest.approx(0.0005 * sell, abs=1e-6)
    assert new["stt"] == pytest.approx(0.001 * sell, abs=1e-6)

    intra = india.compute_trade_charges(
        "Equity Intraday", 100000, 100000, preset="Desk", trade_date="2026-06-01",
    )
    assert intra["brokerage"] == pytest.approx(14.0, abs=1e-9)
    delivery = india.compute_trade_charges(
        "Equity Delivery", 100000, 100000, preset="desk", trade_date="2026-06-01", include_dp=True,
    )
    assert delivery["dp"] == pytest.approx(10.0, abs=1e-9)

    exported = india.export_charge_config_json()
    india.reset_charge_config()
    settings_repo._cache = None
    assert "desk" not in india.load_charge_config()["brokers"]
    assert india.schedule_for("2027-06-01") == "2026-04-01"
    restored, errors = india.import_charge_config_json(exported)
    assert errors == []
    assert restored is not None and "desk" in restored["brokers"]


def test_charge_validation_rejects_bad_rates():
    cfg = india.default_charge_config()
    cfg["schedules"][1]["segments"]["Futures"]["stt_sell"] = "-0.01"
    cfg["schedules"].append(copy.deepcopy(cfg["schedules"][1]))
    errors = india.validate_charge_config(cfg)
    assert any("negative" in e for e in errors)
    assert any("share the effective date" in e for e in errors)
    assert india.save_charge_config(cfg) == errors
