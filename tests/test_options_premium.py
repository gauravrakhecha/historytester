"""Options-premium backtests on synthetic candles. No network and no Upstox token."""
from __future__ import annotations

import json
from datetime import date

import numpy as np
import pandas as pd
import pytest

from quantdesk.backtest.options_premium import (
    ExitSpec,
    PremiumPaths,
    build_premium_paths,
    charges_segment,
    default_exit_grid,
    evaluate_exit_grid,
    infer_index_symbol,
    make_signals,
    parse_strike_offset,
    resolve_exits,
    run_options_backtest,
    select_expiry,
    select_strike,
    signals_from_strategy,
    simulate_paths,
)
from quantdesk.costs.india import compute_trade_charges
from quantdesk.costs.reference import lot_size, strike_step
from quantdesk.data.option_premiums import PremiumStore, UpstoxExpiredSource, candles_frame, sync_premiums


def test_strike_offset_and_half_up_rounding():
    assert parse_strike_offset("ATM") == ("ATM", 0)
    assert parse_strike_offset("ITM2") == ("ITM", 2)
    assert parse_strike_offset("ITM-1") == ("OTM", 1)
    assert parse_strike_offset(-2) == ("ITM", 2)
    assert parse_strike_offset(3) == ("OTM", 3)
    assert select_strike(22120, 1, "ATM", 50) == 22100
    assert select_strike(22125, 1, "ATM", 50) == 22150
    assert select_strike(22120, 1, "ITM1", 50) == 22050
    assert select_strike(22120, 1, "OTM2", 50) == 22200
    assert select_strike(22120, -1, "ITM1", 50) == 22150
    assert select_strike(22120, -1, "OTM1", 50) == 22050
    assert select_strike(72040, 1, "ATM", 100) == 72000


def test_expiry_uses_reference_weekday_and_min_days():
    expiries = [date(2024, 6, 6), date(2024, 6, 7), date(2024, 6, 13), date(2024, 6, 14)]
    assert select_expiry(expiries, date(2024, 6, 6), 0, symbol="NIFTY") == date(2024, 6, 6)
    assert select_expiry(expiries, date(2024, 6, 6), 1, symbol="NIFTY") == date(2024, 6, 13)
    assert select_expiry(expiries, date(2024, 6, 6), 0, symbol="SENSEX") == date(2024, 6, 7)
    assert select_expiry(expiries, date(2024, 11, 20), 0, symbol="BANKNIFTY") is None
    assert charges_segment("NIFTY") == "Options"
    assert charges_segment("Nifty 50") == "Options"
    assert charges_segment("SENSEX") == "SENSEX"
    assert charges_segment("BANKEX") == "BANKEX"
    assert infer_index_symbol("BANKNIFTY-I 1min") == "BANKNIFTY"


def _minutes(day: str, start: str, count: int, price):
    idx = pd.date_range(pd.Timestamp(f"{day} {start}"), periods=count, freq="min")
    rows = [price(i, ts) for i, ts in enumerate(idx)]
    frame = pd.DataFrame(rows, index=idx, columns=["open", "high", "low", "close"])
    frame["volume"] = 1.0
    return frame


def _flat(price):
    def price_fn(_i, _ts):
        return (price, price + 1, price - 1, price)
    return price_fn


def _write_option(store, symbol, expiry, strike, right, frame):
    out = frame.reset_index()
    out = out.rename(columns={out.columns[0]: "time"})
    store.write_contract(symbol, expiry, strike, right, out)


