"""Live runner fixes: day roll, broker state, closed bars, failed-order retry, symbol-scoped close."""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest

from quantdesk.live.openalgo_client import OpenAlgoClient, OpenAlgoClientError
from quantdesk.live.risk_guard import LiveRiskConfig, LiveRiskState, evaluate_pretrade_risk
from quantdesk.live.signal_runner import (
    LiveDeploymentSpec,
    closed_bars,
    evaluate_strategy_on_bars,
    step_once,
    sync_risk_state_from_broker,
)
from quantdesk.strategy.templates import get_template

_IST = ZoneInfo("Asia/Kolkata")


class _Resp:
    def __init__(self, payload):
        self.status_code = 200
        self._payload = payload

    def json(self):
        return self._payload


def _golden_buy_df():
    periods = 120
    idx = pd.date_range("2024-01-01", periods=periods, freq="B")
    closes = np.linspace(120.0, 80.0, periods)
    closes[-1] = 220.0
    df = pd.DataFrame(
        {
            "Open": closes - 0.5,
            "High": closes + 1.0,
            "Low": closes - 1.0,
            "Close": closes,
            "Volume": np.full(periods, 5000.0),
        },
        index=idx,
    )
    df.index.name = "Timestamp"
    return df


def test_trades_today_resets_on_new_ist_day():
    state = LiveRiskState(date_str="2000-01-01", trades_today=9, daily_pnl=-4000.0)
    decision = evaluate_pretrade_risk(
        "BUY",
        "2026-12-08T10:15:00",
        LiveRiskConfig(execution_mode="alert_only", max_trades_per_day=5, daily_loss_limit=5000),
        state,
    )
    assert state.date_str != "2000-01-01"
    assert state.trades_today == 0
    assert state.daily_pnl == 0.0
    assert decision.allowed


def test_daily_pnl_and_positions_come_from_the_broker_symbol_only():
    def post(url, json=None, timeout=None):
        if url.endswith("/positionbook"):
            return _Resp({
                "status": "success",
                "data": [
                    {"symbol": "RELIANCE", "exchange": "NSE", "product": "MIS", "quantity": "4", "pnl": 12.0},
                    {"symbol": "INFY", "exchange": "NSE", "product": "MIS", "quantity": "9", "pnl": -500.0},
                ],
            })
        if url.endswith("/tradebook"):
            return _Resp({
                "status": "success",
                "data": [
                    {"symbol": "RELIANCE", "exchange": "NSE", "product": "MIS",
                     "realized_pnl": -80.5, "timestamp": "2026-12-08T10:05:00+05:30"},
                    {"symbol": "INFY", "exchange": "NSE", "realized_pnl": -999.0,
                     "timestamp": "2026-12-08T10:05:00+05:30"},
                    {"symbol": "RELIANCE", "exchange": "NSE", "realized_pnl": -50.0,
                     "timestamp": "2026-12-07T15:20:00+05:30"},
                ],
            })
        return _Resp({"status": "success", "data": {}})

    client = OpenAlgoClient("http://127.0.0.1:5000", "k", post_fn=post)
    state = LiveRiskState(date_str="2026-12-08", daily_pnl=0.0, open_positions=0)
    assert sync_risk_state_from_broker(
        client, state, "RELIANCE", "NSE", "MIS",
        now=datetime(2026, 12, 8, 12, 0, tzinfo=_IST),
    )
    assert state.daily_pnl == pytest.approx(-80.5)
    assert state.open_positions == 1  # INFY is a different symbol


def test_signals_use_closed_bars_only():
    now = datetime(2026, 12, 8, 12, 40, tzinfo=_IST)
    # Last bar opens 12:30 and closes 12:45, so it is still forming at 12:40.
    idx = pd.date_range("2026-12-08 09:15", "2026-12-08 12:30", freq="15min")
    close = np.linspace(100, 110, len(idx))
    df = pd.DataFrame(
        {"Open": close, "High": close + 1, "Low": close - 1, "Close": close, "Volume": 1000},
        index=idx,
    )
    kept = closed_bars(df, "15m", now=now)
    assert kept.index[-1] == idx[-2]
    out = evaluate_strategy_on_bars(get_template("Golden Cross"), df, bar_interval="15m", now=now)
    assert pd.Timestamp(out["bar_time"]) == pd.Timestamp(idx[-2])


def test_failed_order_does_not_stamp_the_bar_so_it_can_retry(tmp_path, monkeypatch):
    from quantdesk import config as cfg

    monkeypatch.setattr(cfg, "WORKFLOW_DIR", tmp_path)

    calls = {"n": 0}

    def post(url, json=None, timeout=None):
        if url.endswith("/analyzer"):
            return _Resp({"status": "success", "data": {"analyze_mode": True}})
        if url.endswith("/placeorder"):
            calls["n"] += 1
            if calls["n"] == 1:
                return _Resp({"status": "error", "error": "rejected"})
            return _Resp({"status": "success", "orderid": "OK-1"})
        return _Resp({"status": "success"})

    client = OpenAlgoClient("http://127.0.0.1:5000", "k", post_fn=post)
    spec = LiveDeploymentSpec(
        strategy_cfg=get_template("Golden Cross"),
        symbol="RELIANCE",
        exchange="NSE",
        interval="D",
        quantity=2,
        risk_config=LiveRiskConfig(execution_mode="sandbox", cooldown_seconds=0),
    )
    state = LiveRiskState()
    first = step_once(spec, client, state, bars_df=_golden_buy_df(), event_log_path=tmp_path / "a.jsonl")
    assert first["order_placed"] is False
    assert state.last_signal_bar_ts == ""
    assert state.trades_today == 0
    second = step_once(spec, client, state, bars_df=_golden_buy_df(), event_log_path=tmp_path / "b.jsonl")
    assert second["order_placed"] is True
    assert state.trades_today == 1
    assert state.last_signal_bar_ts


def test_close_position_is_scoped_to_one_symbol():
    orders = []

    def post(url, json=None, timeout=None):
        if url.endswith("/closeposition"):
            raise AssertionError("account-wide closeposition must not be called")
        if url.endswith("/positionbook"):
            return _Resp({
                "status": "success",
                "data": [
                    {"symbol": "RELIANCE", "exchange": "NSE", "product": "MIS", "quantity": "10"},
                    {"symbol": "INFY", "exchange": "NSE", "product": "MIS", "quantity": "-4"},
                ],
            })
        if url.endswith("/placeorder"):
            orders.append(dict(json))
            return _Resp({"status": "success", "orderid": "C1"})
        return _Resp({"status": "success"})

    client = OpenAlgoClient("http://127.0.0.1:5000", "k", post_fn=post)
    with pytest.raises(OpenAlgoClientError):
        client.close_position("QD")
    result = client.close_position("QD", symbol="RELIANCE", exchange="NSE", product="MIS")
    assert result["status"] == "success"
    assert result["closed"] == 1
    assert len(orders) == 1
    assert orders[0]["symbol"] == "RELIANCE"
    assert orders[0]["action"] == "SELL"
    assert orders[0]["quantity"] == "10"
