"""Regression tests for the 23 live-audit bugs. Synthetic only. No broker calls."""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from quantdesk.backtest.options_premium import select_expiry
from quantdesk.backtest.wfo import walk_forward_efficiency
from quantdesk.data.lake.api import DataLake
from quantdesk.data.lake.ingest import (
    canonical_timeframe,
    infer_symbol_from_path,
    infer_timeframe_from_path,
)
from quantdesk.data.option_premiums import PremiumStore, sync_premiums
from quantdesk.data.resample import resample_dataframe
from quantdesk.research.lab import ResearchLab
from quantdesk.strategy.models import StrategyConfig
from quantdesk.strategy.templates import check_strategy_sanity
from quantdesk.ui.builder_helpers import run_quick_preview
from quantdesk.ui.pages.options_chain import option_type_of
from quantdesk.ui.pages.settings import _blank_slab

ROOT = Path(__file__).resolve().parents[1]
RELIANCE = "INE002A01018"


def _ohlcv(n=40, start="2024-06-06 09:15", freq="min", tz=None, newest_first=False):
    idx = pd.date_range(start, periods=n, freq=freq, tz=tz)
    close = np.linspace(100, 110, n)
    frame = pd.DataFrame(
        {
            "Timestamp": idx,
            "Open": close,
            "High": close + 1,
            "Low": close - 1,
            "Close": close,
            "Volume": 1000,
        }
    )
    if newest_first:
        frame = frame.iloc[::-1].reset_index(drop=True)
    return frame


def _bars_file(path: Path, symbol="RELIANCE", isin=None):
    frame = _ohlcv(8, start="2024-01-02", freq="B")
    if isin:
        frame["isin"] = isin
    frame["symbol"] = symbol
    frame.to_parquet(path, index=False)
    return path


# --- A. Data lake -----------------------------------------------------------
def test_01_symbol_keeps_underscores_and_ingest_registers_isin(tmp_path):
    assert infer_symbol_from_path("FOO_BAR_5Min_2026-01-02.parquet") == "FOO_BAR"
    assert infer_symbol_from_path("RELIANCE_Day_2024-01-01_to_2024-01-10.parquet") == "RELIANCE"

    lake = DataLake(tmp_path / "lake")
    lake.upsert_instrument(RELIANCE, symbol="RELIANCE", name="Reliance")
    folder = tmp_path / "dump"
    folder.mkdir()
    _bars_file(folder / "RELIANCE_Day_2024-01-02.parquet")
    result = lake.ingest.ingest_folder(folder, exchange="NSE")
    assert result["files"] == 1
    bars = lake.load_bars(isins=[RELIANCE])
    assert not bars.empty
    assert set(bars["isin"]) == {RELIANCE}
    inst = lake.instruments()
    assert RELIANCE in set(inst["isin"])
    assert lake.summary()["instruments"] >= 1


def test_02_intraday_filename_is_not_parsed_as_daily():
    assert infer_timeframe_from_path("RELIANCE_5Min_2026-01-02.parquet") == "5m"
    assert infer_timeframe_from_path("/data/day/RELIANCE_15Min_2026-01-02.parquet") == "15m"
    assert infer_timeframe_from_path("RELIANCE_Day_2026-01-02.parquet") == "1d"
    assert infer_timeframe_from_path("RELIANCE_1Hour_2026-01-02.parquet") == "1h"


def test_03_download_log_timeframes_are_canonical(tmp_path):
    assert canonical_timeframe("5Minute") == "5m"
    assert canonical_timeframe("5 Minute") == "5m"
    assert canonical_timeframe("15minute") == "15m"
    assert canonical_timeframe("60Minute") == "1h"
    assert canonical_timeframe("Day") == "1d"

    lake = DataLake(tmp_path / "lake")
    path = tmp_path / "RELIANCE_5Minute_2024-01-02.parquet"
    _ohlcv(10).to_parquet(path, index=False)
    lake.ingest.ingest_download_log(
        [{"file_path": str(path), "symbol": "RELIANCE", "interval": "5Minute",
          "instrument_key": f"NSE_EQ|{RELIANCE}"}],
        exchange="NSE",
    )
    cov = lake.coverage(timeframe="5m")
    assert not cov.empty
    assert set(cov["timeframe"]) == {"5m"}


def test_04_data_lake_page_reruns_after_ingest():
    src = (ROOT / "quantdesk/ui/pages/data_lake.py").read_text(encoding="utf-8")
    assert "st.rerun()" in src
    assert "lake_ingest_flash" in src
    assert "isin_map" in src


# --- B. Options -------------------------------------------------------------
def test_05_resample_accepts_tz_aware_newest_first_upstox_bars():
    raw = _ohlcv(30, tz="Asia/Kolkata", newest_first=True)
    out = resample_dataframe(raw, 5)
    assert len(out) < len(raw)
    assert out["Timestamp"].is_monotonic_increasing
    assert getattr(out["Timestamp"].dt, "tz", None) is None
    # 30 one-minute bars → about 6 five-minute bars, never the original 30.
    assert 4 <= len(out) <= 8


