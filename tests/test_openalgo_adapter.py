"""Contract tests for the single OpenAlgo execution adapter.

HTTP is mocked. No broker, no credentials, and no account-wide close.
"""
from __future__ import annotations

import ast
import logging
from pathlib import Path

import pytest

from quantdesk.execution.openalgo_adapter import (
    ACCOUNT_CLOSE_ENDPOINT,
    OPENALGO_API_VERSION,
    OPENALGO_REST_PREFIX,
    OpenAlgoAdapter,
    OpenAlgoAdapterError,
    option_strike_offset,
)
from quantdesk.integrations.openalgo_blueprint import openalgo_execution_adapter
from quantdesk.live import signal_runner

ROOT = Path(__file__).resolve().parents[1]


class _Resp:
    def __init__(self, status_code: int, payload):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


def _adapter(handler):
    return OpenAlgoAdapter("http://127.0.0.1:5000", "test-key", timeout=1.0, post_fn=handler)


def _record(routes: dict[str, dict]):
    calls: list[tuple[str, dict]] = []

    def post(url, json=None, timeout=None):
        body = dict(json or {})
        calls.append((url, body))
        if ACCOUNT_CLOSE_ENDPOINT in url:
            raise AssertionError("account-wide closeposition was called")
        for suffix, payload in routes.items():
            if url.endswith(suffix):
                return _Resp(200, payload)
        raise AssertionError(f"unexpected URL {url}")

    return post, calls


def test_pinned_openalgo_api_version_is_recorded():
    assert OPENALGO_API_VERSION == "2.0.4.2"
    assert OPENALGO_REST_PREFIX == "/api/v1"
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    architecture = (ROOT / "ARCHITECTURE.md").read_text(encoding="utf-8")
    assert "OpenAlgo execution adapter" in readme
    assert "2.0.4.2" in readme
    assert "2.0.4.2" in architecture
    text = repr(OpenAlgoAdapter("http://127.0.0.1:5000", "test-key"))
    assert "test-key" not in text
    assert "2.0.4.2" in text


def test_in_process_callers_do_not_post_openalgo_themselves():
    def post_calls(path: Path) -> list[int]:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        lines = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr == "post":
                    lines.append(node.lineno)
        return lines

    assert post_calls(ROOT / "quantdesk" / "execution" / "openalgo_adapter.py")
    assert post_calls(ROOT / "quantdesk" / "execution" / "paper.py") == []
    assert post_calls(ROOT / "quantdesk" / "strategy" / "shared.py") == []
    assert post_calls(ROOT / "quantdesk" / "live" / "openalgo_client.py") == []
    assert post_calls(ROOT / "quantdesk" / "brokers" / "openalgo.py") == []
    assert post_calls(ROOT / "quantdesk" / "integrations" / "openalgo_blueprint.py") == []
    paper_src = (ROOT / "quantdesk" / "execution" / "paper.py").read_text(encoding="utf-8")
    assert "/api/v1/" not in paper_src
    runner_src = (ROOT / "quantdesk" / "live" / "signal_runner.py").read_text(encoding="utf-8")
    assert "/api/v1/" not in runner_src
    assert signal_runner.OpenAlgoClient is OpenAlgoAdapter


def test_check_token_accepts_a_session_and_rejects_a_bad_key():
    post, calls = _record({
        "/api/v1/ping": {"status": "success", "data": {"broker": "upstox", "message": "pong"}},
    })
    ok = _adapter(post).check_token()
    assert ok["valid"] is True
    assert ok["broker"] == "upstox"
    assert ok["message"] == "pong"
    assert calls == [("http://127.0.0.1:5000/api/v1/ping", {"apikey": "test-key"})]

    def denied(url, json=None, timeout=None):
        return _Resp(403, {"status": "error", "message": "Invalid openalgo api key"})

    bad = _adapter(denied).check_token()
    assert bad["valid"] is False
    assert "Invalid openalgo api key" in bad["error"]

    def boom(url, json=None, timeout=None):
        raise AssertionError("blank key must not call HTTP")

    offline = OpenAlgoAdapter("http://127.0.0.1:5000", "", post_fn=boom).check_token()
    assert offline["valid"] is False
    assert "required" in offline["error"].lower()


