"""Resume / one-click catalog top-up: overlap, gaps, holidays, partial sessions, intervals."""
from __future__ import annotations

import datetime as dt

import pandas as pd
import pytest

from quantdesk.brokers.base import RetryableError
from quantdesk.brokers.upstox import candles_to_frame


def _isolate(tmp_path, monkeypatch):
    from quantdesk import config as cfg
    from quantdesk.core import db as db_mod
    from quantdesk.core import settings_repo

    db_path = tmp_path / "downloads.db"
    monkeypatch.setattr(cfg, "DB_FILE", str(db_path))
    monkeypatch.setattr(db_mod, "DB_FILE", str(db_path))
    monkeypatch.setattr(db_mod, "_initialised", False)
    monkeypatch.setattr(settings_repo, "_cache", None)
    db_mod.init_db()
    settings_repo.save({"save_format": "Parquet only", "csv_data_dir": ""})


def _no_sleep(monkeypatch):
    from quantdesk.brokers import downloader as D
    monkeypatch.setattr(D, "_BASE_BACKOFF", 0.0)
    monkeypatch.setattr(D, "_MAX_BACKOFF", 0.0)


def _trading_days(start: dt.date, end: dt.date):
    from quantdesk.data.quality import load_nse_holidays
    holidays = load_nse_holidays()
    for stamp in pd.bdate_range(start, end):
        day = stamp.date()
        if day not in holidays and day.weekday() < 5:
            yield day


def _minute_frame(start: dt.date, end: dt.date, *, close_override=None):
    rows = []
    for day in _trading_days(start, end):
        for minute in range(15, 40):
            ts = pd.Timestamp(dt.datetime(day.year, day.month, day.day, 9, minute))
            close = 100.0 + minute
            if close_override and ts in close_override:
                close = close_override[ts]
            rows.append({
                "Timestamp": ts, "Open": close, "High": close + 0.5,
                "Low": close - 0.5, "Close": close, "Volume": 10,
            })
    return pd.DataFrame(rows)


def _day_frame(start: dt.date, end: dt.date):
    rows = []
    for day in _trading_days(start, end):
        ts = pd.Timestamp(dt.datetime(day.year, day.month, day.day))
        rows.append({
            "Timestamp": ts, "Open": 10.0, "High": 11.0, "Low": 9.0, "Close": 10.5, "Volume": 100,
        })
    return pd.DataFrame(rows)


def _install_fetcher(monkeypatch, frame_for):
    from quantdesk.brokers import downloader as D

    async def fake(session, row, interval, start, end, auth):
        return frame_for(start, end, interval)

    monkeypatch.setitem(D._FETCHERS, "Upstox", fake)


def test_minute_chunks_stay_inside_a_calendar_month_and_cover_every_day():
    from quantdesk.brokers.downloader import iter_download_chunks

    start, end = dt.date(2024, 1, 15), dt.date(2024, 3, 10)
    chunks = iter_download_chunks(start, end, "1 Minute")
    covered = []
    for a, b in chunks:
        assert a.month == b.month and a.year == b.year
        day = a
        while day <= b:
            covered.append(day)
            day += dt.timedelta(days=1)
    assert covered[0] == start and covered[-1] == end
    assert len(covered) == len(set(covered))

    year_chunks = iter_download_chunks(dt.date(2023, 1, 1), dt.date(2024, 6, 1), "Day")
    span_days = []
    for a, b in year_chunks:
        assert (b - a).days <= 364
        day = a
        while day <= b:
            span_days.append(day)
            day += dt.timedelta(days=1)
    assert span_days[0] == dt.date(2023, 1, 1)
    assert span_days[-1] == dt.date(2024, 6, 1)
    assert len(span_days) == len(set(span_days))


def test_upstox_candles_convert_utc_to_ist_wall_clock():
    # 18:30 UTC is 00:00 IST the next calendar day. Stripping the offset kept 18:30
    # and dated the daily bar on the previous evening.
    frame = candles_to_frame([[
        "2024-01-14T18:30:00+00:00", 10, 11, 9, 10.5, 100, 0,
    ]])
    assert frame["Timestamp"].iloc[0] == pd.Timestamp("2024-01-15 00:00:00")
    aware = candles_to_frame([[
        "2024-01-15T09:15:00+05:30", 10, 11, 9, 10.5, 100, 0,
    ]])
    assert aware["Timestamp"].iloc[0] == pd.Timestamp("2024-01-15 09:15:00")


