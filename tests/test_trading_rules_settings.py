"""Settings-backed instrument rows, charge slabs and trading rules. Synthetic only."""
from __future__ import annotations

import json
from datetime import date

import pandas as pd
import pytest

from quantdesk.backtest.options_premium import (
    ExitSpec,
    build_premium_paths,
    charges_segment,
    default_options_config,
    make_signals,
    run_options_backtest,
)
from quantdesk.costs import india, instruments
from quantdesk.costs.reference import expiry_weekday, lot_size, strike_step
from quantdesk.costs.trading_rules import (
    live_risk_defaults,
    load_trading_rules,
    reset_trading_rules,
    robustness_thresholds,
    save_trading_rules,
)
from quantdesk.core import settings_io
from quantdesk.data.option_premiums import PremiumStore
from quantdesk.live.risk_guard import LiveRiskConfig


def _isolate(tmp_path, monkeypatch):
    from quantdesk import config as cfg
    from quantdesk.core import db as db_mod
    from quantdesk.core import settings_repo

    monkeypatch.setattr(cfg, "DB_FILE", str(tmp_path / "rules.db"))
    monkeypatch.setattr(db_mod, "DB_FILE", str(tmp_path / "rules.db"))
    monkeypatch.setattr(db_mod, "_initialised", False)
    monkeypatch.setattr(settings_repo, "_cache", None)
    instruments._compiled_key = None
    instruments._compiled_value = None
    db_mod.init_db()


def _minutes(day: str, start: str, count: int, price: float) -> pd.DataFrame:
    idx = pd.date_range(f"{day} {start}", periods=count, freq="min")
    return pd.DataFrame(
        {"open": price, "high": price + 1, "low": price - 1, "close": price, "volume": 1},
        index=idx,
    )


def test_defaults_keep_reference_lookups_and_nse_totals():
    cfg = india.default_charge_config()
    assert india.validate_charge_config(cfg) == []
    assert cfg["schedules"][0]["id"] == "pre-2026-04-01"
    assert cfg["schedules"][1]["id"] == "2026-04-01"
    assert cfg["schedules"][-1]["id"] == "2026-04-01"
    assert india.schedule_for("2026-03-31", cfg) == "pre-2026-04-01"
    assert india.schedule_for("2026-04-01", cfg) == "2026-04-01"
    assert india.bse_option_schedule_for("2025-06-02", cfg) == ""
    assert india.bse_option_schedule_for("2024-06-01", cfg) == "bse-opt-2024-05-13"
    assert lot_size("NIFTY", "2024-04-25") == 50
    assert lot_size("NIFTY", "2024-05-02") == 25
    assert expiry_weekday("NIFTY", "2025-09-02") == "Tuesday"
    assert strike_step("FINNIFTY", "2022-10-19") == 50
    assert charges_segment("SENSEX") == "SENSEX"
    assert charges_segment("NIFTY") == "Options"
    early = india.compute_trade_charges("Options", 1000, 1000, trade_date="2023-12-01")
    late = india.compute_trade_charges("Options", 1000, 1000, trade_date="2026-03-31")
    assert early["total"] == pytest.approx(late["total"], abs=1e-9)
    assert early["exchange"] == pytest.approx(late["exchange"], abs=1e-9)


def test_bse_slabs_apply_before_oct_2024_and_leave_later_dates():
    qty, buy_px, sell_px = 75, 120, 150
    buy, sell = qty * buy_px, qty * sell_px
    flat = india.compute_trade_charges("SENSEX", buy, sell, trade_date="2023-12-01")
    assert flat["exchange"] == pytest.approx(0.00005 * (buy + sell), abs=1e-9)
    slab = india.compute_trade_charges(
        "SENSEX", buy, sell, trade_date="2023-12-01",
        monthly_turnover=30_000_001, nearest_expiry=True,
    )
    assert slab["exchange"] == pytest.approx(0.000375 * (buy + sell), abs=1e-9)
    assert india.compute_trade_charges(
        "BANKEX", buy, sell, trade_date="2023-12-01",
    )["exchange"] == pytest.approx(flat["exchange"], abs=1e-9)
    mid = india.compute_trade_charges("BSE Options", buy, sell, trade_date="2024-06-01")
    assert mid["exchange"] == pytest.approx(0.000495 * (buy + sell), abs=1e-9)
    assert india.compute_trade_charges(
        "SENSEX", buy, sell, trade_date="2022-01-03",
    )["exchange"] == pytest.approx(0.0, abs=1e-9)
    later = india.compute_trade_charges("SENSEX", buy, sell, trade_date="2025-06-02")
    assert later["exchange"] == pytest.approx(0.000325 * (buy + sell), abs=1e-9)
    assert later["total"] == pytest.approx(66.50977, abs=1e-6)
    nse = india.compute_trade_charges("Options", 65 * 100, 65 * 120, preset="upstox", trade_date="2026-04-01")
    assert nse["total"] == pytest.approx(65.1072062, abs=1e-6)


