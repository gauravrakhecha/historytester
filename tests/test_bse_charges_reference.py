"""BSE SENSEX/BANKEX charge selection and the dated index reference tables."""
from __future__ import annotations

import json

import pytest

from quantdesk.costs import india
from quantdesk.costs.reference import expiry_weekday, lot_size, reference_source, strike_step


_QTY = 75
_BUY = _QTY * 120
_SELL = _QTY * 150


def _isolate(tmp_path, monkeypatch):
    from quantdesk import config as cfg
    from quantdesk.core import db as db_mod
    from quantdesk.core import settings_repo

    monkeypatch.setattr(cfg, "DB_FILE", str(tmp_path / "charges.db"))
    monkeypatch.setattr(db_mod, "DB_FILE", str(tmp_path / "charges.db"))
    monkeypatch.setattr(db_mod, "_initialised", False)
    monkeypatch.setattr(settings_repo, "_cache", None)
    db_mod.init_db()


def test_bse_option_rates_differ_from_nse_and_nse_totals_stay():
    cfg = india.default_charge_config()
    assert india.validate_charge_config(cfg) == []
    pre = cfg["schedules"][0]["segments"]
    post = cfg["schedules"][1]["segments"]
    assert pre["BSE Options"]["exch"] == "0.000325"
    assert pre["BSE Futures"]["exch"] == "0"
    assert pre["Options"]["exch"] == "0.0003553"
    assert pre["Futures"]["exch"] == "0.0000183"
    assert post["BSE Options"]["stt_sell"] == "0.0015"
    assert post["BSE Options"]["exch"] == "0.000325"
    assert india.schedule_for("2026-03-31", cfg) == "pre-2026-04-01"
    assert india.schedule_for("2026-04-01", cfg) == "2026-04-01"

    sensex = india.compute_trade_charges(
        "SENSEX", _BUY, _SELL, preset="zerodha", trade_date="2025-06-02",
    )
    bankex = india.compute_trade_charges(
        "BANKEX", _BUY, _SELL, preset="zerodha", trade_date="2025-06-02",
    )
    nse = india.compute_trade_charges(
        "Options", _BUY, _SELL, preset="zerodha", trade_date="2025-06-02",
    )
    assert sensex == bankex
    assert sensex["brokerage"] == pytest.approx(40.0)
    assert sensex["stt"] == pytest.approx(0.001 * _SELL)
    assert sensex["stamp_duty"] == pytest.approx(0.00003 * _BUY)
    assert sensex["exchange"] == pytest.approx(0.000325 * (_BUY + _SELL))
    assert sensex["sebi"] == pytest.approx(0.000001 * (_BUY + _SELL))
    assert sensex["gst"] == pytest.approx(0.18 * (sensex["brokerage"] + sensex["exchange"] + sensex["sebi"]))
    assert sensex["total"] == pytest.approx(66.50977, abs=1e-6)
    # Same round trip OpenAlgo prices at ₹67.2337885 on NSE. Do not move this number.
    assert nse["total"] == pytest.approx(67.2337885, abs=1e-6)
    assert nse["exchange"] > sensex["exchange"]

    later = india.compute_trade_charges(
        "BSE Options", _BUY, _SELL, preset="zerodha", trade_date="2026-05-04",
    )
    later_nse = india.compute_trade_charges(
        "Options", _BUY, _SELL, preset="zerodha", trade_date="2026-05-04",
    )
    assert later["stt"] == pytest.approx(0.0015 * _SELL)
    assert later["exchange"] == sensex["exchange"]
    assert later["total"] == pytest.approx(72.13477, abs=1e-6)
    assert later_nse["total"] == pytest.approx(72.8587885, abs=1e-6)

    # Existing NSE reference round trips from tests/test_charges_in_equity.py.
    assert india.compute_trade_charges(
        "Options", 65 * 100, 65 * 120, preset="upstox", trade_date="2026-04-01",
    )["total"] == pytest.approx(65.1072062, abs=1e-6)
    assert india.compute_trade_charges(
        "Futures", 65 * 24000, 65 * 24100, preset="upstox", trade_date="2026-04-01",
    )["total"] == pytest.approx(932.852911, abs=1e-6)


def test_bse_futures_exchange_is_nil_and_stt_follows_the_schedule():
    early = india.compute_trade_charges(
        "SENSEX Futures", 100_000, 100_000, preset="zerodha", trade_date="2025-06-02",
    )
    late = india.compute_trade_charges(
        "BANKEX Futures", 100_000, 100_000, preset="upstox", trade_date="2026-04-01",
    )
    nse = india.compute_trade_charges(
        "Futures", 100_000, 100_000, preset="zerodha", trade_date="2025-06-02",
    )
    assert early["exchange"] == 0.0
    assert early["stt"] == pytest.approx(0.0002 * 100_000)
    assert early["stamp_duty"] == pytest.approx(0.00002 * 100_000)
    assert early["sebi"] == pytest.approx(0.000001 * 200_000)
    assert early["brokerage"] == pytest.approx(40.0)
    assert early["gst"] == pytest.approx(0.18 * (40.0 + early["sebi"]))
    assert late["exchange"] == 0.0
    assert late["stt"] == pytest.approx(0.0005 * 100_000)
    assert late["brokerage"] == pytest.approx(40.0)
    assert nse["exchange"] > 0
    assert nse["stt"] == early["stt"]


