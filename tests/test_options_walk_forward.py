"""Options walk-forward on synthetic candles. No network, no token, no orders."""
from __future__ import annotations

from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from quantdesk.backtest.options_premium import ExitSpec, make_signals
from quantdesk.backtest import wfo
from quantdesk.costs.reference import lot_size
from quantdesk.data.option_premiums import PremiumStore


def _sessions():
    days = list(pd.bdate_range("2024-06-03", "2024-06-14"))
    parts = [pd.date_range(f"{day.date()} 09:15", f"{day.date()} 15:29", freq="min") for day in days]
    index = parts[0]
    for part in parts[1:]:
        index = index.append(part)
    spot = 22120.0
    under = pd.DataFrame(
        {"open": spot, "high": spot + 1, "low": spot - 1, "close": spot, "volume": 1.0},
        index=pd.DatetimeIndex(index),
    )
    return under


def _option_frame(index: pd.DatetimeIndex) -> pd.DataFrame:
    step = ((index.hour * 60 + index.minute) - (9 * 60 + 15)) // 5
    step = np.maximum(step.to_numpy(), 0)
    opened = 100.0 + step
    frame = pd.DataFrame({
        "time": index,
        "open": opened,
        "high": opened + 2.0,
        "low": opened - 1.0,
        "close": opened + 1.0,
        "volume": 1.0,
    })
    return frame


def _store(index: pd.DatetimeIndex) -> PremiumStore:
    import tempfile
    store = PremiumStore(tempfile.mkdtemp())
    bars = _option_frame(index)
    for expiry in (date(2024, 6, 6), date(2024, 6, 13), date(2024, 6, 20), date(2024, 6, 27)):
        store.write_contract("NIFTY", expiry, 22100, "CE", bars)
    return store


def _signals(index: pd.DatetimeIndex, extra=()):
    times = []
    for day in sorted(set(index.normalize())):
        for clock in ("09:30", "10:30", "11:30", "12:30", "13:30", "14:30"):
            stamp = pd.Timestamp(f"{pd.Timestamp(day).date()} {clock}")
            if stamp in index:
                times.append(stamp)
    times.extend(extra)
    times = list(dict.fromkeys(pd.Timestamp(t) for t in times))
    return make_signals(times, [1] * len(times))


def test_purge_is_the_longer_of_time_stop_and_session_flat():
    index = pd.date_range("2024-06-03 09:15", "2024-06-03 15:25", freq="5min")
    # 09:15 through 15:10 is 72 bars; the flat is the distance from the first to the last.
    assert wfo.session_flat_bars(index) == 71
    assert wfo.purge_bars(index, [ExitSpec("short", time_bars=15), ExitSpec("hold", time_bars=None)]) == 71
    assert wfo.purge_bars(index, [ExitSpec("long", time_bars=100)]) == 100
    assert wfo.session_flat_bars(pd.DatetimeIndex([])) == 0


def test_window_bounds_keep_the_legacy_cut_and_both_window_types():
    n_bars, n_windows, oos_frac = 800, 3, 0.4
    bounds = wfo.window_bounds(n_bars, n_windows, oos_frac, True, purge=0)
    total_oos = int(n_bars * oos_frac)
    oos_len = total_oos // n_windows
    is_len_first = n_bars - total_oos
    assert len(bounds) == n_windows
    for fold, is_start, is_end, oos_start, oos_end in bounds:
        expect_oos = is_len_first + fold * oos_len
        expect_end = n_bars if fold == n_windows - 1 else expect_oos + oos_len
        assert (is_start, is_end, oos_start, oos_end) == (0, expect_oos, expect_oos, expect_end)

    rolled = wfo.window_bounds(n_bars, n_windows, oos_frac, False, purge=0)
    starts = [row[1] for row in rolled]
    assert starts[0] == 0
    assert starts[1] > starts[0] and starts[2] > starts[1]

    purged = wfo.window_bounds(n_bars, 2, 0.4, True, purge=71)
    for _fold, is_start, is_end, oos_start, _oos_end in purged:
        assert is_start == 0
        assert oos_start - is_end == 71


def test_index_walk_forward_still_rejects_a_short_frame():
    index = pd.date_range("2024-06-03", periods=40, freq="D")
    frame = pd.DataFrame({"Open": 1.0, "High": 1.0, "Low": 1.0, "Close": 1.0}, index=index)
    with pytest.raises(ValueError, match="Dataset too short"):
        wfo.walk_forward(
            frame, "class X: pass", 100000, 0.0, 1.0,
            opt_kwargs={"period": [5, 10]}, maximize="Return [%]",
        )


