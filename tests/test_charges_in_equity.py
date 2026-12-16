"""v7.1 Task 2: the real India charges are now applied INSIDE the simulated equity curve.

Golden-number check that the in-engine per-leg fee model reconciles exactly to the itemised
charge calculator, plus an integration check that a charge-accurate run's metrics are actually
net of charges (Return < the zero-cost gross)."""
import sys
import warnings
from pathlib import Path

import pytest

warnings.filterwarnings("ignore")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from quantdesk.costs.india import SEGMENTS, compute_trade_charges, make_fee_model  # noqa: E402
from tests.conftest import SAMPLE_CSV, requires_sample

DATA = SAMPLE_CSV


def _ema_code():
    from quantdesk.strategy.codegen import build_strategy_code
    from quantdesk.strategy.models import StrategyConfig
    cfg = StrategyConfig(
        indicators=[{"name": "EMA_f", "type": "EMA", "source": "Close", "params": {"period": 10}},
                    {"name": "EMA_s", "type": "EMA", "source": "Close", "params": {"period": 30}}],
        buy_rules=[{"logic": "IF", "var1": "EMA_f", "operator": "Crosses Above", "var2": "EMA_s", "is_num": False}],
        sell_rules=[{"logic": "IF", "var1": "EMA_f", "operator": "Crosses Below", "var2": "EMA_s", "is_num": False}],
    )
    return build_strategy_code(cfg)


# ---------------------------------------------------------------- golden-number reconciliation
@pytest.mark.parametrize("segment", SEGMENTS)
def test_fee_model_roundtrip_matches_itemised_calculator(segment):
    """Two legs of the in-engine fee at equal notional must equal the exact round-trip charge."""
    qty, price = 100, 1000.0  # notional 100,000 per leg
    fee = make_fee_model(segment)
    per_leg = fee(qty, price)
    roundtrip = compute_trade_charges(segment, qty * price, qty * price)["total"]
    assert abs(per_leg * 2 - roundtrip) < 0.05, (segment, per_leg * 2, roundtrip)
    # sign of order_size (buy/sell) must not change the leg fee (backtesting.py passes position sign)
    assert fee(-qty, price) == per_leg


def test_fee_model_delivery_hand_computed():
    # Equity Delivery, 100 sh @ ₹1000 (₹100,000/leg): per-leg = STT(0.1%) + stamp(0.015%/2) +
    # exch incl. IPFT (0.00307%) + sebi(0.0001%) + GST 18% on (exch+sebi); brokerage 0.
    fee = make_fee_model("Equity Delivery")(100, 1000.0)
    assert abs(fee - 111.2406) < 0.01, fee


# ---------------------------------------------------------------- integration: charges in the curve
@requires_sample
def test_charges_reduce_engine_returns():
    from quantdesk.backtest import engine
    from quantdesk.data.loader import load_indexed
    df = load_indexed(DATA).iloc[-4000:]
    code = _ema_code()
    gross = engine.make_backtest(df, code, 100000, 0.0, 1.0).run()                       # zero cost
    net = engine.make_backtest(df, code, 100000, 0.0, 1.0,
                               segment="Equity Intraday", slippage=0.0).run()             # charges in-engine
    assert int(gross["# Trades"]) > 0
    assert int(net["# Trades"]) == int(gross["# Trades"])           # costs don't change fixed-size signals
    assert net["Return [%]"] < gross["Return [%]"]                  # charges genuinely reduce the return
    # the engine PnL is now net of charges
    assert float(net["_trades"]["PnL"].sum()) < float(gross["_trades"]["PnL"].sum())


@requires_sample
def test_run_single_segment_matches_make_backtest_segment():
    """run_single(..., segment=) must feed the fee model through — headline == direct make_backtest."""
    from quantdesk.backtest import engine
    from quantdesk.data.loader import load_indexed
    df = load_indexed(DATA).iloc[-4000:]
    code = _ema_code()
    direct = engine.make_backtest(df, code, 100000, 0.0, 1.0, segment="Futures", slippage=0.0).run()
    via, info = engine.run_single(df, code, 100000, 0.0, 1.0, segment="Futures", slippage=0.0)
    assert info is None
    assert abs(float(via["Return [%]"]) - float(direct["Return [%]"])) < 1e-6


# ---------------------------------------------------------------- regression table (no sample file required)
# Scenarios cross-checked against the OpenAlgo/Zerodha-style formulas
# (STT + stamp + NSE txn incl. IPFT + SEBI ₹10/crore + brokerage + 18% GST).
# Trade date 2026-04-01 uses the Finance Act 2026 schedule. Options STT on
# premium is 0.15% from that date (Upstox statutory table), which is what
# makes the options total 65.107206 rather than the 0.10% figure.
#
# Equity: 100 shares, buy ₹1,300, sell ₹1,310.
# Futures: 65 units, buy ₹24,000, sell ₹24,100 (brokerage hits the ₹20 cap).
# Options: 65 units, premium buy ₹100, sell ₹120, flat ₹20.
# Delivery reference excludes DP and uses Zerodha's ₹0 delivery brokerage.
_EQ_BUY, _EQ_SELL = 100 * 1300, 100 * 1310
_FUT_BUY, _FUT_SELL = 65 * 24000, 65 * 24100
_OPT_BUY, _OPT_SELL = 65 * 100, 65 * 120
_AS_OF = "2026-04-01"


