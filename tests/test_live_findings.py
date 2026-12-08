"""Live-test follow-ups: corp-action merge, holidays, catalog identity, DP in the equity curve."""
from __future__ import annotations

import datetime as dt

import numpy as np
import pandas as pd
import pytest

from quantdesk.costs.india import charges_for_trades, make_fee_model
from quantdesk.data.catalog import (
    canonical_interval_label,
    dataset_choice_label,
    first_missing_trading_day,
    merge_ohlcv_frames,
    rename_range_filename,
)
from quantdesk.data.quality import load_nse_holidays, validate
from quantdesk.data.resample import resample_dataframe


def _isolate(tmp_path, monkeypatch):
    from quantdesk import config as cfg
    from quantdesk.core import db as db_mod
    from quantdesk.core import settings_repo

    monkeypatch.setattr(cfg, "DB_FILE", str(tmp_path / "live.db"))
    monkeypatch.setattr(db_mod, "DB_FILE", str(tmp_path / "live.db"))
    monkeypatch.setattr(db_mod, "_initialised", False)
    monkeypatch.setattr(settings_repo, "_cache", None)
    db_mod.init_db()
    settings_repo.save({"save_format": "Parquet only", "csv_data_dir": ""})


def test_2026_nse_holidays_match_the_equity_circular():
    load_nse_holidays.cache_clear()
    holidays = load_nse_holidays()
    for day in (
        "2026-01-15", "2026-03-03", "2026-03-26", "2026-03-31", "2026-05-28", "2026-06-26",
        "2026-01-26", "2026-04-03", "2026-12-25",
    ):
        assert dt.date.fromisoformat(day) in holidays
    for day in ("2026-02-15", "2026-03-04", "2026-03-21", "2026-04-01", "2026-08-28"):
        assert dt.date.fromisoformat(day) not in holidays
    # A fetched-empty weekday is not a hole the next top-up must rewind to.
    present = pd.DataFrame({
        "Timestamp": [pd.Timestamp("2026-03-02"), pd.Timestamp("2026-03-05")],
        "Open": [1, 1], "High": [1, 1], "Low": [1, 1], "Close": [1, 1], "Volume": [1, 1],
    })
    assert first_missing_trading_day(present, dt.date(2026, 3, 5)) == dt.date(2026, 3, 4)
    assert first_missing_trading_day(
        present, dt.date(2026, 3, 5), known_empty={dt.date(2026, 3, 4)},
    ) is None


def test_closing_auction_bars_stay_valid():
    """NSE closing auction (15:30–15:40) bars exist from 2026-12-07 and are not bad data."""
    ts = pd.Timestamp("2026-12-07 15:35")
    df = pd.DataFrame({
        "Timestamp": [pd.Timestamp("2026-12-07 15:29"), ts],
        "Open": [100.0, 101.0], "High": [102.0, 102.0], "Low": [99.0, 100.0],
        "Close": [101.0, 101.5], "Volume": [10, 10],
    })
    report = validate(df)
    assert report["bad_ohlc_count"] == 0
    out = resample_dataframe(df, 5)
    # The 15:35 auction print is binned with that session, and its close is kept.
    assert float(out["Close"].iloc[-1]) == pytest.approx(101.5)
    assert pd.to_datetime(out["Timestamp"]).max() >= pd.Timestamp("2026-12-07 15:29")
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from quantdesk.strategy.openalgo_export import generate_openalgo_script
    from quantdesk.strategy.templates import get_template

    script = generate_openalgo_script(get_template("Golden Cross"), symbol="RELIANCE", exchange="NSE")
    assert '<= "15:40"' in script or "<= \"15:40\"" in script
    assert "15:29" not in script.split("outside IST market session")[-1][:80]
    # The generated checker accepts a clock inside the auction.
    assert "09:15" in script and "15:40" in script
    _ = datetime.now(ZoneInfo("Asia/Kolkata"))