def test_holiday_is_not_a_missing_trading_day():
    from quantdesk.data.catalog import first_missing_trading_day

    # 2024-01-26 is an NSE holiday (Friday). 27-28 are the weekend.
    df = pd.DataFrame({
        "Timestamp": [pd.Timestamp("2024-01-25"), pd.Timestamp("2024-01-29")],
        "Open": [1, 1], "High": [1, 1], "Low": [1, 1], "Close": [1, 1], "Volume": [1, 1],
    })
    assert first_missing_trading_day(df, dt.date(2024, 1, 29)) is None
    gapped = pd.DataFrame({
        "Timestamp": [pd.Timestamp("2024-01-24"), pd.Timestamp("2024-01-29")],
        "Open": [1, 1], "High": [1, 1], "Low": [1, 1], "Close": [1, 1], "Volume": [1, 1],
    })
    assert first_missing_trading_day(gapped, dt.date(2024, 1, 29)) == dt.date(2024, 1, 25)


@pytest.mark.parametrize("interval", ["1Minute", "5Minute", "Day"])
def test_top_up_resume_gap_holiday_partial_day_and_idempotent(tmp_path, monkeypatch, interval):
    _isolate(tmp_path, monkeypatch)
    _no_sleep(monkeypatch)
    from quantdesk.data.catalog import top_up_entry
    from quantdesk.data.loader import load_ohlcv
    from quantdesk.data.saver import save_frame

    phase = {"fail": True}

    def frame_for(start, end, download_interval):
        if phase["fail"]:
            raise RetryableError("interrupted", status=503)
        if download_interval == "Day" or interval == "Day":
            return _day_frame(start, end)
        # Boundary revision: the seed's last 1-minute/5-minute bar is repeated with a new close.
        override = {}
        if interval == "1Minute":
            override[pd.Timestamp("2024-01-04 09:24:00")] = 222.0
        return _minute_frame(start, end, close_override=override)

    _install_fetcher(monkeypatch, frame_for)

    if interval == "Day":
        seed = _day_frame(dt.date(2024, 1, 2), dt.date(2024, 1, 4))
        # Drop Jan 3 so the file has an interior hole the tail date hides.
        seed = seed[seed["Timestamp"].dt.date != dt.date(2024, 1, 3)]
    elif interval == "1Minute":
        seed = _minute_frame(dt.date(2024, 1, 2), dt.date(2024, 1, 4))
        seed = seed[seed["Timestamp"].dt.date != dt.date(2024, 1, 3)]
    else:
        # Stored 5-minute bars; the top-up refetches 1-minute and resamples.
        seed = _minute_frame(dt.date(2024, 1, 2), dt.date(2024, 1, 4))
        seed = seed[seed["Timestamp"].dt.date != dt.date(2024, 1, 3)]
        from quantdesk.data.resample import resample_dataframe
        seed = resample_dataframe(seed, 5)

    path = tmp_path / f"RELIANCE_{interval}.parquet"
    save_frame(seed, path, base_dir=str(tmp_path), csv_dir="")
    catalog_row = {
        "broker": "Upstox",
        "symbol": "RELIANCE",
        "instrument_key": "NSE_EQ|INE002A01018",
        "interval": interval,
        "actual_end": dt.date(2024, 1, 4),
        "file_path": str(path),
    }
    auth = {"broker": "Upstox", "access_token": "test-token"}

    interrupted = top_up_entry(catalog_row, dt.date(2024, 1, 12), auth, parquet_dir=str(tmp_path), csv_dir="")
    assert interrupted["complete"] is False
    assert interrupted["added_rows"] == 0
    after_fail = load_ohlcv(interrupted["file_path"] or str(path))
    assert len(after_fail) == len(seed)

    phase["fail"] = False
    catalog_row["file_path"] = interrupted["file_path"] or str(path)
    catalog_row["actual_end"] = dt.date(2024, 1, 4)
    healed = top_up_entry(catalog_row, dt.date(2024, 1, 12), auth, parquet_dir=str(tmp_path), csv_dir="")
    assert healed["complete"] is True
    assert healed["added_rows"] > 0
    frame = load_ohlcv(healed["file_path"])
    days = set(pd.to_datetime(frame["Timestamp"]).dt.date)
    assert dt.date(2024, 1, 3) in days  # interior gap refilled
    assert dt.date(2024, 1, 6) not in days and dt.date(2024, 1, 7) not in days  # weekend
    assert dt.date(2024, 1, 12) in days
    assert not frame["Timestamp"].duplicated().any()

    if interval == "1Minute":
        boundary = frame[frame["Timestamp"] == pd.Timestamp("2024-01-04 09:24:00")]
        assert len(boundary) == 1
        assert float(boundary["Close"].iloc[0]) == pytest.approx(222.0)

    # Partial current session: only the open bars exist; top-up must append the rest of that day.
    if interval != "Day":
        partial_day = dt.date(2024, 1, 12)
        morning = frame[pd.to_datetime(frame["Timestamp"]).dt.date == partial_day].head(2)
        kept = pd.concat([
            frame[pd.to_datetime(frame["Timestamp"]).dt.date < partial_day],
            morning,
        ], ignore_index=True)
        save_frame(kept, healed["file_path"], base_dir=str(tmp_path), csv_dir="")
        catalog_row["file_path"] = healed["file_path"]
        catalog_row["actual_end"] = partial_day
        topped = top_up_entry(catalog_row, partial_day, auth, parquet_dir=str(tmp_path), csv_dir="")
        full = load_ohlcv(topped["file_path"])
        session = full[pd.to_datetime(full["Timestamp"]).dt.date == partial_day]
        assert len(session) > len(morning)
        assert not full["Timestamp"].duplicated().any()
        frame = full
        catalog_row["file_path"] = topped["file_path"]
        catalog_row["actual_end"] = partial_day

    again = top_up_entry(catalog_row, dt.date(2024, 1, 12), auth, parquet_dir=str(tmp_path), csv_dir="")
    assert again["added_rows"] == 0
    assert len(load_ohlcv(again["file_path"])) == len(frame)