@pytest.mark.parametrize("anchored", [True, False])
def test_options_walk_forward_does_not_span_the_split(anchored):
    under = _sessions()
    store = _store(under.index)
    purge = wfo.purge_bars(under.index, [ExitSpec("scratch", time_bars=0), ExitSpec("hold", time_bars=None)])
    bounds = wfo.window_bounds(len(under), 2, 0.4, anchored, purge=purge)
    extra = []
    for _fold, _is_start, is_end, _oos_start, _oos_end in bounds:
        stamp = pd.Timestamp(under.index[is_end - 1])
        assert stamp.hour * 60 + stamp.minute < 15 * 60 + 15
        extra.append(stamp)
    signals = _signals(under.index, extra)
    res = wfo.walk_forward_options(
        under, signals, store,
        [ExitSpec("scratch", time_bars=0), ExitSpec("hold", time_bars=None)],
        symbol="NIFTY", min_days=0, strike="ATM", preset="zerodha",
        max_positions=30, initial_capital=500_000,
        n_windows=2, oos_frac=0.4, anchored=anchored, entry_on_next_bar=False,
    )
    assert res["anchored"] is anchored
    assert res["purge_bars"] == 359
    assert res["n_windows"] == len(res["folds"]) >= 1
    assert len(res["stitched_equity"]) > 0
    assert res["stitched_equity"].index.is_monotonic_increasing
    assert not pd.isna(res["combined_oos_return_pct"])
    assert not pd.isna(res["wfe_median"])
    for fold in res["folds"]:
        assert fold["oos_start"] - fold["is_end"] == res["purge_bars"]
        if anchored:
            assert fold["is_start"] == 0
        oos_at = pd.Timestamp(under.index[fold["oos_start"]])
        is_lo = pd.Timestamp(under.index[fold["is_start"]])
        is_hi = pd.Timestamp(under.index[fold["is_end"]])
        assert fold["spec"].name == "hold"
        assert len(fold["is_trades"]) > 0 and len(fold["oos_trades"]) > 0
        for trades, lo, hi in (
            (fold["is_trades"], is_lo, is_hi),
            (fold["oos_trades"], oos_at, pd.Timestamp(under.index[fold["oos_end"] - 1]) + pd.Timedelta(minutes=1)),
        ):
            assert (pd.to_datetime(trades["entry_time"]) >= lo).all()
            assert (pd.to_datetime(trades["entry_time"]) < hi).all()
            assert (trades["exit_reason"] != "data").all()
            assert (trades["charges"] > 0).all()
            assert (trades["strike"] == 22100).all()
        assert (pd.to_datetime(fold["is_trades"]["exit_time"]) < oos_at).all()
        assert (pd.to_datetime(fold["oos_trades"]["entry_time"]) >= oos_at).all()
        boundary = pd.Timestamp(under.index[fold["is_end"] - 1])
        held = fold["is_trades"][pd.to_datetime(fold["is_trades"]["entry_time"]) == boundary]
        assert len(held) == 1
        assert held.iloc[0]["exit_reason"] == "flat"
        assert pd.Timestamp(held.iloc[0]["exit_time"]) < oos_at
        assert int(held.iloc[0]["lot"]) == lot_size("NIFTY", boundary.date(), expiry=held.iloc[0]["expiry"])
    if not anchored:
        assert any(fold["is_start"] > 0 for fold in res["folds"])


def test_walk_forward_page_reuses_the_existing_control():
    root = Path(__file__).resolve().parents[1]
    page = (root / "quantdesk/ui/pages/backtester.py").read_text(encoding="utf-8")
    assert 'selectbox("Window type", ["Anchored", "Rolling"]' in page
    assert "if execute_on_options and options_cfg is not None:" in page
    assert "wfo.walk_forward_options(" in page
    assert "wfo.walk_forward(" in page
    assert "options_cfg=options_cfg" in page
    names = [path.name for path in (root / "quantdesk/ui/pages").glob("*.py")]
    assert not any("walk" in name for name in names)
    source = (root / "quantdesk/backtest/wfo.py").read_text(encoding="utf-8").lower()
    assert "upstox" not in source
    assert "api_key" not in source
    assert "bearer " not in source