def test_charge_validation_restore_and_csv_round_trip(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    cfg = india.default_charge_config()
    cfg["bse_option_schedules"][2]["options_exch"] = "-1"
    assert any("negative" in err for err in india.validate_charge_config(cfg))
    cfg = india.default_charge_config()
    cfg["bse_option_schedules"][2]["options_exch"] = "0.0009"
    assert india.save_charge_config(cfg) == []
    edited = india.compute_trade_charges("SENSEX", 1000, 1000, trade_date="2023-12-15")
    assert edited["exchange"] == pytest.approx(1.8, abs=1e-9)
    untouched = india.compute_trade_charges("Options", 1000, 1000, trade_date="2023-12-15")
    baseline = india.compute_trade_charges("Options", 1000, 1000, trade_date="2026-03-31")
    assert untouched["total"] == pytest.approx(baseline["total"], abs=1e-9)
    csv_text = india.export_charge_schedules_csv()
    assert "pre-2026-04-01" in csv_text and "BSE Options" in csv_text
    history = india.export_bse_history_csv()
    assert "bse-opt-2023-11-01" in history and "30000000" in history
    india.reset_charge_config()
    from quantdesk.core import settings_repo
    settings_repo._cache = None
    assert india.bse_option_schedule_for("2023-12-15") == "bse-opt-2023-11-01"
    restored = india.compute_trade_charges("SENSEX", 1000, 1000, trade_date="2023-12-15")
    assert restored["exchange"] == pytest.approx(0.1, abs=1e-9)


def test_instrument_rules_round_trip_and_new_underlying(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    rules = instruments.default_instrument_rules()
    assert instruments.validate_instrument_rules(rules) == []
    assert instruments.save_instrument_rules(rules) == []
    assert lot_size("NIFTY", "2024-04-25") == 50
    assert lot_size("SENSEX", "2025-01-07") == 20
    assert expiry_weekday("BANKNIFTY", "2024-11-14") is None
    assert strike_step("NIFTY", "2024-06-01") == 50
    assert charges_segment("BANKEX") == "BANKEX"

    saved = instruments.load_instrument_rules()
    for row in saved["rows"]:
        if row["underlying"] == "NIFTY" and row["segment"] == "Options" and row["lot_size"]:
            row["lot_size"] = "17"
            row["square_off"] = "10:00"
    assert instruments.save_instrument_rules(saved) == []
    assert lot_size("NIFTY", "2024-06-06") == 17
    assert instruments.square_off_minute("NIFTY", "2024-06-06") == 10 * 60
    assert lot_size("BANKNIFTY", "2024-06-06") != 17

    rules = instruments.load_instrument_rules()
    rules["rows"].append({
        "underlying": "MIDCPNIFTY",
        "exchange": "NFO",
        "segment": "Options",
        "effective_from": "2024-01-01",
        "effective_to": "",
        "expiry_from": "",
        "expiry_to": "",
        "lot_size": "50",
        "weekly_expiry": "MON",
        "monthly_expiry": "MON",
        "strike_step": "25",
        "tick_size": "0.05",
        "freeze_qty": "1200",
        "session_open": "09:15",
        "session_close": "15:30",
        "square_off": "15:10",
        "charge_segment": "Options",
        "verified": False,
        "source": "user",
        "notes": "added without a code change",
    })
    assert instruments.save_instrument_rules(rules) == []
    assert "MIDCPNIFTY" in instruments.listed_underlyings()
    assert lot_size("MIDCPNIFTY", "2024-06-06") == 50
    assert expiry_weekday("MIDCPNIFTY", "2024-06-06") == "Monday"
    assert strike_step("MIDCPNIFTY", "2024-06-06") == 25
    assert instruments.freeze_qty("MIDCPNIFTY", "2024-06-06") == 1200
    assert instruments.square_off_minute("MIDCPNIFTY", "2024-06-06") == 15 * 60 + 10
    assert charges_segment("MIDCPNIFTY") == "Options"

    bad = {"version": 1, "rows": [{"underlying": "nope space", "segment": "Options", "effective_from": "yesterday"}]}
    assert instruments.validate_instrument_rules(bad)
    csv_text = instruments.export_instrument_csv()
    instruments.reset_instrument_rules()
    assert lot_size("NIFTY", "2024-06-06") != 17
    imported, errors = instruments.import_instrument_csv(csv_text)
    assert errors == []
    assert imported is not None
    assert lot_size("MIDCPNIFTY", "2024-08-01") == 50


def test_options_engine_uses_an_edited_lot_and_square_off(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    saved = instruments.default_instrument_rules()
    for row in saved["rows"]:
        if row["underlying"] == "NIFTY" and row["segment"] == "Options" and row["lot_size"]:
            row["lot_size"] = "17"
            row["square_off"] = "09:30"
    assert instruments.save_instrument_rules(saved) == []
    under = _minutes("2024-06-06", "09:15", 40, 22120.0)
    store = PremiumStore(tmp_path)
    frame = _minutes("2024-06-06", "09:15", 40, 12.0).reset_index()
    frame = frame.rename(columns={frame.columns[0]: "time"})
    store.write_contract("NIFTY", date(2024, 6, 6), 22100, "CE", frame)
    early = run_options_backtest(
        "NIFTY", under, make_signals(["2024-06-06 09:20"], [1]), store,
        ExitSpec(time_bars=3), min_days=0, strike="ATM",
    )
    assert len(early.trades) == 1
    assert int(early.trades.iloc[0]["lot"]) == 17
    late = build_premium_paths(
        "NIFTY", under, make_signals(["2024-06-06 09:40"], [1]), store,
        min_days=0, strike="ATM",
    )
    assert late.entries.empty
    assert late.skipped.get("after_flat", 0) >= 1


def test_trading_rules_validation_restore_and_readers(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    cfg = load_trading_rules()
    assert cfg["square_off"] == "15:15"
    assert cfg["options_min_days"] == "1"
    cfg["options_min_days"] = "4"
    cfg["options_default_strike"] = "ITM1"
    cfg["live_daily_loss_limit"] = "2500"
    cfg["robustness"]["min_trades"] = "12"
    cfg["extra_holidays"] = ["2024-06-06"]
    cfg["quality_block"] = "90"
    cfg["quality_warn"] = "70"
    assert any("quality_block" in err for err in save_trading_rules(cfg))
    cfg["quality_warn"] = "95"
    assert save_trading_rules(cfg) == []
    fresh = default_options_config()
    assert fresh["min_days"] == 4
    assert fresh["strike"] == "ITM1"
    assert LiveRiskConfig().daily_loss_limit == pytest.approx(2500.0)
    assert live_risk_defaults()["daily_loss_limit"] == pytest.approx(2500.0)
    assert robustness_thresholds()["min_trades"] == 12
    from quantdesk.data.quality import effective_holidays, load_nse_holidays
    assert date(2024, 6, 6) in effective_holidays()
    assert date(2024, 6, 6) not in load_nse_holidays()
    reset_trading_rules()
    from quantdesk.core import settings_repo
    settings_repo._cache = None
    assert default_options_config()["min_days"] == 1
    assert LiveRiskConfig().daily_loss_limit == pytest.approx(5000.0)
    bad = load_trading_rules()
    bad["square_off"] = "25:99"
    assert save_trading_rules(bad)


def test_import_export_skips_secrets(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    from quantdesk.core import settings_repo
    settings_repo.save({"upstox_api_key": "should-stay", "initial_capital": "100000"})
    settings_repo._cache = None
    exported = settings_io.export_all_settings()
    assert "upstox_api_key" not in exported["settings"]
    assert "openalgo" not in json.dumps(exported).lower() or "openalgo" in json.dumps(exported["instruments"]).lower()
    blob = json.dumps(exported)
    assert "should-stay" not in blob
    payload = json.loads(blob)
    payload["settings"]["upstox_api_key"] = "injected"
    payload["settings"]["initial_capital"] = "250000"
    payload["trading_rules"]["square_off"] = "15:10"
    data, notes = settings_io.import_all_settings(payload)
    assert data is not None
    assert notes and "upstox_api_key" in notes[0]
    settings_repo._cache = None
    assert settings_repo.get("upstox_api_key") == "should-stay"
    assert settings_repo.get("initial_capital") == "250000"
    assert load_trading_rules()["square_off"] == "15:10"
    rejected, errors = settings_io.import_all_settings({"trading_rules": {"square_off": "nope"}})
    assert rejected is None
    assert errors