def test_funds_quotes_orderbook_and_positionbook_use_strict_bodies():
    post, calls = _record({
        "/api/v1/funds": {"status": "success", "data": {"availablecash": "1000"}},
        "/api/v1/quotes": {"status": "success", "data": {"ltp": 100.5, "oi": 0}},
        "/api/v1/orderbook": {"status": "success", "data": [{"orderid": "1"}]},
        "/api/v1/positionbook": {"status": "success", "data": []},
    })
    adapter = _adapter(post)
    assert adapter.funds()["data"]["availablecash"] == "1000"
    quote = adapter.quotes("NIFTY", "NSE_INDEX")
    assert quote["data"]["ltp"] == 100.5
    assert adapter.orderbook()["status"] == "success"
    assert adapter.positionbook()["data"] == []

    assert calls[0] == ("http://127.0.0.1:5000/api/v1/funds", {"apikey": "test-key"})
    assert calls[1][0] == "http://127.0.0.1:5000/api/v1/quotes"
    assert calls[1][1] == {"apikey": "test-key", "symbol": "NIFTY", "exchange": "NSE_INDEX"}
    assert calls[2][0].endswith("/api/v1/orderbook")
    assert set(calls[2][1]) == {"apikey"}
    assert calls[3][0].endswith("/api/v1/positionbook")
    assert set(calls[3][1]) == {"apikey"}


def test_history_is_optional_and_sends_only_schema_keys():
    post, calls = _record({
        "/api/v1/history": {"status": "success", "data": []},
    })
    body = _adapter(post).history(
        "RELIANCE",
        "NSE",
        interval="15m",
        start_date="2024-01-02",
        end_date="2024-01-05",
    )
    assert body["status"] == "success"
    url, payload = calls[0]
    assert url == "http://127.0.0.1:5000/api/v1/history"
    assert set(payload) == {"apikey", "symbol", "exchange", "interval", "start_date", "end_date"}
    assert payload["interval"] == "15m"
    assert payload["start_date"] == "2024-01-02"
    assert payload["end_date"] == "2024-01-05"


def test_option_symbol_resolves_nifty_and_sensex_atm_steps():
    assert option_strike_offset(0, "CE") == "ATM"
    assert option_strike_offset(2, "CE") == "OTM2"
    assert option_strike_offset(-1, "CE") == "ITM1"
    assert option_strike_offset(1, "PE") == "ITM1"
    assert option_strike_offset(-2, "pe") == "OTM2"

    seen: list[dict] = []

    def post(url, json=None, timeout=None):
        seen.append(dict(json or {}))
        assert url.endswith("/api/v1/optionsymbol")
        return _Resp(
            200,
            {
                "status": "success",
                "symbol": "NIFTY16DEC2624000CE",
                "exchange": "NFO" if json["underlying"] == "NIFTY" else "BFO",
                "lotsize": 65,
                "underlying_ltp": 24000,
            },
        )

    adapter = _adapter(post)
    nifty = adapter.resolve_option_symbol(
        "nifty", "ce", strike_offset=2, expiry_date="16DEC26"
    )
    sensex = adapter.resolve_option_symbol("SENSEX", "PE", strike_offset=-2)
    atm = adapter.resolve_option_symbol("NIFTY", "CE", strike_offset=0)

    assert nifty["symbol"].startswith("NIFTY")
    assert nifty["requested_offset"] == "OTM2"
    assert sensex["exchange"] == "BFO"
    assert sensex["requested_offset"] == "OTM2"
    assert atm["requested_offset"] == "ATM"

    assert set(seen[0]) == {
        "apikey",
        "underlying",
        "exchange",
        "expiry_date",
        "offset",
        "option_type",
    }
    assert seen[0]["underlying"] == "NIFTY"
    assert seen[0]["exchange"] == "NSE_INDEX"
    assert seen[0]["offset"] == "OTM2"
    assert seen[0]["option_type"] == "CE"
    assert seen[0]["expiry_date"] == "16DEC26"
    assert "strike_int" not in seen[0]

    assert set(seen[1]) == {"apikey", "underlying", "exchange", "offset", "option_type"}
    assert seen[1]["underlying"] == "SENSEX"
    assert seen[1]["exchange"] == "BSE_INDEX"
    assert seen[1]["offset"] == "OTM2"
    assert seen[1]["option_type"] == "PE"

    with pytest.raises(OpenAlgoAdapterError):
        adapter.resolve_option_symbol("BANKNIFTY", "CE", strike_offset=0)
    with pytest.raises(OpenAlgoAdapterError):
        adapter.resolve_option_symbol("NIFTY", "CE", strike_offset=51)