def test_saved_config_without_bse_rows_keeps_nse_edits(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    cfg = india.default_charge_config()
    for sched in cfg["schedules"]:
        for seg in ("BSE Futures", "BSE Options"):
            del sched["segments"][seg]
    for broker in cfg["brokers"].values():
        for seg in ("BSE Futures", "BSE Options"):
            del broker["segments"][seg]
    cfg["schedules"][0]["segments"]["Futures"]["stt_sell"] = "0.00021"
    assert any("missing" in err for err in india.validate_charge_config(cfg))

    from quantdesk.core import settings_repo
    settings_repo.save({india.SETTINGS_KEY: json.dumps(cfg)})
    settings_repo._cache = None
    loaded = india.load_charge_config()
    assert loaded["schedules"][0]["segments"]["Futures"]["stt_sell"] == "0.00021"
    assert loaded["schedules"][0]["segments"]["Options"]["exch"] == "0.0003553"
    assert loaded["schedules"][0]["segments"]["BSE Options"]["exch"] == "0.000325"
    assert loaded["schedules"][0]["segments"]["BSE Futures"]["exch"] == "0"
    assert loaded["brokers"]["zerodha"]["segments"]["BSE Options"]["kind"] == "flat"
    nse = india.compute_trade_charges("Options", _BUY, _SELL, trade_date="2025-06-02")
    assert nse["total"] == pytest.approx(67.2337885, abs=1e-6)
    assert nse["stt"] == pytest.approx(0.001 * _SELL)


def test_lot_size_changes_across_a_known_date():
    # NSE/FAOP/61415: NIFTY monthly expiry 2024-04-25 stays 50; from 2024-04-26 the lot is 25.
    assert lot_size("NIFTY", "2024-04-25") == 50
    assert lot_size("NIFTY", "2024-05-02") == 25
    assert lot_size("Nifty 50", "2024-05-30") == 25
    checked = reference_source("lot_size", "NIFTY", "2024-04-25")
    assert checked["status"] == "verified"
    assert checked["value"] == 50
    assert "NSE/FAOP/61415" in checked["checked_against"]
    # Same trade date, two contracts: December 2024 still 25, January 2025 weeklies 75.
    # The 75 is OpenAlgo's row (NSE/FAOP/64625); this change did not re-read that circular.
    assert lot_size("NIFTY", "2024-11-21", expiry="2024-12-26") == 25
    assert lot_size("NIFTY", "2024-11-21", expiry="2025-01-09") == 75
    later = reference_source("lot_size", "NIFTY", "2024-11-21", expiry="2025-01-09")
    assert later["status"] == "unverified"
    assert later["openalgo_status"] == "verified"
    assert "NSE/FAOP/64625" in later["source"]
    # SENSEX weekly lot moves from 10 to 20 across 3 Jan / 7 Jan 2025. Not re-read here.
    assert lot_size("SENSEX", "2025-01-03") == 10
    assert lot_size("SENSEX", "2025-01-07") == 20
    sensex = reference_source("lot_size", "SENSEX", "2025-01-07")
    assert sensex["status"] == "unverified"
    assert "20241021-13" in sensex["source"]


def test_expiry_weekday_and_strike_step():
    assert expiry_weekday("NIFTY", "2025-08-28") == "Thursday"
    assert expiry_weekday("NIFTY", "2025-09-02") == "Tuesday"
    assert expiry_weekday("NIFTY", "2025-09-30", series="monthly") == "Tuesday"
    assert reference_source("expiry_weekday", "NIFTY", "2025-09-02")["status"] == "verified"
    # SENSEX: Friday through 2025-01-03 (not re-read), then Tuesday, then Thursday.
    assert expiry_weekday("SENSEX", "2025-01-03") == "Friday"
    assert reference_source("expiry_weekday", "SENSEX", "2025-01-03")["status"] == "unverified"
    assert expiry_weekday("SENSEX", "2025-08-26") == "Tuesday"
    assert reference_source("expiry_weekday", "SENSEX", "2025-08-26")["status"] == "verified"
    assert expiry_weekday("BSE SENSEX", "2025-09-04") == "Thursday"
    assert expiry_weekday("BANKEX", "2025-09-25", series="monthly") == "Thursday"
    assert expiry_weekday("BANKNIFTY", "2024-11-13") == "Wednesday"
    assert expiry_weekday("Nifty Bank", "2024-11-14") is None
    assert reference_source("expiry_weekday", "BANKNIFTY", "2024-11-14")["status"] == "unverified"

    assert strike_step("FINNIFTY", "2022-10-18") == 100
    assert strike_step("FINNIFTY", "2022-10-19") == 50
    step = reference_source("strike_step", "FINNIFTY", "2022-10-19")
    assert step["status"] == "unverified"
    assert step["openalgo_status"] == "verified"
    assert "NSE/FAOP/53728" in step["source"]
    assert strike_step("NIFTY", "2024-06-01") == 50
    assert strike_step("SENSEX", "2024-06-01") == 100
    assert strike_step("BANKEX", "2026-11-12") == 100
    early_sensex = reference_source("strike_step", "SENSEX", "2024-06-01")
    assert early_sensex["status"] == "unverified"
    assert early_sensex["openalgo_status"] == "unverified"


def test_reference_lookup_rejects_unknown_symbol_and_uncovered_date():
    with pytest.raises(ValueError):
        lot_size("RELIANCE", "2024-05-02")
    with pytest.raises(LookupError):
        lot_size("SENSEX", "2020-01-01")
    with pytest.raises(ValueError):
        expiry_weekday("NIFTY", "2025-09-02", series="quarterly")
