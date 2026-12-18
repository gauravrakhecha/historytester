"""OpenAlgo multi-broker gateway: intervals, live search, login URL, and downloader filtering."""
from __future__ import annotations

import ast
import datetime as dt
import json
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest
import requests

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_KEY = "oa-gateway-fixture-key"


def _run_coro_sync(coro):
    try:
        while True:
            coro.send(None)
    except StopIteration as stop:
        return stop.value


class _Resp:
    def __init__(self, status_code: int, payload: dict):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


def _isolate_db(tmp_path: Path, monkeypatch) -> None:
    from quantdesk import config as C
    from quantdesk.core import db as db_mod
    from quantdesk.core import settings_repo

    db_path = tmp_path / "gateway.db"
    monkeypatch.setattr(C, "DB_FILE", str(db_path))
    monkeypatch.setattr(db_mod, "DB_FILE", str(db_path))
    monkeypatch.setattr(db_mod, "_initialised", False)
    monkeypatch.setattr(settings_repo, "_cache", None)
    db_mod.init_db()


def _visible_ui_text(at) -> str:
    """Widget labels and messages. Password values are not part of the rendered text."""
    chunks: list[str] = []
    for scope in (at, at.sidebar):
        for group in ("caption", "markdown", "success", "error", "warning", "info", "text", "title"):
            for el in getattr(scope, group, []) or []:
                chunks.append(str(getattr(el, "value", "") or ""))
        for el in list(getattr(scope, "button", []) or []):
            chunks.append(str(getattr(el, "label", "") or ""))
        for el in list(getattr(scope, "link_button", []) or []):
            chunks.append(str(getattr(el, "label", "") or ""))
            chunks.append(str(getattr(el, "url", "") or ""))
    return "\n".join(chunks)


def _link_urls(at) -> list[str]:
    urls = []
    for scope in (at, at.sidebar):
        for el in list(getattr(scope, "link_button", []) or []):
            urls.append(str(getattr(el, "url", "") or ""))
    return urls


# ---------------------------------------------------------------------------
# Intervals
# ---------------------------------------------------------------------------

_SAMPLE_INTERVALS = {
    "status": "success",
    "data": {
        "seconds": ["5s"],
        "minutes": ["1m", "3m", "5m", "15m", "30m", "60m"],
        "hours": ["1h", "2h"],
        "days": ["D"],
        "weeks": ["W"],
        "months": ["M"],
    },
}


def test_fetch_openalgo_intervals_maps_and_round_trips(monkeypatch):
    from quantdesk.brokers import openalgo as oa

    sent: list[tuple[str, dict]] = []

    def fake_post(url, json=None, timeout=None):
        sent.append((url, dict(json or {})))
        assert timeout == 5.0
        return _Resp(200, _SAMPLE_INTERVALS)

    monkeypatch.setattr(oa.requests, "post", fake_post)
    ok, labels, info = oa.fetch_openalgo_intervals("http://127.0.0.1:5000/", FIXTURE_KEY)
    assert ok is True
    assert sent == [("http://127.0.0.1:5000/api/v1/intervals", {"apikey": FIXTURE_KEY})]
    assert labels == [
        "5Second",
        "1Minute",
        "3Minute",
        "5Minute",
        "15Minute",
        "30Minute",
        "1Hour",
        "2Hour",
        "1Day",
        "1Week",
        "1Month",
    ]
    assert labels.count("1Hour") == 1
    expected = {
        "5Second": "5s",
        "1Minute": "1m",
        "3Minute": "3m",
        "5Minute": "5m",
        "15Minute": "15m",
        "30Minute": "30m",
        "1Hour": "1h",
        "2Hour": "2h",
        "1Day": "D",
        "1Week": "W",
        "1Month": "M",
    }
    for label, code in expected.items():
        assert oa._normalize_interval(label) == code
        assert oa.openalgo_interval_label(code) == label
    assert FIXTURE_KEY not in json.dumps(info)
    assert "apikey" not in info