@pytest.mark.parametrize(
    "segment,preset,buy,sell,expected",
    [
        ("Equity Intraday", "zerodha", _EQ_BUY, _EQ_SELL, 93.612966),
        ("Equity Intraday", "upstox", _EQ_BUY, _EQ_SELL, 93.612966),
        ("Futures", "upstox", _FUT_BUY, _FUT_SELL, 932.852911),
        ("Futures", "zerodha", _FUT_BUY, _FUT_SELL, 932.852911),
        ("Options", "upstox", _OPT_BUY, _OPT_SELL, 65.1072062),
        ("Equity Delivery", "zerodha", _EQ_BUY, _EQ_SELL, 290.262966),
    ],
)
def test_reference_round_trip_totals(segment, preset, buy, sell, expected):
    total = compute_trade_charges(
        segment, buy, sell, preset=preset, trade_date=_AS_OF, include_dp=False,
    )["total"]
    assert total == pytest.approx(expected, abs=1e-6)


def test_upstox_delivery_dp_is_configurable_and_dated_futures_stt():
    from quantdesk.costs.india import options_exercise_stt, schedule_for

    excl = compute_trade_charges(
        "Equity Delivery", _EQ_BUY, _EQ_SELL, preset="upstox",
        trade_date=_AS_OF, include_dp=False,
    )
    incl = compute_trade_charges(
        "Equity Delivery", _EQ_BUY, _EQ_SELL, preset="upstox",
        trade_date=_AS_OF, include_dp=True,
    )
    # ₹20 delivery brokerage each side (not the ₹0 Zerodha reference) and no DP.
    assert excl["brokerage"] == pytest.approx(40.0, abs=1e-9)
    assert excl["dp"] == 0.0
    assert excl["total"] == pytest.approx(337.462966, abs=1e-6)
    # Upstox DP ₹20 + 18% GST, once per round-trip.
    assert incl["dp"] == pytest.approx(20.0, abs=1e-9)
    assert incl["total"] - excl["total"] == pytest.approx(20.0 * 1.18, abs=1e-6)
    custom = compute_trade_charges(
        "Equity Delivery", _EQ_BUY, _EQ_SELL, preset="upstox",
        trade_date=_AS_OF, include_dp=True, dp_per_scrip=13.5,
    )
    assert custom["dp"] == pytest.approx(13.5, abs=1e-9)

    pre = compute_trade_charges("Futures", _FUT_BUY, _FUT_SELL, trade_date="2026-03-31")
    post = compute_trade_charges("Futures", _FUT_BUY, _FUT_SELL, trade_date="2026-04-01")
    assert schedule_for("2026-03-31") == "pre-2026-04-01"
    assert schedule_for("2026-04-01") == "2026-04-01"
    assert pre["stt"] == pytest.approx(0.0002 * _FUT_SELL, abs=1e-6)
    assert post["stt"] == pytest.approx(0.0005 * _FUT_SELL, abs=1e-6)
    assert post["total"] > pre["total"]

    # Futures percentage cap: 0.05% of ₹10,000 is ₹5, below the ₹20 flat.
    small = compute_trade_charges("Futures", 10_000, 10_000, preset="upstox", trade_date=_AS_OF)
    assert small["brokerage"] == pytest.approx(10.0, abs=1e-9)  # ₹5 each side

    assert options_exercise_stt(10_000, trade_date="2026-03-31") == pytest.approx(12.5, abs=1e-9)
    assert options_exercise_stt(10_000, trade_date="2026-04-01") == pytest.approx(15.0, abs=1e-9)
    exercised = compute_trade_charges(
        "Options", _OPT_BUY, _OPT_SELL, preset="upstox", trade_date=_AS_OF,
        include_exercise=True, intrinsic_value=10_000,
    )
    plain = compute_trade_charges(
        "Options", _OPT_BUY, _OPT_SELL, preset="upstox", trade_date=_AS_OF,
    )
    assert exercised["stt"] - plain["stt"] == pytest.approx(15.0, abs=1e-6)


@requires_sample
def test_no_segment_is_backward_compatible():
    """Without a segment, the legacy flat-commission path is unchanged (default for tests/callers)."""
    from quantdesk.backtest import engine
    from quantdesk.data.loader import load_indexed
    df = load_indexed(DATA).iloc[-3000:]
    flat = engine.make_backtest(df, _ema_code(), 100000, 0.0005, 1.0).run()
    stats, _ = engine.run_single(df, _ema_code(), 100000, 0.0005, 1.0)
    assert abs(float(flat["Return [%]"]) - float(stats["Return [%]"])) < 1e-6