def _manual(fill, bars, *, lot, direction=1, strike=22100, expiry=date(2025, 6, 5), signal_at=-1):
    width = len(bars)
    times = np.array([np.datetime64(pd.Timestamp(b[0])) for b in bars], dtype="datetime64[ns]")
    arr = {name: np.full((1, width), np.nan) for name in ("open", "high", "low", "close")}
    valid = np.ones((1, width), dtype=bool)
    for i, bar in enumerate(bars):
        arr["open"][0, i], arr["high"][0, i], arr["low"][0, i], arr["close"][0, i] = bar[1:]
    entries = pd.DataFrame([{
        "signal_time": pd.Timestamp(fill),
        "fill_time": pd.Timestamp(fill),
        "direction": direction,
        "option_type": "CE" if direction > 0 else "PE",
        "expiry": expiry,
        "strike": strike,
        "lot": lot,
        "spot": 22100.0,
        "step": 50,
    }])
    paths = PremiumPaths(
        entries=entries,
        open=arr["open"], high=arr["high"], low=arr["low"], close=arr["close"],
        valid=valid,
        times=times.reshape(1, width),
        signal_at=np.array([signal_at], dtype=int),
        skipped={},
    )
    return paths


def test_charges_match_india_model_for_nse_and_bse():
    bars = [("2025-06-02 10:00", 120.0, 150.0, 120.0, 150.0)]
    for symbol, expected_segment in (("NIFTY", "Options"), ("SENSEX", "SENSEX"), ("BANKEX", "BANKEX")):
        result = simulate_paths(
            symbol, _manual("2025-06-02 10:00", bars, lot=75),
            ExitSpec("time", time_bars=0), preset="zerodha",
        )
        trade = result.trades.iloc[0]
        quote = compute_trade_charges(
            expected_segment, 75 * 120, 75 * 150, preset="zerodha", trade_date="2025-06-02",
        )
        assert trade["charges"] == pytest.approx(quote["total"], abs=1e-6)
        assert trade["pnl"] == pytest.approx(75 * 150 - 75 * 120 - quote["total"], abs=1e-6)
    nse = compute_trade_charges("Options", 75 * 120, 75 * 150, preset="zerodha", trade_date="2025-06-02")
    bse = compute_trade_charges("SENSEX", 75 * 120, 75 * 150, preset="zerodha", trade_date="2025-06-02")
    assert nse["total"] == pytest.approx(67.2337885, abs=1e-6)
    assert bse["total"] == pytest.approx(66.50977, abs=1e-6)
    later = compute_trade_charges("Options", 75 * 120, 75 * 150, preset="zerodha", trade_date="2026-05-04")
    later_bse = compute_trade_charges("BANKEX", 75 * 120, 75 * 150, preset="zerodha", trade_date="2026-05-04")
    assert later["total"] == pytest.approx(72.8587885, abs=1e-6)
    assert later_bse["total"] == pytest.approx(72.13477, abs=1e-6)


def test_exits_target_stop_trail_signal_time_and_flat():
    fill = "2024-06-06 10:00"
    bars = [
        (fill, 100.0, 101.0, 99.0, 100.0),
        ("2024-06-06 10:01", 101.0, 130.0, 100.0, 120.0),
        ("2024-06-06 10:02", 118.0, 119.0, 80.0, 90.0),
    ]
    paths = _manual(fill, bars, lot=25)
    k, px, reason = resolve_exits(paths, ExitSpec("target", time_bars=10, target_pct=0.20))
    assert int(k[0]) == 1 and px[0] == pytest.approx(120.0) and int(reason[0]) == 2
    k, px, reason = resolve_exits(paths, ExitSpec("stop", time_bars=10, stop_pct=0.10))
    assert int(k[0]) == 2 and px[0] == pytest.approx(90.0) and int(reason[0]) == 1

    trail_bars = [
        (fill, 100.0, 100.0, 100.0, 100.0),
        ("2024-06-06 10:01", 110.0, 120.0, 110.0, 118.0),
        ("2024-06-06 10:02", 118.0, 119.0, 100.0, 105.0),
    ]
    k, px, reason = resolve_exits(
        _manual(fill, trail_bars, lot=25), ExitSpec("trail", time_bars=10, trail_pct=0.10),
    )
    assert int(reason[0]) == 3 and px[0] == pytest.approx(108.0)

    k, px, reason = resolve_exits(
        _manual(fill, bars, lot=25, signal_at=1),
        ExitSpec("signal", time_bars=None, use_signal=True),
    )
    assert int(k[0]) == 1 and px[0] == pytest.approx(101.0) and int(reason[0]) == 4

    timed = simulate_paths("NIFTY", paths, ExitSpec("time", time_bars=2), slippage=1.0)
    trade = timed.trades.iloc[0]
    assert trade["exit_reason"] == "time"
    assert trade["exit_premium"] == pytest.approx(90.0)
    assert trade["points"] == pytest.approx(90.0 - 100.0 - 2.0)
    assert trade["buy_value"] == pytest.approx(101.0 * 25)
    assert trade["sell_value"] == pytest.approx(89.0 * 25)

    session = [("2024-06-06 15:1%d" % i, 10.0, 11.0, 9.0, 40.0 + i) for i in range(5)]
    session.append(("2024-06-06 15:15", 10.0, 11.0, 9.0, 99.0))
    flat = simulate_paths(
        "NIFTY", _manual("2024-06-06 15:10", session, lot=25),
        ExitSpec("hold", time_bars=None, use_signal=False),
    )
    assert flat.trades.iloc[0]["exit_reason"] == "flat"
    assert pd.Timestamp(flat.trades.iloc[0]["exit_time"]) == pd.Timestamp("2024-06-06 15:14")
    assert flat.trades.iloc[0]["exit_premium"] == pytest.approx(44.0)