def test_merge_keeps_existing_dividend_and_fills_zero():
    old = pd.DataFrame({
        "Timestamp": [pd.Timestamp("2026-06-05"), pd.Timestamp("2026-06-04")],
        "Open": [10.0, 10.0], "High": [11.0, 11.0], "Low": [9.0, 9.0],
        "Close": [10.5, 10.2], "Volume": [1, 1],
        "Dividend": [6.0, 0.0], "Rights_Premium": [1.5, 0.0],
    })
    new = pd.DataFrame({
        "Timestamp": [pd.Timestamp("2026-06-05"), pd.Timestamp("2026-06-08")],
        "Open": [10.0, 12.0], "High": [11.0, 12.0], "Low": [9.0, 11.0],
        "Close": [10.8, 12.0], "Volume": [2, 2],
    })
    merged = merge_ohlcv_frames(old, new)
    row = merged[merged["Timestamp"] == pd.Timestamp("2026-06-05")].iloc[0]
    assert float(row["Dividend"]) == pytest.approx(6.0)
    assert float(row["Rights_Premium"]) == pytest.approx(1.5)
    assert float(row["Close"]) == pytest.approx(10.8)  # refreshed OHLC
    fresh = merged[merged["Timestamp"] == pd.Timestamp("2026-06-08")].iloc[0]
    assert float(fresh["Dividend"]) == 0.0
    assert not merged["Dividend"].isna().any()
    assert not merged["Rights_Premium"].isna().any()


