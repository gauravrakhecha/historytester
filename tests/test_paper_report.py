"""Analyzer paper runs and the in-memory paper-vs-backtest report.

No broker, no network, and no credentials. Fill lists are built in memory.
OpenAlgo calls go through a mocked OpenAlgoAdapter.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from quantdesk.execution.openalgo_adapter import OpenAlgoAdapter
from quantdesk.execution.paper import (
    compare_paper_and_backtest,
    paper_backtest_report,
    run_analyzer_paper,
)
from quantdesk.live.risk_guard import LiveRiskConfig
from quantdesk.live.signal_runner import LiveDeploymentSpec
from quantdesk.strategy.codegen import build_strategy_code
from quantdesk.strategy.shared import load_shared_strategy, shared_strategy_code
from quantdesk.strategy.templates import get_template

ROOT = Path(__file__).resolve().parents[1]


class _Resp:
    def __init__(self, payload):
        self.status_code = 200
        self._payload = payload

    def json(self):
        return self._payload


def _golden_cross_frame() -> pd.DataFrame:
    periods = 120
    idx = pd.date_range("2024-01-01", periods=periods, freq="B")
    closes = np.linspace(120.0, 80.0, periods, dtype=float)
    closes[-1] = 220.0
    frame = pd.DataFrame(
        {
            "Open": closes - 0.5,
            "High": closes + 1.0,
            "Low": closes - 1.0,
            "Close": closes,
            "Volume": np.full(periods, 5000.0),
        },
        index=idx,
    )
    frame.index.name = "Timestamp"
    return frame


def _spec(**risk) -> LiveDeploymentSpec:
    cfg = dict(risk) or {"execution_mode": "sandbox", "cooldown_seconds": 0}
    cfg.setdefault("execution_mode", "sandbox")
    cfg.setdefault("cooldown_seconds", 0)
    return LiveDeploymentSpec(
        strategy_cfg=get_template("Golden Cross"),
        symbol="RELIANCE",
        exchange="NSE",
        interval="D",
        quantity=1,
        strategy_name="QuantDesk",
        risk_config=LiveRiskConfig(**cfg),
    )


def _routes(handler_routes: dict):
    calls: list[tuple[str, dict]] = []

    def post(url, json=None, timeout=None):
        body = dict(json or {})
        calls.append((url, body))
        if "closeposition" in url or url.rstrip("/").endswith("/analyzer/toggle"):
            raise AssertionError(f"refused URL was called: {url}")
        for suffix, payload in handler_routes.items():
            if url.endswith(suffix):
                return _Resp(payload)
        raise AssertionError(f"unexpected URL {url}")

    return post, calls


def test_shared_strategy_code_is_the_research_definition():
    cfg = get_template("Golden Cross")
    assert shared_strategy_code(cfg) == build_strategy_code(load_shared_strategy(cfg))
    paper_src = (ROOT / "quantdesk" / "execution" / "paper.py").read_text(encoding="utf-8")
    assert "shared_strategy_code" in paper_src
    assert "class Strategy" not in paper_src


def test_report_slippage_latency_and_missed_signals_from_memory():
    signal = "2024-06-14T00:00:00"
    filled = "2024-06-14T00:00:03"
    later = "2024-06-17T00:00:00"
    backtest = [
        {"trade_key": "T1", "symbol": "NIFTY", "side": "BUY", "leg": "entry",
         "price": 100.0, "quantity": 50, "bar_time": signal, "fill_time": signal},
        {"trade_key": "T1", "symbol": "NIFTY", "side": "SELL", "leg": "exit",
         "price": 110.0, "quantity": 50, "bar_time": later, "fill_time": later},
        {"trade_key": "T2", "symbol": "NIFTY", "side": "BUY", "leg": "entry",
         "price": 80.0, "quantity": 25, "bar_time": later, "fill_time": later},
        {"trade_key": "T2", "symbol": "NIFTY", "side": "SELL", "leg": "exit",
         "price": 90.0, "quantity": 25, "bar_time": later, "fill_time": later},
    ]
    paper = [
        {"trade_key": "T1", "symbol": "NIFTY", "side": "BUY", "leg": "entry",
         "price": 100.5, "quantity": 50, "bar_time": signal, "fill_time": filled},
        {"trade_key": "T1", "symbol": "NIFTY", "side": "SELL", "leg": "exit",
         "price": 109.0, "quantity": 50, "bar_time": later, "fill_time": later},
        {"trade_key": "T3", "symbol": "SENSEX", "side": "SELL", "leg": "entry",
         "price": 200.0, "quantity": 10, "bar_time": signal, "fill_time": signal},
        {"trade_key": "T3", "symbol": "SENSEX", "side": "BUY", "leg": "exit",
         "price": 210.0, "quantity": 10, "bar_time": later, "fill_time": later},
    ]
    report = compare_paper_and_backtest(backtest, paper)
    by_key = {row["trade_key"]: row for row in report["trades"]}

    matched = by_key["T1"]
    assert matched["status"] == "matched"
    assert matched["missed"] is False
    assert matched["side"] == "LONG"
    assert matched["entry_slippage"] == pytest.approx(0.5)
    assert matched["entry_slippage_bps"] == pytest.approx(50.0)
    assert matched["exit_slippage"] == pytest.approx(1.0)
    assert matched["slippage"] == pytest.approx(1.5)
    assert matched["latency_seconds"] == pytest.approx(3.0)

    missed = by_key["T2"]
    assert missed["status"] == "missed"
    assert missed["missed"] is True
    assert missed["slippage"] is None
    assert missed["latency_seconds"] is None
    assert missed["paper_entry_price"] is None

    extra = by_key["T3"]
    assert extra["status"] == "extra"
    assert extra["side"] == "SHORT"
    assert extra["missed"] is False
    assert extra["entry_slippage"] is None

    assert report["backtest_trades"] == 2
    assert report["paper_trades"] == 2
    assert report["matched"] == 1
    assert report["missed_signals"] == 1
    assert report["extra_paper_trades"] == 1
    assert report["mean_entry_slippage"] == pytest.approx(0.5)
    assert report["mean_exit_slippage"] == pytest.approx(1.0)
    assert report["mean_slippage"] == pytest.approx(1.5)
    assert report["mean_latency_seconds"] == pytest.approx(3.0)


def test_report_matches_order_id_to_backtest_index_by_symbol_and_time():
    """Backtest rows are indexed; paper rows carry the OpenAlgo order id."""
    signal = "2024-06-18T00:00:00"
    backtest = [
        {"trade_key": "0", "symbol": "RELIANCE", "side": "BUY", "leg": "entry",
         "price": 220.0, "bar_time": signal, "fill_time": signal, "quantity": 1},
        {"trade_key": "1", "symbol": "RELIANCE", "side": "BUY", "leg": "entry",
         "price": 180.0, "bar_time": "2024-07-01T00:00:00", "fill_time": "2024-07-01T00:00:00",
         "quantity": 1},
    ]
    paper = [
        {"trade_key": "P9", "symbol": "RELIANCE", "side": "BUY", "leg": "entry",
         "price": 221.0, "bar_time": signal, "fill_time": "2024-06-18T00:00:04", "quantity": 1},
    ]
    report = compare_paper_and_backtest(backtest, paper)
    by_key = {row["trade_key"]: row for row in report["trades"]}
    assert by_key["0"]["status"] == "matched"
    assert by_key["0"]["entry_slippage"] == pytest.approx(1.0)
    assert by_key["0"]["latency_seconds"] == pytest.approx(4.0)
    assert by_key["1"]["missed"] is True
    assert report["missed_signals"] == 1
    assert report["extra_paper_trades"] == 0


def test_report_pairs_unkeyed_fills_and_short_slippage():
    backtest = [
        {"symbol": "NIFTY", "side": "SELL", "price": 100.0, "bar_time": "2024-06-14T09:15:00"},
        {"symbol": "NIFTY", "side": "BUY", "price": 90.0, "bar_time": "2024-06-14T09:20:00"},
    ]
    paper = [
        {"symbol": "NIFTY", "side": "SELL", "price": 99.0,
         "bar_time": "2024-06-14T09:15:00", "fill_time": "2024-06-14T09:15:02"},
        {"symbol": "NIFTY", "side": "BUY", "price": 91.0, "bar_time": "2024-06-14T09:20:00"},
    ]
    report = compare_paper_and_backtest(backtest, paper)
    assert report["matched"] == 1
    assert report["missed_signals"] == 0
    row = report["trades"][0]
    assert row["side"] == "SHORT"
    assert row["entry_slippage"] == pytest.approx(1.0)
    assert row["exit_slippage"] == pytest.approx(1.0)
    assert row["latency_seconds"] == pytest.approx(2.0)

    empty = compare_paper_and_backtest([], [])
    assert empty["matched"] == 0
    assert empty["missed_signals"] == 0
    assert empty["mean_slippage"] is None
    assert empty["mean_latency_seconds"] is None


def test_paper_cycle_uses_adapter_analyzer_and_does_not_toggle(tmp_path):
    post, calls = _routes({
        "/api/v1/analyzer": {"status": "success", "data": {"analyze_mode": True, "mode": "analyze"}},
        "/api/v1/positionbook": {"status": "success", "data": []},
        "/api/v1/placeorder": {"status": "success", "orderid": "P1"},
        "/api/v1/tradebook": {
            "status": "success",
            "data": [
                {
                    "symbol": "RELIANCE",
                    "action": "BUY",
                    "quantity": 1,
                    "price": 221.0,
                    "orderid": "P1",
                    "timestamp": "2024-06-18T10:00:03",
                }
            ],
        },
    })
    adapter = OpenAlgoAdapter("http://127.0.0.1:5000", "test-key", timeout=1.0, post_fn=post)
    # A live spec must still be forced onto the paper path.
    spec = _spec(execution_mode="live", live_confirmed=True, cooldown_seconds=0)
    result = run_analyzer_paper(
        spec,
        adapter,
        bars_df=_golden_cross_frame(),
        event_log_path=tmp_path / "events.jsonl",
    )

    assert result["status"] == "ok"
    assert result["mode"] == "paper"
    assert result["order_placed"] is True
    assert result["analyzer"]["confirmed"] is True
    assert result["event"]["execution_mode"] == "sandbox"
    assert result["event"]["action"] == "BUY"
    assert result["fills"][0]["price"] == pytest.approx(221.0)
    assert result["fills"][0]["side"] == "BUY"
    assert result["fills"][0]["trade_key"] == "P1"

    urls = [url for url, _ in calls]
    assert any(url.endswith("/api/v1/placeorder") for url in urls)
    assert any(url.endswith("/api/v1/analyzer") for url in urls)
    assert not any("toggle" in url or "closeposition" in url for url in urls)
    analyzer_bodies = [body for url, body in calls if url.endswith("/api/v1/analyzer")]
    assert analyzer_bodies
    assert all(set(body) == {"apikey"} for body in analyzer_bodies)
    assert "test-key" not in str(result["analyzer"].get("error", ""))

    backtest = [
        {
            "trade_key": "P1",
            "symbol": "RELIANCE",
            "side": "BUY",
            "leg": "entry",
            "price": result["event"]["close"],
            "bar_time": result["fills"][0]["bar_time"],
            "fill_time": result["fills"][0]["bar_time"],
            "quantity": 1,
        }
    ]
    report = compare_paper_and_backtest(backtest, result["fills"])
    assert report["missed_signals"] == 0
    assert report["matched"] == 1
    assert report["trades"][0]["entry_slippage"] == pytest.approx(221.0 - result["event"]["close"])
    assert report["trades"][0]["latency_seconds"] is not None


def test_local_backtest_report_marks_unfilled_engine_trades_as_missed():
    # Bars after the cross so the shared strategy's entry can fill inside the run.
    base = _golden_cross_frame()
    tail = np.linspace(220.0, 70.0, 20)
    closes = np.concatenate([base["Close"].to_numpy()[:-1], tail])
    idx = pd.date_range("2024-01-01", periods=len(closes), freq="B")
    frame = pd.DataFrame(
        {
            "Open": closes - 0.5,
            "High": closes + 1.0,
            "Low": closes - 1.0,
            "Close": closes,
            "Volume": np.full(len(closes), 5000.0),
        },
        index=idx,
    )
    frame.index.name = "Timestamp"
    report = paper_backtest_report(
        get_template("Golden Cross"),
        frame,
        [],
        symbol="RELIANCE",
        interval="D",
    )
    assert report["symbol"] == "RELIANCE"
    assert report["paper_trades"] == 0
    assert report["backtest_trades"] >= 1
    assert report["missed_signals"] == report["backtest_trades"]
    assert report["matched"] == 0
    assert all(row["missed"] for row in report["trades"])
    assert report["mean_slippage"] is None


def test_paper_cycle_blocks_when_analyzer_is_off_and_does_not_order(tmp_path):
    post, calls = _routes({
        "/api/v1/analyzer": {"status": "success", "data": {"analyze_mode": False, "mode": "live"}},
        "/api/v1/positionbook": {"status": "success", "data": []},
        "/api/v1/tradebook": {"status": "success", "data": []},
        "/api/v1/placeorder": {"status": "success", "orderid": "SHOULD-NOT-SEND"},
    })
    adapter = OpenAlgoAdapter("http://127.0.0.1:5000", "test-key", timeout=1.0, post_fn=post)
    result = run_analyzer_paper(
        _spec(),
        adapter,
        bars_df=_golden_cross_frame(),
        event_log_path=tmp_path / "events.jsonl",
    )
    assert result["status"] == "blocked"
    assert result["order_placed"] is False
    assert result["fills"] == []
    assert result["analyzer"]["confirmed"] is False
    urls = [url for url, _ in calls]
    assert not any(url.endswith("/placeorder") for url in urls)
    assert not any("toggle" in url or "closeposition" in url for url in urls)