def test_place_modify_and_cancel_order_bodies():
    post, calls = _record({
        "/api/v1/placeorder": {"status": "success", "orderid": "P1"},
        "/api/v1/modifyorder": {"status": "success", "orderid": "P1"},
        "/api/v1/cancelorder": {"status": "success", "orderid": "P1"},
    })
    adapter = _adapter(post)
    placed = adapter.place_order("RELIANCE", "NSE", "BUY", 1, pricetype="MARKET")
    assert placed["orderid"] == "P1"
    modified = adapter.modify_order(
        orderid="P1",
        symbol="RELIANCE",
        exchange="NSE",
        action="BUY",
        quantity=2,
        product="CNC",
        pricetype="LIMIT",
        price=16.5,
        trigger_price=0,
        disclosed_quantity=0,
        strategy="QuantDesk",
    )
    assert modified["status"] == "success"
    cancelled = adapter.cancel_order("P1", strategy="QuantDesk")
    assert cancelled["orderid"] == "P1"

    place_url, place_body = calls[0]
    assert place_url.endswith("/api/v1/placeorder")
    assert set(place_body) == {
        "apikey",
        "strategy",
        "symbol",
        "action",
        "exchange",
        "pricetype",
        "product",
        "quantity",
    }
    assert place_body["quantity"] == "1"

    modify_url, modify_body = calls[1]
    assert modify_url.endswith("/api/v1/modifyorder")
    assert set(modify_body) == {
        "apikey",
        "orderid",
        "strategy",
        "symbol",
        "action",
        "exchange",
        "pricetype",
        "product",
        "quantity",
        "price",
        "trigger_price",
        "disclosed_quantity",
    }
    assert modify_body["quantity"] == 2
    assert modify_body["price"] == 16.5
    assert modify_body["trigger_price"] == 0
    assert modify_body["disclosed_quantity"] == 0

    cancel_url, cancel_body = calls[2]
    assert cancel_url.endswith("/api/v1/cancelorder")
    assert cancel_body == {"apikey": "test-key", "orderid": "P1", "strategy": "QuantDesk"}


def test_confirm_analyzer_mode_reads_status_and_does_not_toggle():
    post, calls = _record({
        "/api/v1/analyzer": {"status": "success", "data": {"analyze_mode": True, "mode": "analyze"}},
    })
    confirmed = _adapter(post).confirm_analyzer_mode()
    assert confirmed["confirmed"] is True
    assert confirmed["paper_allowed"] is True
    assert confirmed["analyzer_active"] is True
    assert calls[0][0].endswith("/api/v1/analyzer")
    assert set(calls[0][1]) == {"apikey"}
    assert not any("toggle" in url for url, _ in calls)

    post_live, live_calls = _record({
        "/api/v1/analyzer": {"status": "success", "data": {"analyze_mode": False, "mode": "live"}},
    })
    live = _adapter(post_live).confirm_analyzer_mode()
    assert live["confirmed"] is False
    assert live["paper_allowed"] is False
    assert live["mode"] == "live"
    assert not any("toggle" in url for url, _ in live_calls)
    assert "mode" not in live_calls[0][1]