def test_one_position_and_a_second_slot():
    day = "2024-06-06"
    under = _minutes(day, "09:15", 90, _flat(22120))
    opt = _minutes(day, "09:15", 90, _flat(50))
    store = PremiumStore(__import__("tempfile").mkdtemp())
    expiry = date(2024, 6, 6)
    _write_option(store, "NIFTY", expiry, 22100, "CE", opt)
    signals = make_signals(["2024-06-06 09:20", "2024-06-06 09:30"], [1, 1])
    spec = ExitSpec("time", time_bars=20, use_signal=False)
    one = run_options_backtest(
        "NIFTY", under, signals, store, spec, min_days=0, strike="ATM", max_positions=1,
    )
    two = run_options_backtest(
        "NIFTY", under, signals, store, spec, min_days=0, strike="ATM", max_positions=2,
    )
    assert len(one.trades) == 1
    assert len(two.trades) == 2
    assert int(one.trades.iloc[0]["lot"]) == lot_size("NIFTY", day, expiry=expiry)
    assert int(one.trades.iloc[0]["strike"]) == 22100
    assert one.trades.iloc[0]["entry_premium"] == pytest.approx(float(opt.loc[pd.Timestamp("2024-06-06 09:21"), "open"]))
    assert pd.Timestamp(one.trades.iloc[0]["entry_time"]) == pd.Timestamp("2024-06-06 09:21")
    assert list(one.equity.columns) == ["time", "equity", "drawdown"]
    assert one.metrics["n"] == 1