def test_top_up_reuses_corp_flag_broker_interval_name_and_empty_days(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    from quantdesk.brokers.downloader import DownloadResult
    from quantdesk.core import db
    from quantdesk.data.catalog import build_catalog_df, top_up_entry
    from quantdesk.data.loader import load_ohlcv
    from quantdesk.data.saver import save_frame

    seen = {"apply": None, "broker": None, "starts": []}

    def fake_download(broker, row, interval, start, end, auth, progress_cb=None, apply_corp_actions=False):
        seen["apply"] = apply_corp_actions
        seen["broker"] = broker
        seen["starts"].append(start)
        if seen.get("empty_once") and start <= dt.date(2024, 1, 5) <= end:
            frame = _bars(start, end, skip={dt.date(2024, 1, 5)})
        else:
            frame = _bars(start, end, skip=set())
        return DownloadResult(frame, [], start, end)

    monkeypatch.setattr("quantdesk.data.catalog.run_async_download", fake_download)

    # Dividend preserved even though the re-fetch has no corp columns, and the flag is reused.
    path = tmp_path / "RELIANCE_Day_2024-01-02_2024-01-04.parquet"
    seed = pd.DataFrame({
        "Timestamp": pd.to_datetime(["2024-01-02", "2024-01-03", "2024-01-04"]),
        "Open": [1, 1, 1], "High": [2, 2, 2], "Low": [1, 1, 1], "Close": [1, 1, 1], "Volume": [1, 1, 1],
        "Dividend": [0.0, 0.0, 6.0], "Rights_Premium": [0.0, 0.0, 0.0],
    })
    save_frame(seed, path, base_dir=str(tmp_path), csv_dir="")
    db.log_download(
        "Upstox", "RELIANCE", "NSE_EQ|INE", "Day", "2024-01-02", "2024-01-04", str(path),
        corp_actions=1,
    )
    row = {
        "broker": "Upstox", "symbol": "RELIANCE", "instrument_key": "NSE_EQ|INE",
        "interval": "Day", "actual_end": dt.date(2024, 1, 4), "file_path": str(path),
        "corp_actions": 1,
    }
    # Caller passes False (Data Hub's old session default). The stored flag wins.
    healed = top_up_entry(
        row, dt.date(2024, 1, 8), {"broker": "Upstox", "access_token": "t"},
        parquet_dir=str(tmp_path), csv_dir="", apply_corp_actions=False,
    )
    assert seen["apply"] is True
    assert seen["broker"] == "Upstox"
    assert healed["file_path"].endswith("2024-01-08.parquet")
    assert not path.exists()
    merged = load_ohlcv(healed["file_path"])
    div = merged[merged["Timestamp"] == pd.Timestamp("2024-01-04")]["Dividend"].iloc[0]
    assert float(div) == pytest.approx(6.0)
    assert not merged["Dividend"].isna().any()

    # OpenAlgo dataset is not re-logged as Upstox.
    skipped = top_up_entry(
        {**row, "broker": "OpenAlgo", "file_path": healed["file_path"]},
        dt.date(2024, 1, 8), {"broker": "Upstox", "access_token": "t"},
        parquet_dir=str(tmp_path), csv_dir="",
    )
    assert skipped["skipped"] is True
    assert "OpenAlgo" in skipped["message"] and "Upstox" in skipped["message"]

    # Interval labels and file paths collapse to one catalog row.
    other = tmp_path / "RELIANCE_15Minute_2024-01-02_2024-01-04.parquet"
    save_frame(seed.drop(columns=["Dividend", "Rights_Premium"]), other, base_dir=str(tmp_path), csv_dir="")
    db.log_download("Upstox", "RELIANCE", "NSE_EQ|INE", "15 Minute", "2024-01-02", "2024-01-04", str(other))
    db.log_download("Upstox", "RELIANCE", "NSE_EQ|INE", "15Minute", "2024-01-02", "2024-01-04", str(other))
    catalog = build_catalog_df()
    fifteen = catalog[(catalog["symbol"] == "RELIANCE") & (catalog["interval"] == "15Minute")]
    assert len(fifteen) == 1
    assert canonical_interval_label("15 Minute") == "15Minute"
    label = dataset_choice_label(fifteen.iloc[0])
    assert "RELIANCE" in label and "15Minute" in label and "Upstox" in label and str(other) in label

    # One log row for the day file after a second top-up that adds nothing new.
    again = top_up_entry(
        {**row, "file_path": healed["file_path"], "actual_end": dt.date(2024, 1, 8)},
        dt.date(2024, 1, 8), {"broker": "Upstox", "access_token": "t"},
        parquet_dir=str(tmp_path), csv_dir="",
    )
    assert again["added_rows"] == 0
    with db.connect() as conn:
        n = conn.execute(
            "SELECT COUNT(*) FROM downloads_log WHERE symbol='RELIANCE' AND interval='Day'"
        ).fetchone()[0]
    assert n == 1

    # A weekday the feed returned empty is not rewound to on the next top-up.
    seen["empty_once"] = True
    seen["starts"].clear()
    gap_path = tmp_path / "TCS_Day_2024-01-02_2024-01-10.parquet"
    gap_seed = _bars(dt.date(2024, 1, 2), dt.date(2024, 1, 10), skip={dt.date(2024, 1, 5)})
    save_frame(gap_seed, gap_path, base_dir=str(tmp_path), csv_dir="")
    gap_row = {
        "broker": "Upstox", "symbol": "TCS", "instrument_key": "NSE_EQ|TCS",
        "interval": "Day", "actual_end": dt.date(2024, 1, 10), "file_path": str(gap_path),
    }
    first = top_up_entry(
        gap_row, dt.date(2024, 1, 10), {"broker": "Upstox", "access_token": "t"},
        parquet_dir=str(tmp_path), csv_dir="",
    )
    assert seen["starts"][0] <= dt.date(2024, 1, 5)
    seen["starts"].clear()
    second = top_up_entry(
        {**gap_row, "file_path": first["file_path"], "actual_end": dt.date(2024, 1, 10)},
        dt.date(2024, 1, 10), {"broker": "Upstox", "access_token": "t"},
        parquet_dir=str(tmp_path), csv_dir="",
    )
    assert all(start > dt.date(2024, 1, 5) for start in seen["starts"])
    assert second["added_rows"] == 0


def _bars(start, end, skip):
    rows = []
    for stamp in pd.bdate_range(start, end):
        day = stamp.date()
        if day in skip or day.weekday() >= 5:
            continue
        rows.append({
            "Timestamp": pd.Timestamp(day), "Open": 1.0, "High": 1.0, "Low": 1.0,
            "Close": 1.0, "Volume": 1,
        })
    return pd.DataFrame(rows)


def test_filename_styles_update_their_end_date():
    assert rename_range_filename(
        "RELIANCE_1Min_2026-11-30_to_2026-12-04.parquet", dt.date(2026, 11, 30), dt.date(2026, 12, 8),
    ).name == "RELIANCE_1Min_2026-11-30_to_2026-12-08.parquet"
    assert rename_range_filename(
        "RELIANCE_1Minute_2026-10-01_2026-12-07.parquet", dt.date(2026, 10, 1), dt.date(2026, 12, 8),
    ).name == "RELIANCE_1Minute_2026-10-01_2026-12-08.parquet"


def test_upstox_dp_matches_between_equity_curve_and_charges_panel():
    from backtesting import Backtest, Strategy

    idx = pd.bdate_range("2024-01-02", periods=10)
    close = np.linspace(100, 110, len(idx))
    df = pd.DataFrame(
        {"Open": close, "High": close + 1, "Low": close - 1, "Close": close, "Volume": 1000.0},
        index=idx,
    )

    class RoundTrips(Strategy):
        def init(self):
            pass

        def next(self):
            # `len(self.data)` is the number of bars available through the current bar.
            n = len(self.data)
            if n % 2 == 1 and not self.position:
                self.buy(size=1)
            elif n % 2 == 0 and self.position:
                self.position.close()

    def run(dp):
        fee = make_fee_model("Equity Delivery", preset="upstox", as_of=idx[-1].date(), dp_per_scrip=dp)
        bt = Backtest(df, RoundTrips, cash=100_000, commission=fee, finalize_trades=True)
        return bt.run()

    with_dp = run(20)
    without = run(0)
    trades = with_dp["_trades"]
    assert len(trades) >= 2
    n_days = int(pd.to_datetime(trades["ExitTime"]).dt.date.nunique())
    per_day = 20 * 1.18
    equity_gap = float(without["Equity Final [$]"]) - float(with_dp["Equity Final [$]"])
    assert equity_gap == pytest.approx(n_days * per_day, abs=0.05)
    ch = charges_for_trades(trades, "Equity Delivery", preset="upstox", include_dp=True, dp_per_scrip=20)
    ch0 = charges_for_trades(trades, "Equity Delivery", preset="upstox", include_dp=False, dp_per_scrip=20)
    assert ch["dp"] == pytest.approx(n_days * 20, abs=0.01)
    assert ch["total"] - ch0["total"] == pytest.approx(equity_gap, abs=0.05)

    # Same exit day is charged once. Two round trips forced onto one session.
    intraday = pd.date_range("2024-01-02 09:15", periods=8, freq="15min")
    c2 = np.linspace(50, 54, len(intraday))
    df2 = pd.DataFrame(
        {"Open": c2, "High": c2 + 0.5, "Low": c2 - 0.5, "Close": c2, "Volume": 100.0},
        index=intraday,
    )

    class TwoSells(Strategy):
        def init(self):
            pass

        def next(self):
            n = len(self.data)
            if n in (2, 5) and not self.position:
                self.buy(size=1)
            elif n in (4, 7) and self.position:
                self.position.close()

    fee = make_fee_model("Equity Delivery", preset="upstox", dp_per_scrip=20)
    one_day = Backtest(df2, TwoSells, cash=100_000, commission=fee, finalize_trades=True).run()
    fee0 = make_fee_model("Equity Delivery", preset="upstox", dp_per_scrip=0)
    one_day0 = Backtest(df2, TwoSells, cash=100_000, commission=fee0, finalize_trades=True).run()
    gap = float(one_day0["Equity Final [$]"]) - float(one_day["Equity Final [$]"])
    exits = int(pd.to_datetime(one_day["_trades"]["ExitTime"]).dt.date.nunique())
    assert exits == 1
    assert len(one_day["_trades"]) >= 2
    assert gap == pytest.approx(per_day, abs=0.05)