def test_06_premium_store_reads_options_chain_layout(tmp_path):
    expiry = date(2024, 6, 6)
    folder = tmp_path / "NIFTY" / expiry.isoformat() / "1Min"
    folder.mkdir(parents=True)
    frame = _ohlcv(12)
    frame.to_parquet(folder / "NIFTY2460622100CE.parquet", index=False)
    store = PremiumStore(tmp_path)
    loaded = store.read_contract("NIFTY", expiry, 22100, "CE")
    assert loaded is not None
    assert len(loaded) == 12


def test_07_sync_prefers_atm_strikes_and_logs_downloads(tmp_path, monkeypatch):
    logged = []

    def _log(*args, **kwargs):
        logged.append(args)

    monkeypatch.setattr("quantdesk.core.db.log_download", _log)
    candles = []
    for minute in range(8):
        stamp = pd.Timestamp("2024-06-06 09:15") + pd.Timedelta(minutes=minute)
        candles.append([stamp.isoformat(), 10, 12, 9, 11, 5])

    class Fake:
        def expiries(self, instrument_key):
            return ["2024-06-06"]

        def option_contracts(self, instrument_key, expiry):
            rows = []
            for strike in (18000, 18100, 22100, 22150, 26000, 26100):
                rows.append({
                    "instrument_key": f"NSE_FO|{strike}CE",
                    "strike_price": strike,
                    "instrument_type": "CE",
                    "trading_symbol": f"NIFTY{strike}CE",
                })
            return rows

        def historical_candles(self, instrument_key, start, end):
            return candles

    store = PremiumStore(tmp_path)
    stats = sync_premiums(
        store, symbol="NIFTY", instrument_key="NSE_INDEX|Nifty 50", source=Fake(),
        expiry_from="2024-06-01", expiry_to="2024-06-30", max_contracts=2, spot=22120,
    )
    assert stats["written"] == 2
    assert store.read_contract("NIFTY", date(2024, 6, 6), 22100, "CE") is not None
    assert store.read_contract("NIFTY", date(2024, 6, 6), 18000, "CE") is None
    assert logged, "expired-premium sync must write SQLite download-log rows"


def test_08_stock_option_ce_pe_uses_instrument_type_not_substring():
    assert option_type_of({"trading_symbol": "AMBUJACEM 395 PE", "instrument_type": "PE"}) == "PE"
    assert option_type_of({"trading_symbol": "AMBUJACEM 395 PE"}) == "PE"
    assert option_type_of({"trading_symbol": "AMBUJACEM 400 CE"}) == "CE"
    assert option_type_of("AMBUJACEM 395 PE") == "PE"


def test_09_upstox_history_returns_structured_errors():
    src = (ROOT / "quantdesk/brokers/upstox.py").read_text(encoding="utf-8")
    assert "error_or_None" in src or "structured" in src.lower() or ", None" in src
    assert "return c, [], message" in src
    chain = (ROOT / "quantdesk/ui/pages/options_chain.py").read_text(encoding="utf-8")
    assert "Options download failed" in chain
    premiums = (ROOT / "quantdesk/data/option_premiums.py").read_text(encoding="utf-8")
    assert "raise RuntimeError" in premiums


def test_10_holiday_shifted_expiry_is_accepted():
    # Thursday 2024-06-06 is the usual NIFTY weekly; a holiday shift leaves Wednesday.
    shifted = [date(2024, 6, 5), date(2024, 6, 12)]
    assert select_expiry(shifted, date(2024, 6, 4), 0, symbol="NIFTY") == date(2024, 6, 5)
    # Standard weekday still wins when both exist.
    mixed = [date(2024, 6, 6), date(2024, 6, 7)]
    assert select_expiry(mixed, date(2024, 6, 6), 0, symbol="NIFTY") == date(2024, 6, 6)
    assert select_expiry(mixed, date(2024, 6, 6), 0, symbol="SENSEX") == date(2024, 6, 7)


# --- C. Backtester / optimizer / WFO / portfolio / builder ------------------
def test_11_optimizer_params_json_accepts_numpy_scalars():
    from quantdesk.ui.pages.backtester import _json_default

    payload = {"period": np.int64(14), "mult": np.float64(1.5)}
    dumped = json.dumps(payload, default=_json_default)
    loaded = json.loads(dumped)
    assert loaded["period"] == 14
    src = (ROOT / "quantdesk/ui/pages/backtester.py").read_text(encoding="utf-8")
    assert "default=_json_default" in src


def test_12_quantstats_tearsheet_writes_a_real_html_file():
    from quantdesk.viz.charts import quantstats_available, quantstats_tearsheet_html

    if not quantstats_available():
        pytest.skip("quantstats not installed")
    rets = pd.Series(np.linspace(-0.01, 0.02, 40), index=pd.bdate_range("2024-01-01", periods=40))
    html = quantstats_tearsheet_html(rets)
    assert html, "QuantStats tearsheet should return HTML after writing a temp file"
    assert "<html" in html.lower() or "<!doctype" in html.lower() or "Tearsheet" in html
    src = (ROOT / "quantdesk/viz/charts.py").read_text(encoding="utf-8")
    assert "NamedTemporaryFile" in src