@pytest.mark.parametrize(
    ("label", "code"),
    [
        ("1 Minute", "1m"),
        ("Day", "D"),
        ("15 Minute", "15m"),
        ("60 minute", "1h"),
        ("1 hour", "1h"),
        ("week", "W"),
        ("month", "M"),
        ("10Minute", "10m"),
        ("60Minute", "1h"),
    ],
)
def test_legacy_interval_labels_still_normalize(label, code):
    from quantdesk.brokers.openalgo import _normalize_interval

    assert _normalize_interval(label) == code


def test_unknown_interval_code_is_preserved():
    from quantdesk.brokers.openalgo import _normalize_interval, labels_from_intervals_payload, openalgo_interval_label

    payload = {"status": "success", "data": {"minutes": ["7m"], "hours": [], "days": ["2d"]}}
    labels = labels_from_intervals_payload(payload)
    assert "7Minute" in labels
    assert "2d" in labels
    assert openalgo_interval_label("7m") == "7Minute"
    assert _normalize_interval("7Minute") == "7m"
    assert _normalize_interval("2d") == "2d"


def test_fetch_openalgo_intervals_failures_do_not_raise(monkeypatch):
    from quantdesk.brokers import openalgo as oa

    monkeypatch.setattr(
        oa.requests,
        "post",
        lambda *a, **k: (_ for _ in ()).throw(requests.exceptions.ConnectionError("refused")),
    )
    ok, labels, info = oa.fetch_openalgo_intervals("http://127.0.0.1:9", FIXTURE_KEY, timeout=0.2)
    assert ok is False and labels == []
    assert FIXTURE_KEY not in json.dumps(info)

    monkeypatch.setattr(
        oa.requests,
        "post",
        lambda *a, **k: _Resp(500, {"status": "error", "message": f"nope {FIXTURE_KEY}"}),
    )
    ok, labels, info = oa.fetch_openalgo_intervals("http://127.0.0.1:5000", FIXTURE_KEY)
    assert ok is False and labels == []
    assert FIXTURE_KEY not in json.dumps(info)
    assert "***" in json.dumps(info)

    monkeypatch.setattr(
        oa.requests,
        "post",
        lambda *a, **k: _Resp(200, {"status": "success", "data": {"seconds": [], "minutes": [], "hours": [], "days": [], "weeks": [], "months": []}}),
    )
    ok, labels, info = oa.fetch_openalgo_intervals("http://127.0.0.1:5000", FIXTURE_KEY)
    assert ok is False and labels == []
    assert "no supported" in str(info.get("message", "")).lower()

    monkeypatch.setattr(oa.requests, "post", lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not post")))
    ok, labels, info = oa.fetch_openalgo_intervals("http://127.0.0.1:5000", "  ")
    assert ok is False and labels == []
    assert FIXTURE_KEY not in json.dumps(info)


def test_interval_cache_is_keyed_by_hash_and_refreshes(monkeypatch):
    from quantdesk.brokers import openalgo as oa

    oa.clear_openalgo_gateway_cache()
    calls = {"n": 0}

    def fake(host, key, timeout=5.0):
        calls["n"] += 1
        assert key == FIXTURE_KEY
        return True, ["1Minute", "1Day"], {"status": "success", "broker": "upstox"}

    monkeypatch.setattr(oa, "fetch_openalgo_intervals", fake)
    ok, labels, info = oa.get_cached_openalgo_intervals("http://127.0.0.1:5000/", FIXTURE_KEY, now=1_000)
    again = oa.get_cached_openalgo_intervals("http://127.0.0.1:5000", FIXTURE_KEY, now=1_100)
    assert ok is True
    assert labels == ["1Minute", "1Day"]
    assert again[1] == labels
    assert calls["n"] == 1
    assert FIXTURE_KEY not in oa.openalgo_cache_id("http://127.0.0.1:5000", FIXTURE_KEY)
    assert FIXTURE_KEY not in json.dumps(info)
    dumped = json.dumps(oa._INTERVAL_CACHE)
    assert FIXTURE_KEY not in dumped

    oa.get_cached_openalgo_intervals("http://127.0.0.1:5000", FIXTURE_KEY, refresh=True, now=1_200)
    assert calls["n"] == 2
    oa.get_cached_openalgo_intervals("http://127.0.0.1:5000", FIXTURE_KEY, now=1_200 + oa._INTERVAL_TTL_SECONDS + 5)
    assert calls["n"] == 3
    oa.clear_openalgo_gateway_cache()


def test_describe_openalgo_intervals_filters_and_falls_back():
    from quantdesk.brokers.openalgo import DEFAULT_DOWNLOADER_INTERVALS, describe_openalgo_intervals

    live = describe_openalgo_intervals("OpenAlgo", ["1Minute", "5Minute", "1Day"], "upstox", fetch_ok=True)
    assert live["live"] is True
    assert live["fallback"] is False
    assert live["options"] == ["1Minute", "5Minute", "1Day"]
    assert live["caption"] == "Supported intervals for upstox via OpenAlgo"

    offline = describe_openalgo_intervals("OpenAlgo", [], "upstox", fetch_ok=False)
    assert offline["live"] is False
    assert offline["fallback"] is True
    assert offline["options"] == list(DEFAULT_DOWNLOADER_INTERVALS)
    assert "default interval list" in offline["caption"]

    empty = describe_openalgo_intervals("OpenAlgo", [], "dhan", fetch_ok=True)
    assert empty["fallback"] is True
    assert empty["options"] == ["1 Minute", "Day", "Custom (Minutes)"]

    native = describe_openalgo_intervals("Upstox", ["1Minute"], "upstox", fetch_ok=True)
    assert native["options"] == ["1 Minute", "Day", "Custom (Minutes)"]
    assert native["caption"] == ""
    assert native["live"] is False


# ---------------------------------------------------------------------------
# Symbol search
# ---------------------------------------------------------------------------

_SEARCH_ROWS = [
    {
        "symbol": "RELIANCE",
        "brsymbol": "RELIANCE",
        "name": "RELIANCE INDUSTRIES LTD",
        "exchange": "NSE",
        "brexchange": "NSE",
        "token": "2885",
        "instrumenttype": "EQ",
        "lotsize": 1,
        "tick_size": 0.05,
        "expiry": "",
        "strike": -1,
    },
    {
        "symbol": "NIFTY28DEC2424000CE",
        "brsymbol": "NIFTY24DEC24000CE",
        "name": "NIFTY",
        "exchange": "NFO",
        "brexchange": "NFO",
        "token": "99901",
        "instrumenttype": "CE",
        "lotsize": 25,
        "tick_size": 0.05,
        "expiry": "28-DEC-24",
        "strike": 24000,
    },
    {
        "symbol": "TATAMOTORS",
        "brsymbol": "TATAMOTORS",
        "name": "TATA MOTORS LTD",
        "exchange": "BSE",
        "brexchange": "BSE",
        "token": "500570",
        "instrumenttype": "EQ",
        "lotsize": 1,
        "tick_size": 0.05,
    },
    {
        "symbol": "SENSEX24DECFUT",
        "brsymbol": "SENSEX24DECFUT",
        "name": "SENSEX",
        "exchange": "BFO",
        "brexchange": "BFO",
        "token": "88001",
        "instrumenttype": "FUT",
        "lotsize": 10,
        "expiry": "26-DEC-24",
    },
    {
        "symbol": "GOLD",
        "brsymbol": "GOLD",
        "name": "GOLD",
        "exchange": "MCX",
        "brexchange": "MCX",
        "token": "440740",
        "instrumenttype": "",
        "lotsize": 100,
    },
    {
        "symbol": "NIFTY",
        "brsymbol": "NIFTY",
        "name": "NIFTY 50",
        "exchange": "NSE_INDEX",
        "brexchange": "NSE_INDEX",
        "token": "26000",
        "instrumenttype": "INDEX",
    },
    {
        "symbol": "SENSEX",
        "brsymbol": "SENSEX",
        "name": "S&P BSE SENSEX",
        "exchange": "BSE_INDEX",
        "brexchange": "BSE_INDEX",
        "token": "1",
        "instrumenttype": "INDEX",
    },
]


def test_search_openalgo_symbols_normalizes_rows(monkeypatch):
    from quantdesk.brokers import openalgo as oa

    sent: list[dict] = []

    def fake_post(url, json=None, timeout=None):
        sent.append(dict(json or {}))
        assert url.endswith("/api/v1/search")
        assert FIXTURE_KEY not in url
        return _Resp(200, {"status": "success", "data": _SEARCH_ROWS})

    monkeypatch.setattr(oa.requests, "post", fake_post)
    rows = oa.search_openalgo_symbols("http://127.0.0.1:5000/", FIXTURE_KEY, "RELIANCE")
    assert sent == [{"apikey": FIXTURE_KEY, "query": "RELIANCE"}]
    by_exch = {row["openalgo_exchange"]: row for row in rows}
    assert set(by_exch) >= {"NSE", "NFO", "BSE", "BFO", "MCX", "NSE_INDEX", "BSE_INDEX"}

    nse = by_exch["NSE"]
    assert nse["tradingsymbol"] == "RELIANCE"
    assert nse["symbol"] == "RELIANCE"
    assert nse["exchange"] == "NSE"
    assert nse["segment"] == "NSE_EQ"
    assert nse["instrument_key"] == "NSE|2885"
    assert nse["name"] == "RELIANCE INDUSTRIES LTD"
    assert nse["label"] == "RELIANCE [NSE] — RELIANCE INDUSTRIES LTD"
    assert nse["asset_class"] == "Stock"
    assert nse["brsymbol"] == "RELIANCE"

    nfo = by_exch["NFO"]
    assert nfo["tradingsymbol"] == "NIFTY28DEC2424000CE"
    assert nfo["openalgo_exchange"] == "NFO"
    assert nfo["segment"] == "NSE_FO"
    assert nfo["instrument_key"] == "NFO|99901"
    assert nfo["asset_class"] == "Options"
    assert "NIFTY28DEC2424000CE [NFO]" in nfo["label"]
    assert nfo["strike"] == 24000
    assert nfo["expiry"] == "28-DEC-24"

    assert by_exch["BSE"]["label"] == "TATAMOTORS [BSE] — TATA MOTORS LTD"
    assert by_exch["BSE"]["segment"] == "BSE_EQ"
    assert by_exch["BFO"]["asset_class"] == "Futures"
    assert by_exch["BFO"]["segment"] == "BSE_FO"
    assert by_exch["MCX"]["asset_class"] == "Commodity"
    assert by_exch["MCX"]["segment"] == "MCX_FO"
    assert by_exch["NSE_INDEX"]["label"] == "NIFTY [NSE_INDEX] — NIFTY 50"
    assert by_exch["NSE_INDEX"]["asset_class"] == "Index"
    assert by_exch["BSE_INDEX"]["openalgo_exchange"] == "BSE_INDEX"
    assert by_exch["BSE_INDEX"]["asset_class"] == "Index"

    dumped = json.dumps(rows)
    assert FIXTURE_KEY not in dumped


def test_search_openalgo_symbols_offline_returns_empty(monkeypatch):
    from quantdesk.brokers import openalgo as oa

    monkeypatch.setattr(
        oa.requests,
        "post",
        lambda *a, **k: (_ for _ in ()).throw(requests.exceptions.Timeout("slow")),
    )
    assert oa.search_openalgo_symbols("http://127.0.0.1:5000", FIXTURE_KEY, "RELIANCE") == []
    assert oa.search_openalgo_symbols("http://127.0.0.1:5000", FIXTURE_KEY, "   ") == []


def test_match_openalgo_instrument_prefers_exact_nse():
    from quantdesk.brokers.openalgo import match_openalgo_instrument, openalgo_search_hit_to_instrument

    hits = [openalgo_search_hit_to_instrument(row) for row in _SEARCH_ROWS]
    assert match_openalgo_instrument(hits, "NIFTY")["openalgo_exchange"] == "NSE_INDEX"
    assert match_openalgo_instrument(hits, "RELIANCE")["tradingsymbol"] == "RELIANCE"
    assert match_openalgo_instrument(hits, "no-such") is None
    assert match_openalgo_instrument(hits, "") is None


def test_live_search_row_downloads_with_symbol_and_exchange(monkeypatch):
    from quantdesk.brokers import openalgo as oa

    row = oa.openalgo_search_hit_to_instrument(_SEARCH_ROWS[1])
    captured: list[dict] = []

    class _AsyncResp:
        status = 200
        headers = {}

        async def json(self):
            return {"status": "success", "data": []}

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

    class _Session:
        def post(self, url, json=None):
            captured.append(dict(json or {}))
            return _AsyncResp()

    _run_coro_sync(
        oa.fetch_single(
            _Session(),
            row,
            "5Minute",
            dt.date(2024, 12, 2),
            dt.date(2024, 12, 2),
            {"host_url": "http://127.0.0.1:5000/", "api_key": FIXTURE_KEY},
        )
    )
    assert captured == [{
        "apikey": FIXTURE_KEY,
        "symbol": "NIFTY28DEC2424000CE",
        "exchange": "NFO",
        "interval": "5m",
        "start_date": "2024-12-02",
        "end_date": "2024-12-02",
    }]


def test_resolve_instrument_uses_live_search_then_master(monkeypatch):
    from quantdesk.ui import components as C

    live = {
        "tradingsymbol": "CRUDEOIL",
        "symbol": "CRUDEOIL",
        "brsymbol": "CRUDEOILM",
        "name": "CRUDE OIL",
        "exchange": "MCX",
        "openalgo_exchange": "MCX",
        "segment": "MCX_FO",
        "instrument_key": "MCX|1",
        "label": "CRUDEOIL [MCX] — CRUDE OIL",
        "asset_class": "Commodity",
    }

    def fake_search(host, key, query, exchange="", timeout=10.0):
        assert key == FIXTURE_KEY
        if query == "CRUDEOIL":
            return [live]
        return []

    monkeypatch.setattr("quantdesk.brokers.openalgo.search_openalgo_symbols", fake_search)
    master = pd.DataFrame({
        "tradingsymbol": ["RELIANCE"],
        "segment": ["NSE_EQ"],
        "instrument_key": ["NSE_EQ|INE"],
        "name": ["Reliance"],
    })
    auth = {"broker": "OpenAlgo", "host_url": "http://127.0.0.1:5000", "api_key": FIXTURE_KEY}
    picked = C.resolve_instrument_for_download(master, "CRUDEOIL", broker="OpenAlgo", auth_dict=auth)
    assert picked["openalgo_exchange"] == "MCX"
    assert picked["tradingsymbol"] == "CRUDEOIL"

    monkeypatch.setattr("quantdesk.brokers.openalgo.search_openalgo_symbols", lambda *a, **k: [])
    fallback = C.resolve_instrument_for_download(master, "RELIANCE", broker="OpenAlgo", auth_dict=auth)
    assert fallback["instrument_key"] == "NSE_EQ|INE"

    offline = C.resolve_instrument_for_download(master, "RELIANCE", broker="Upstox", auth_dict={})
    assert offline["tradingsymbol"] == "RELIANCE"


# ---------------------------------------------------------------------------
# Login URL and status line
# ---------------------------------------------------------------------------

def test_login_url_and_status_line_hide_the_api_key():
    from quantdesk.brokers.openalgo import format_openalgo_status_line, openalgo_login_url

    assert openalgo_login_url("http://127.0.0.1:5000/") == "http://127.0.0.1:5000/auth/login"
    assert openalgo_login_url("127.0.0.1:5001/") == "http://127.0.0.1:5001/auth/login"
    assert openalgo_login_url(None) == "http://127.0.0.1:5000/auth/login"
    assert FIXTURE_KEY not in openalgo_login_url("http://127.0.0.1:5000")

    assert format_openalgo_status_line(
        {"broker": "upstox", "analyzer_active": True, "mode": "analyze"},
        reachable=True,
        ping_ok=True,
    ) == "Connected · upstox · Paper (Analyzer)"
    assert format_openalgo_status_line(
        {"broker": "zerodha", "analyzer_active": False, "mode": "live"},
        reachable=True,
        ping_ok=True,
    ) == "Connected · zerodha · Live"
    assert format_openalgo_status_line(
        {"broker": "dhan", "analyzer_active": False, "mode": "unknown"},
        reachable=True,
        ping_ok=True,
    ) == "Connected · dhan · Unknown"
    offline = format_openalgo_status_line({}, reachable=False, ping_ok=False)
    assert offline == "Offline · unknown · Unknown"

    leaked = format_openalgo_status_line(
        {"broker": FIXTURE_KEY, "message": f"rejected {FIXTURE_KEY}", "apikey": FIXTURE_KEY},
        reachable=True,
        ping_ok=True,
        secret=FIXTURE_KEY,
    )
    assert FIXTURE_KEY not in leaked
    assert "unknown" in leaked


def test_native_direct_adapters_keep_their_interval_contract():
    upstox = (ROOT / "quantdesk/brokers/upstox.py").read_text(encoding="utf-8")
    zerodha = (ROOT / "quantdesk/brokers/zerodha.py").read_text(encoding="utf-8")
    dhan = (ROOT / "quantdesk/brokers/dhan.py").read_text(encoding="utf-8")
    assert 'v3_interval = "1minute" if interval == "1 Minute" else "day"' in upstox
    assert "def get_expired_contracts" in upstox
    assert "def get_available_expiries" in upstox
    assert 'z_int = "minute" if interval == "1 Minute" else "day"' in zerodha
    assert 'is_intra = interval == "1 Minute"' in dhan

    tree = ast.parse((ROOT / "quantdesk/brokers/openalgo.py").read_text(encoding="utf-8"))
    posts = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "post"
    ]
    assert posts == []