def test_build_paths_strike_expiry_and_sensex_step(tmp_path):
    day = "2024-06-06"
    under = _minutes(day, "09:15", 40, _flat(22120))
    under.iloc[under.index.get_loc(pd.Timestamp("2024-06-06 09:21")), under.columns.get_loc("open")] = 22120
    store = PremiumStore(tmp_path)
    opt = _minutes(day, "09:15", 40, _flat(12))
    _write_option(store, "NIFTY", date(2024, 6, 6), 22050, "CE", opt)
    _write_option(store, "NIFTY", date(2024, 6, 13), 22050, "CE", opt)
    near = run_options_backtest(
        "NIFTY", under, make_signals(["2024-06-06 09:20"], [1]), store,
        ExitSpec(time_bars=3), min_days=0, strike="ITM1",
    )
    later = run_options_backtest(
        "NIFTY", under, make_signals(["2024-06-06 09:20"], [1]), store,
        ExitSpec(time_bars=3), min_days=1, strike="ITM1",
    )
    assert near.trades.iloc[0]["expiry"] == date(2024, 6, 6)
    assert later.trades.iloc[0]["expiry"] == date(2024, 6, 13)
    assert int(near.trades.iloc[0]["strike"]) == 22120 // 50 * 50 - 50
    assert int(near.trades.iloc[0]["step"]) == strike_step("NIFTY", day)

    sensex_day = "2024-06-07"
    sx = _minutes(sensex_day, "09:15", 20, _flat(72040))
    _write_option(store, "SENSEX", date(2024, 6, 7), 72000, "CE", _minutes(sensex_day, "09:15", 20, _flat(8)))
    result = run_options_backtest(
        "SENSEX", sx, make_signals(["2024-06-07 09:16"], [1]), store,
        ExitSpec(time_bars=2), min_days=0, strike="ATM",
    )
    assert int(result.trades.iloc[0]["strike"]) == 72000
    assert int(result.trades.iloc[0]["lot"]) == lot_size("SENSEX", sensex_day, expiry=date(2024, 6, 7))
    assert result.trades.iloc[0]["entry_premium"] == pytest.approx(8.0)

    put = run_options_backtest(
        "NIFTY", under, make_signals(["2024-06-06 09:20"], [-1]), store,
        ExitSpec(time_bars=2), min_days=0, strike="OTM1",
    )
    assert put.trades.empty
    _write_option(store, "NIFTY", date(2024, 6, 6), 22050, "PE", opt)
    put = run_options_backtest(
        "NIFTY", under, make_signals(["2024-06-06 09:20"], [-1]), store,
        ExitSpec(time_bars=2), min_days=0, strike="OTM1",
    )
    assert put.trades.iloc[0]["option_type"] == "PE"
    assert int(put.trades.iloc[0]["strike"]) == 22050


def test_weekly_discontinued_and_flat_entry_are_skipped(tmp_path):
    store = PremiumStore(tmp_path)
    under = _minutes("2024-11-20", "09:15", 10, _flat(52000))
    _write_option(store, "BANKNIFTY", date(2024, 11, 27), 52000, "CE", _minutes("2024-11-20", "09:15", 10, _flat(20)))
    missed = run_options_backtest(
        "BANKNIFTY", under, make_signals(["2024-11-20 09:16"], [1]), store,
        ExitSpec(time_bars=2), min_days=0,
    )
    assert missed.trades.empty

    late = _minutes("2024-06-06", "15:10", 8, _flat(22100))
    _write_option(store, "NIFTY", date(2024, 6, 6), 22100, "CE", late)
    held = run_options_backtest(
        "NIFTY", late, make_signals(["2024-06-06 15:14"], [1]), store,
        ExitSpec(time_bars=None, use_signal=False), min_days=0, entry_on_next_bar=True,
    )
    assert held.trades.empty


def test_exit_grid_reuses_paths(tmp_path):
    store = PremiumStore(tmp_path)
    under = _minutes("2024-06-06", "09:15", 80, _flat(22120))
    _write_option(store, "NIFTY", date(2024, 6, 6), 22100, "CE", _minutes("2024-06-06", "09:15", 80, _flat(15)))
    signals = make_signals(
        [pd.Timestamp("2024-06-06 09:20") + pd.Timedelta(minutes=5 * i) for i in range(8)],
        [1] * 8,
    )
    calls = {"n": 0}
    original = store.read_contract

    def _counting(*args, **kwargs):
        calls["n"] += 1
        return original(*args, **kwargs)

    store.read_contract = _counting
    paths = build_premium_paths("NIFTY", under, signals, store, min_days=0, strike="ATM")
    after_build = calls["n"]
    assert after_build >= 1
    results = evaluate_exit_grid("NIFTY", paths, default_exit_grid(), max_positions=1)
    assert calls["n"] == after_build
    assert len(results) == len(default_exit_grid())
    assert {item.spec.name for item in results} == {spec.name for spec in default_exit_grid()}