def test_13_backtester_persists_results_across_csv_download():
    src = (ROOT / "quantdesk/ui/pages/backtester.py").read_text(encoding="utf-8")
    assert 'st.session_state["bt_single_result"]' in src
    assert "_render_single_result" in src


def test_14_portfolio_multiselect_key_is_scoped_by_folder():
    src = (ROOT / "quantdesk/ui/pages/portfolio_backtester.py").read_text(encoding="utf-8")
    assert 'key=f"pf_files::{folder_key}"' in src


def test_15_portfolio_pine_errors_show_banner():
    src = (ROOT / "quantdesk/ui/pages/portfolio_backtester.py").read_text(encoding="utf-8")
    assert "Portfolio backtest failed" in src
    assert "st.error" in src


def test_16_wfe_is_undefined_when_in_sample_return_is_not_positive():
    assert np.isnan(walk_forward_efficiency(-4.0, -2.0))
    assert np.isnan(walk_forward_efficiency(3.0, 0.0))
    assert np.isnan(walk_forward_efficiency(3.0, -1.0))
    assert walk_forward_efficiency(5.0, 10.0) == pytest.approx(0.5)


def test_17_builder_win_rate_and_tautology():
    cfg = StrategyConfig(
        indicators=[],
        buy_rules=[{"logic": "IF", "var1": "Close", "operator": ">", "var2": "Close", "is_num": False}],
        sell_rules=[{"logic": "IF", "var1": "Close", "operator": "<", "var2": "Open", "is_num": False}],
    )
    issues = check_strategy_sanity(cfg)
    assert any("Close > Close" in msg and "never true" in msg for msg in issues)

    preview = run_quick_preview(cfg)
    assert preview["win_rate_pct"] == preview["win_rate_pct"]  # not NaN
    assert preview["trades"] >= 0
    if preview["trades"] == 0:
        assert preview["win_rate_pct"] == 0.0


# --- D. Research / settings / plotter / pine / chart ------------------------
def test_18_universe_analogs_honour_promoted_only(tmp_path):
    lab = ResearchLab(tmp_path / "rl")
    bars = _ohlcv(80, start="2024-01-02", freq="B")
    bars["symbol"] = ["AAA"] * 40 + ["BBB"] * 40
    # Empty store: both modes return a table (possibly empty analogs) without ignoring the flag.
    off = lab.universe_analogs(bars, promoted_only=False)
    on = lab.universe_analogs(bars, promoted_only=True)
    assert list(off.columns) == list(on.columns) or off.empty or on.empty
    src = (ROOT / "quantdesk/ui/pages/research_lab.py").read_text(encoding="utf-8")
    assert "promoted_only=promoted_only" in src
    lab_src = (ROOT / "quantdesk/research/lab.py").read_text(encoding="utf-8")
    assert "promoted_only=promoted_only" in lab_src


def test_19_single_symbol_store_keeps_symbol(tmp_path):
    lab = ResearchLab(tmp_path / "rl")
    bars = _ohlcv(120, start="2024-01-02 09:15", freq="min")
    result = lab.build_and_store(bars, symbol="NIFTY", promote=False)
    events = result["events"]
    if events is not None and not events.empty and "symbol" in events.columns:
        assert set(events["symbol"].astype(str)) <= {"NIFTY"}
        assert "" not in set(events["symbol"].astype(str))
    src = (ROOT / "quantdesk/research/lab.py").read_text(encoding="utf-8")
    assert "scan_events(bars, spec, symbol=symbol)" in src


def test_20_research_lab_ui_state_and_missing_file():
    src = (ROOT / "quantdesk/ui/pages/research_lab.py").read_text(encoding="utf-8")
    assert 'st.session_state["rl_dna"]' in src
    assert 'st.session_state.pop("rl_events"' in src
    assert "File not found" in src
    assert "No promoted patterns" in src
    assert "rl_flash" in src


def test_21_settings_blank_slabs_and_import_flash():
    assert _blank_slab(float("nan")) == ""
    assert _blank_slab(None) == ""
    assert _blank_slab("nan") == ""
    settings = (ROOT / "quantdesk/ui/pages/settings.py").read_text(encoding="utf-8")
    rules = (ROOT / "quantdesk/ui/pages/settings_rules.py").read_text(encoding="utf-8")
    assert "qd_charge_flash" in settings
    assert "qd_instr_flash" in rules
    assert "qd_settings_flash" in rules


def test_22_plotter_and_pine_editor_keep_state():
    plotter = (ROOT / "quantdesk/ui/pages/plotter.py").read_text(encoding="utf-8")
    pine = (ROOT / "quantdesk/ui/pages/pine_editor.py").read_text(encoding="utf-8")
    assert 'st.session_state["plotter_sheet"]' in plotter
    assert "st.rerun()" in pine
    assert "pine_save_flash" in pine


def test_23_chart_terminal_gross_and_net_share_equity_basis():
    src = (ROOT / "quantdesk/ui/pages/chart_terminal.py").read_text(encoding="utf-8")
    assert "gross_return_pct" in src
    assert 'sm.get("return_pct")' in src
    assert "total_charges / init_cash" in src