def test_one_click_catalog_update_two_intervals_is_idempotent(tmp_path, monkeypatch):
    """The Data Hub button tops up every selected catalog row; running it twice is a no-op."""
    _isolate(tmp_path, monkeypatch)
    _no_sleep(monkeypatch)
    from quantdesk.data.catalog import top_up_entry
    from quantdesk.data.loader import load_ohlcv
    from quantdesk.data.saver import save_frame

    def frame_for(start, end, download_interval):
        if download_interval == "Day":
            return _day_frame(start, end)
        return _minute_frame(start, end)

    _install_fetcher(monkeypatch, frame_for)
    auth = {"broker": "Upstox", "access_token": "test-token"}
    rows = []
    for interval, seed in (
        ("Day", _day_frame(dt.date(2024, 1, 2), dt.date(2024, 1, 5))),
        ("1Minute", _minute_frame(dt.date(2024, 1, 2), dt.date(2024, 1, 5))),
    ):
        path = tmp_path / f"TCS_{interval}.parquet"
        save_frame(seed, path, base_dir=str(tmp_path), csv_dir="")
        rows.append({
            "broker": "Upstox", "symbol": "TCS", "instrument_key": "NSE_EQ|INE467B01029",
            "interval": interval, "actual_end": dt.date(2024, 1, 5), "file_path": str(path),
        })

    first = [top_up_entry(row, dt.date(2024, 1, 10), auth, parquet_dir=str(tmp_path), csv_dir="") for row in rows]
    assert all(item["complete"] for item in first)
    assert all(item["added_rows"] > 0 for item in first)
    for src, item in zip(rows, first):
        src["file_path"] = item["file_path"]
        src["actual_end"] = dt.date(2024, 1, 10)
    second = [top_up_entry(row, dt.date(2024, 1, 10), auth, parquet_dir=str(tmp_path), csv_dir="") for row in rows]
    assert all(item["added_rows"] == 0 for item in second)
    for item in second:
        loaded = load_ohlcv(item["file_path"])
        assert not loaded["Timestamp"].duplicated().any()
        days = set(pd.to_datetime(loaded["Timestamp"]).dt.date)
        assert dt.date(2024, 1, 6) not in days  # Saturday