def test_sync_uses_the_injected_source_only(tmp_path, monkeypatch):
    from quantdesk import config as cfg
    from quantdesk.core import db as db_mod

    monkeypatch.setattr(cfg, "DB_FILE", str(tmp_path / "sync.db"))
    monkeypatch.setattr(db_mod, "DB_FILE", str(tmp_path / "sync.db"))
    monkeypatch.setattr(db_mod, "_initialised", False)
    db_mod.init_db()
    candles = []
    for minute in range(20):
        stamp = pd.Timestamp("2024-06-06 09:15") + pd.Timedelta(minutes=minute)
        candles.append([stamp.isoformat(), 10 + minute, 12 + minute, 9, 11 + minute, 5])

    class Fake:
        def expiries(self, instrument_key):
            assert instrument_key == "NSE_INDEX|Nifty 50"
            return ["2024-06-06", "2024-07-01"]

        def option_contracts(self, instrument_key, expiry):
            return [{
                "instrument_key": "NSE_FO|CE",
                "expiry": expiry,
                "strike_price": 22100,
                "instrument_type": "CE",
                "trading_symbol": "NIFTY24060622100CE",
            }, {
                "instrument_key": "NSE_FO|FUT",
                "strike_price": 0,
                "instrument_type": "FUT",
                "trading_symbol": "NIFTY24JUNFUT",
            }]

        def historical_candles(self, instrument_key, start, end):
            assert instrument_key == "NSE_FO|CE"
            return candles

    store = PremiumStore(tmp_path)
    stats = sync_premiums(
        store, symbol="NIFTY", instrument_key="NSE_INDEX|Nifty 50", source=Fake(),
        expiry_from="2024-06-01", expiry_to="2024-06-30", max_contracts=5,
    )
    assert stats["written"] == 1
    assert date(2024, 7, 1) not in store.expiries("NIFTY")
    loaded = store.read_contract("NIFTY", date(2024, 6, 6), 22100, "CE")
    assert loaded is not None and len(loaded) == 20
    assert "NSE_FO|CE" not in json.dumps(stats)


def test_upstox_source_refuses_a_blank_token_and_scrubs_errors(monkeypatch):
    with pytest.raises(ValueError):
        UpstoxExpiredSource("  ")

    secret = "super-secret-token"

    def _expiries(_key, token):
        assert token == secret
        return [], f"rejected {token}"

    monkeypatch.setattr("quantdesk.brokers.upstox.get_available_expiries", _expiries)
    source = UpstoxExpiredSource(secret)
    with pytest.raises(RuntimeError) as raised:
        source.expiries("NSE_INDEX|Nifty 50")
    assert secret not in str(raised.value)
    assert "***" in str(raised.value)
    assert "token=***" in repr(source)
    assert secret not in repr(source)


def test_import_path_has_no_credential_and_no_client_call():
    import quantdesk.backtest.options_premium as engine
    import quantdesk.data.option_premiums as store

    for module in (engine, store):
        text = open(module.__file__, encoding="utf-8").read().lower()
        assert "bearer " not in text
        assert "eyj" not in text
        assert "api_key" not in text
        assert "gauravrakhecha" not in text
    assert candles_frame([]).empty


def test_signals_from_strategy_are_next_bar_fills():
    idx = pd.date_range("2024-06-06 09:15", periods=30, freq="min")
    rng = np.linspace(100, 130, len(idx))
    frame = pd.DataFrame({
        "Open": rng, "High": rng + 1, "Low": rng - 1, "Close": rng, "Volume": 1000,
    }, index=idx)
    code = (
        "class Probe(Strategy):\n"
        "    def init(self):\n"
        "        pass\n"
        "    def next(self):\n"
        "        if len(self.data.Close) == 5 and not self.position:\n"
        "            self.buy()\n"
        "        if len(self.data.Close) == 8 and self.position:\n"
        "            self.position.close()\n"
    )
    signals = signals_from_strategy(code, frame)
    assert len(signals) == 1
    assert int(signals.iloc[0]["direction"]) == 1
    assert pd.Timestamp(signals.iloc[0]["exit_time"]) > pd.Timestamp(signals.iloc[0]["time"])


def test_pages_expose_execute_on_options():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    backtester = (root / "quantdesk/ui/pages/backtester.py").read_text(encoding="utf-8")
    builder = (root / "quantdesk/ui/pages/strategy_builder.py").read_text(encoding="utf-8")
    assert "Execute on options" in backtester
    assert "Execute on options" in builder
    assert "options_execution" in builder