def test_sidebar_login_link_and_check_connection(tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest

    from quantdesk.brokers import openalgo as oa

    _isolate_db(tmp_path, monkeypatch)
    monkeypatch.setattr("quantdesk.ui.components._load_dotenv_if_present", lambda: None)
    monkeypatch.delenv("OPENALGO_API_KEY", raising=False)
    monkeypatch.delenv("OPENALGO_HOST_URL", raising=False)
    oa.clear_openalgo_gateway_cache()

    monkeypatch.setattr(
        oa,
        "ping_openalgo",
        lambda host, key, timeout=5.0: (
            True,
            {"broker": "upstox", "analyzer_active": True, "mode": "analyze", "message": "pong", "latency_ms": 8.0},
        ),
    )
    monkeypatch.setattr(
        oa,
        "fetch_openalgo_intervals",
        lambda *a, **k: (True, ["1Minute", "5Minute", "1Day"], {"status": "success", "broker": "upstox"}),
    )

    script = "from quantdesk.ui.components import render_auth_sidebar\nrender_auth_sidebar()\n"
    at = AppTest.from_string(script, default_timeout=60)
    at.run()
    at.sidebar.radio(key="broker_radio").set_value("OpenAlgo").run()
    at.sidebar.text_input(key="openalgo_host_input").set_value("http://127.0.0.1:5000/").run()
    at.sidebar.text_input(key="openalgo_api_key_input").set_value(FIXTURE_KEY).run()

    urls = _link_urls(at)
    assert any(url == "http://127.0.0.1:5000/auth/login" for url in urls)
    assert any("Open OpenAlgo Login" in label for label in _visible_ui_text(at).splitlines())
    assert FIXTURE_KEY not in _visible_ui_text(at)

    at.sidebar.button(key="openalgo_check_btn").click().run()
    assert not at.exception
    visible = _visible_ui_text(at)
    assert "Connected · upstox · Paper (Analyzer)" in visible
    assert FIXTURE_KEY not in visible
    assert at.session_state["auth_dict"]["broker"] == "OpenAlgo"
    assert at.session_state["auth_dict"]["host_url"] == "http://127.0.0.1:5000"
    assert at.session_state["openalgo_ping_ok"] is True
    cached = at.session_state.get("openalgo_intervals_cache") or {}
    assert cached
    assert FIXTURE_KEY not in json.dumps(cached)


def test_data_hub_status_and_login_hide_the_api_key(tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest

    from quantdesk.ui.pages import data_hub

    _isolate_db(tmp_path, monkeypatch)

    def status(host, key, services_dir=None):
        return {
            "host_url": "http://127.0.0.1:5000",
            "reachable": True,
            "ping_ok": True,
            "latency_ms": 6.5,
            "broker": "zerodha",
            "analyzer_active": False,
            "mode": "live",
            "message": "Connected",
            "sidecar_dir": str(tmp_path / "services" / "openalgo"),
            "sidecar_installed": False,
            "sidecar_running": False,
        }

    monkeypatch.setattr(data_hub, "get_openalgo_status", status)
    monkeypatch.setattr(
        data_hub,
        "get_cached_openalgo_intervals",
        lambda *a, **k: (True, ["1Minute", "1Day"], {"broker": "zerodha"}),
    )
    monkeypatch.setattr(
        data_hub,
        "ping_openalgo",
        lambda *a, **k: (True, {"broker": "zerodha", "analyzer_active": False, "mode": "live", "message": "pong"}),
    )

    script = f"""
from types import SimpleNamespace
from quantdesk.ui.pages.data_hub import _render_openalgo_tab
ctx = SimpleNamespace(
    broker="OpenAlgo",
    auth_dict={{
        "broker": "OpenAlgo",
        "host_url": "http://127.0.0.1:5000",
        "api_key": {FIXTURE_KEY!r},
    }},
    is_authenticated=True,
    master_df=None,
    master_meta=None,
    default_parquet_dir={str(tmp_path)!r},
)
_render_openalgo_tab(ctx)
"""
    at = AppTest.from_string(script, default_timeout=60)
    at.run()
    assert not at.exception
    visible = _visible_ui_text(at)
    assert "Connected · zerodha · Live" in visible
    assert "Supported intervals for zerodha via OpenAlgo" in visible
    assert "http://127.0.0.1:5000/auth/login" in _link_urls(at)
    assert FIXTURE_KEY not in visible
    assert any("Open OpenAlgo Login" in line for line in visible.splitlines())


def _master_frame() -> pd.DataFrame:
    return pd.DataFrame({
        "tradingsymbol": ["RELIANCE"],
        "name": ["Reliance Industries"],
        "segment": ["NSE_EQ"],
        "exchange": ["NSE"],
        "openalgo_exchange": ["NSE"],
        "instrument_type": ["EQ"],
        "instrument_key": ["NSE_EQ|INE002A01018"],
        "label": ["RELIANCE [NSE_EQ] — Reliance Industries"],
        "asset_class": ["Stock"],
    })


def _downloader_script(page: str) -> str:
    return f"""
from types import SimpleNamespace
import pandas as pd
import streamlit as st
from quantdesk.ui.components import build_master_meta
from quantdesk.ui.pages import {page} as page
master = pd.DataFrame({{
    "tradingsymbol": ["RELIANCE"],
    "name": ["Reliance Industries"],
    "segment": ["NSE_EQ"],
    "exchange": ["NSE"],
    "openalgo_exchange": ["NSE"],
    "instrument_type": ["EQ"],
    "instrument_key": ["NSE_EQ|INE002A01018"],
    "label": ["RELIANCE [NSE_EQ] — Reliance Industries"],
    "asset_class": ["Stock"],
}})
st.session_state["openalgo_ping_info"] = {{"broker": "upstox", "analyzer_active": False, "mode": "live"}}
st.session_state["openalgo_ping_ok"] = True
ctx = SimpleNamespace(
    broker="OpenAlgo",
    auth_dict={{
        "broker": "OpenAlgo",
        "host_url": "http://127.0.0.1:5000",
        "api_key": {FIXTURE_KEY!r},
    }},
    is_authenticated=True,
    master_df=master,
    master_meta=build_master_meta(master),
    default_parquet_dir="/tmp/quantdesk-gateway",
)
page.render(ctx)
"""


def test_downloader_interval_widgets_filter_and_fall_back(tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest

    from quantdesk.brokers import openalgo as oa
    from quantdesk.ui import components as C

    _isolate_db(tmp_path, monkeypatch)
    oa.clear_openalgo_gateway_cache()
    monkeypatch.setattr(
        oa,
        "fetch_openalgo_intervals",
        lambda *a, **k: (True, ["1Minute", "15Minute", "1Day"], {"status": "success", "broker": "upstox"}),
    )

    at = AppTest.from_string(_downloader_script("single_instrument"), default_timeout=60)
    at.run()
    assert not at.exception
    interval = at.selectbox(key="single_interval")
    assert list(interval.options) == ["1Minute", "15Minute", "1Day"]
    visible = _visible_ui_text(at)
    assert "Supported intervals for upstox via OpenAlgo" in visible
    assert FIXTURE_KEY not in visible

    oa.clear_openalgo_gateway_cache()
    monkeypatch.setattr(oa, "fetch_openalgo_intervals", lambda *a, **k: (False, [], {"status": "error", "message": "down"}))
    at = AppTest.from_string(_downloader_script("bulk_downloader"), default_timeout=60)
    at.run()
    assert not at.exception
    multi = next(widget for widget in at.multiselect if widget.label == "Intervals to Download")
    assert list(multi.options) == ["1 Minute", "Day", "Custom (Minutes)"]
    assert "default interval list" in _visible_ui_text(at)
    assert FIXTURE_KEY not in _visible_ui_text(at)

    ctx = SimpleNamespace(
        broker="Upstox",
        auth_dict={"broker": "Upstox", "access_token": "upstox-token"},
        master_df=_master_frame(),
    )
    native = C.openalgo_timeframe_state(ctx)
    assert native["options"] == ["1 Minute", "Day", "Custom (Minutes)"]
    assert native["live"] is False

    oa.clear_openalgo_gateway_cache()
    monkeypatch.setattr(
        oa,
        "fetch_openalgo_intervals",
        lambda *a, **k: (True, ["5Minute", "1Day"], {"status": "success", "broker": "dhan"}),
    )
    at = AppTest.from_string(_downloader_script("master_downloader"), default_timeout=60)
    at.run()
    assert not at.exception
    master_tf = at.multiselect(key="master_oa_timeframes")
    assert list(master_tf.options) == ["5Minute", "1Day"]
    assert "Supported intervals for upstox via OpenAlgo" in _visible_ui_text(at)
    assert FIXTURE_KEY not in _visible_ui_text(at)