def test_analyzer_status_reads_sandbox_mode_and_does_not_toggle():
    post, calls = _record({
        "/api/v1/analyzer": {"status": "success", "data": {"analyze_mode": True, "mode": "analyze"}},
    })
    status = _adapter(post).analyzer_status()
    assert status["analyzer_active"] is True
    assert status["mode"] == "analyze"
    assert calls[0][0].endswith("/api/v1/analyzer")
    assert set(calls[0][1]) == {"apikey"}
    assert not any(url.endswith("/analyzer/toggle") for url, _ in calls)


def test_whole_account_close_is_refused_and_symbol_exit_is_one_order():
    calls: list[str] = []

    def post(url, json=None, timeout=None):
        calls.append(url)
        if "closeposition" in url:
            raise AssertionError("account-wide closeposition was called")
        if url.endswith("/positionbook"):
            return _Resp(
                200,
                {
                    "status": "success",
                    "data": [
                        {"symbol": "NIFTY16DEC2624000CE", "exchange": "NFO", "product": "MIS", "quantity": "65"},
                        {"symbol": "SENSEX16DEC2678000PE", "exchange": "BFO", "product": "MIS", "quantity": "-20"},
                    ],
                },
            )
        if url.endswith("/placeorder"):
            return _Resp(200, {"status": "success", "orderid": "C1"})
        return _Resp(200, {"status": "success"})

    adapter = _adapter(post)
    with pytest.raises(OpenAlgoAdapterError, match="symbol"):
        adapter.close_position("QuantDesk")
    for banned in ("*", "ALL", "ACCOUNT"):
        with pytest.raises(OpenAlgoAdapterError, match="refus"):
            adapter.close_position(symbol=banned, exchange="NFO")
    with pytest.raises(OpenAlgoAdapterError, match="closeposition"):
        adapter._post_json(ACCOUNT_CLOSE_ENDPOINT, {"apikey": "test-key", "strategy": "QuantDesk"})
    assert calls == []

    result = adapter.close_position(
        "QuantDesk",
        symbol="NIFTY16DEC2624000CE",
        exchange="NFO",
        product="MIS",
    )
    assert result["status"] == "success"
    assert result["closed"] == 1
    assert any(url.endswith("/positionbook") for url in calls)
    assert any(url.endswith("/placeorder") for url in calls)
    assert not any("closeposition" in url for url in calls)


def test_api_key_is_not_logged(caplog):
    def post(url, json=None, timeout=None):
        return _Resp(500, {"status": "error", "message": "broker down"})

    adapter = _adapter(post)
    with caplog.at_level(logging.DEBUG):
        adapter.quotes("NIFTY", "NSE_INDEX")
        adapter.search("NIFTY", exchange="NFO")
        adapter.check_token()
    assert "test-key" not in caplog.text


def test_blueprint_exposes_the_adapter_and_pinned_version(monkeypatch):
    import sys
    from types import SimpleNamespace

    built = openalgo_execution_adapter(
        "http://127.0.0.1:5000",
        "test-key",
        post_fn=lambda *a, **kw: _Resp(200, {"status": "success", "data": {}}),
    )
    assert isinstance(built, OpenAlgoAdapter)
    assert built.api_key == "test-key"

    routes: dict[tuple[str, tuple[str, ...]], object] = {}

    class _FakeBlueprint:
        def __init__(self, name, import_name, url_prefix=""):
            self.url_prefix = url_prefix

        def route(self, rule, methods=None):
            def dec(fn):
                routes[(rule, tuple(methods or ("GET",)))] = fn
                return fn

            return dec

    fake_flask = SimpleNamespace(
        Blueprint=_FakeBlueprint,
        jsonify=lambda obj: obj,
        request=SimpleNamespace(get_json=lambda silent=True: None),
    )
    monkeypatch.setitem(sys.modules, "flask", fake_flask)
    from quantdesk.integrations.openalgo_blueprint import create_openalgo_blueprint

    create_openalgo_blueprint()
    body, code = routes[("/health", ("GET",))]()
    assert code == 200
    assert body["status"] == "ok"
    assert body["openalgo_api_version"] == "2.0.4.2"
