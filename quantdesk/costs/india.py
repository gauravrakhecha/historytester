"""
quantdesk.costs.india — exact India statutory transaction charges (Decimal arithmetic).

Rates are picked by trade date. Two schedules:

* **before 2026-04-01** — futures STT 0.02% on sell; options STT 0.1% of premium on sell;
  exercise STT 0.125% of intrinsic value.
* **from 2026-04-01** (Finance Act 2026, confirmed on upstox.com/brokerage-charges) —
  futures STT 0.05% on sell; options STT **0.15%** of premium on sell (not 0.1%);
  exercise STT 0.15% of intrinsic value.

NSE exchange transaction rates below **include IPFT** (combined member outflow; do not
add IPFT again). From the NSE circular effective 2026-03-01 the split between the
exchange charge and the IPFT contribution changed, but the total did not:

* equity cash 0.00307% (₹307 / crore) each side
* equity futures 0.00183% (₹183 / crore) each side
* equity options 0.03553% of premium (₹3,553 / crore) each side

Other statutory lines (both schedules): SEBI ₹10 / crore, GST 18% on
brokerage + exchange (incl. IPFT) + SEBI + DP, stamp duty on the buy side
(delivery 0.015%, intraday 0.003%, futures 0.002%, options 0.003% of premium).

Brokerage presets (per executed order):

* **Zerodha** — delivery ₹0; intraday and futures min(₹20, 0.03%); options ₹20.
* **Upstox** (upstox.com/brokerage-charges) — delivery ₹20 (capped at the 2.5% SEBI
  cash-segment ceiling); intraday min(₹20, 0.1%); futures min(₹20, 0.05%); options ₹20.
  DP ₹20 + GST per scrip on a delivery sell day (configurable).

Exercise STT is not part of a normal premium round-trip. Use
:func:`options_exercise_stt` or ``include_exercise=True``.
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Dict, Optional

import pandas as pd

SEGMENTS = ["Equity Intraday", "Equity Delivery", "Futures", "Options"]
PRESET_LABELS = ["Zerodha", "Upstox"]

_D = Decimal
_STT_REVISION = date(2026, 4, 1)
_SEBI = _D("0.000001")  # ₹10 / crore
_GST = _D("0.18")
_CASH_BROKERAGE_CAP = _D("0.025")  # SEBI 2.5% ceiling on cash-segment brokerage

# Exchange txn + IPFT, each side (options: on premium).
_EXCH = {
    "Equity Intraday": _D("0.0000307"),
    "Equity Delivery": _D("0.0000307"),
    "Futures": _D("0.0000183"),
    "Options": _D("0.0003553"),
}
_STAMP = {
    "Equity Intraday": _D("0.00003"),
    "Equity Delivery": _D("0.00015"),
    "Futures": _D("0.00002"),
    "Options": _D("0.00003"),
}

# (stt_buy, stt_sell, exercise_stt) — exercise applies to options intrinsic value only.
_STT_PRE = {
    "Equity Intraday": (_D("0"), _D("0.00025"), _D("0")),
    "Equity Delivery": (_D("0.001"), _D("0.001"), _D("0")),
    "Futures": (_D("0"), _D("0.0002"), _D("0")),
    "Options": (_D("0"), _D("0.001"), _D("0.00125")),
}
_STT_POST = {
    "Equity Intraday": (_D("0"), _D("0.00025"), _D("0")),
    "Equity Delivery": (_D("0.001"), _D("0.001"), _D("0")),
    "Futures": (_D("0"), _D("0.0005"), _D("0")),
    "Options": (_D("0"), _D("0.0015"), _D("0.0015")),
}

# kind: zero | flat | cap_pct. cap_pct charges min(cap, pct * order value).
_PRESETS = {
    "zerodha": {
        "Equity Intraday": ("cap_pct", _D("20"), _D("0.0003")),
        "Equity Delivery": ("zero", _D("0"), _D("0")),
        "Futures": ("cap_pct", _D("20"), _D("0.0003")),
        "Options": ("flat", _D("20"), _D("0")),
        "dp": _D("0"),
    },
    "upstox": {
        "Equity Intraday": ("cap_pct", _D("20"), _D("0.001")),
        "Equity Delivery": ("flat", _D("20"), _D("0")),
        "Futures": ("cap_pct", _D("20"), _D("0.0005")),
        "Options": ("flat", _D("20"), _D("0")),
        "dp": _D("20"),
    },
}

_SEGMENT_ALIASES = {
    "equity intraday": "Equity Intraday",
    "intraday": "Equity Intraday",
    "mis": "Equity Intraday",
    "equity delivery": "Equity Delivery",
    "delivery": "Equity Delivery",
    "cnc": "Equity Delivery",
    "futures": "Futures",
    "equity futures": "Futures",
    "future": "Futures",
    "options": "Options",
    "equity options": "Options",
    "option": "Options",
}


def _q(x) -> Decimal:
    if isinstance(x, Decimal):
        return x
    return _D(str(x))


def _as_date(value) -> Optional[date]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        if isinstance(value, pd.Timestamp):
            return None if pd.isna(value) else value.date()
    except Exception:  # noqa: BLE001
        pass
    text = str(value).strip()
    if not text or text.lower() in ("none", "nan", "nat"):
        return None
    try:
        ts = pd.Timestamp(text)
        return None if pd.isna(ts) else ts.date()
    except Exception:  # noqa: BLE001
        return None


def normalize_preset(preset: Optional[str]) -> str:
    key = str(preset or "zerodha").strip().lower()
    if key in ("upstox", "upstox (standard)"):
        return "upstox"
    return "zerodha"


def resolve_segment_preset(segment: Optional[str], preset: Optional[str] = None) -> tuple[str, str]:
    """Return ``(canonical segment, preset key)``.

    ``"Futures (Upstox)"`` sets the preset when ``preset`` is omitted.
    """
    text = str(segment or "Equity Intraday").strip()
    embedded = None
    if "(" in text and text.endswith(")"):
        base, _, rest = text.partition("(")
        text = base.strip()
        embedded = rest[:-1].strip()
    seg = _SEGMENT_ALIASES.get(text.lower(), text)
    if seg not in SEGMENTS:
        seg = "Equity Intraday"
    return seg, normalize_preset(preset or embedded or "zerodha")


def schedule_for(trade_date=None) -> str:
    """``"pre-2026-04-01"`` or ``"2026-04-01"`` for ``trade_date`` (default: today)."""
    d = _as_date(trade_date) or date.today()
    return "2026-04-01" if d >= _STT_REVISION else "pre-2026-04-01"


def _stt_table(trade_date):
    d = _as_date(trade_date) or date.today()
    return _STT_POST if d >= _STT_REVISION else _STT_PRE


def _rates(segment: str, trade_date=None) -> dict:
    seg, _ = resolve_segment_preset(segment)
    stt_buy, stt_sell, exercise = _stt_table(trade_date)[seg]
    return {
        "segment": seg,
        "stt_buy": stt_buy,
        "stt_sell": stt_sell,
        "exercise_stt": exercise,
        "stamp_buy": _STAMP[seg],
        "exch": _EXCH[seg],
        "sebi": _SEBI,
        "gst": _GST,
    }


def _order_brokerage(preset: str, segment: str, order_value: Decimal) -> Decimal:
    if order_value <= 0:
        return _D("0")
    kind, cap, pct = _PRESETS[preset][segment]
    if kind == "zero":
        raw = _D("0")
    elif kind == "flat":
        raw = cap
    else:  # cap_pct — min(₹ cap, percent of order). Futures uses this percentage cap.
        raw = min(cap, pct * order_value)
    if segment in ("Equity Intraday", "Equity Delivery"):
        raw = min(raw, order_value * _CASH_BROKERAGE_CAP)
    return raw


def default_dp(preset: str, segment: str) -> Decimal:
    """Per-scrip delivery-sell DP charge before GST. ₹0 outside delivery / when the preset has none."""
    seg, pre = resolve_segment_preset(segment, preset)
    if seg != "Equity Delivery":
        return _D("0")
    return _PRESETS[pre]["dp"]


def options_exercise_stt(intrinsic_value, trade_date=None) -> float:
    """STT on an exercised option: rate × intrinsic value (settlement), not premium.

    0.125% before 2026-04-01 and 0.15% from that date (Upstox statutory table).
    """
    _, _, rate = _stt_table(trade_date)["Options"]
    return float(rate * _q(intrinsic_value))


def _blank() -> Dict[str, Decimal]:
    return {
        "stt": _D("0"), "stamp_duty": _D("0"), "exchange": _D("0"), "sebi": _D("0"),
        "brokerage": _D("0"), "gst": _D("0"), "dp": _D("0"), "total": _D("0"),
    }


def _compute_decimal(
    segment: str,
    buy_value,
    sell_value,
    *,
    preset: str = "zerodha",
    trade_date=None,
    include_dp: bool = False,
    dp_per_scrip=None,
    include_exercise: bool = False,
    intrinsic_value=None,
) -> Dict[str, Decimal]:
    seg, pre = resolve_segment_preset(segment, preset)
    r = _rates(seg, trade_date)
    bv, sv = _q(buy_value), _q(sell_value)
    stt = r["stt_buy"] * bv + r["stt_sell"] * sv
    if include_exercise and seg == "Options":
        stt += r["exercise_stt"] * _q(intrinsic_value or 0)
    stamp = r["stamp_buy"] * bv
    exch = r["exch"] * (bv + sv)
    sebi = r["sebi"] * (bv + sv)
    brokerage = _order_brokerage(pre, seg, bv) + _order_brokerage(pre, seg, sv)
    dp = _D("0")
    if include_dp and seg == "Equity Delivery" and sv > 0:
        dp = _q(dp_per_scrip) if dp_per_scrip is not None else _PRESETS[pre]["dp"]
    gst = r["gst"] * (brokerage + exch + sebi + dp)
    total = stt + stamp + exch + sebi + brokerage + gst + dp
    return {
        "stt": stt, "stamp_duty": stamp, "exchange": exch, "sebi": sebi,
        "brokerage": brokerage, "gst": gst, "dp": dp, "total": total,
    }


def _as_floats(raw: Dict[str, Decimal]) -> Dict[str, float]:
    return {k: float(v) for k, v in raw.items()}


def compute_trade_charges(
    segment: str,
    buy_value,
    sell_value,
    *,
    preset: str = "zerodha",
    trade_date=None,
    include_dp: bool = False,
    dp_per_scrip=None,
    include_exercise: bool = False,
    intrinsic_value=None,
) -> Dict[str, float]:
    """Itemised charges for one round-trip (buy-leg and sell-leg notionals).

    Options notionals are premium × quantity. ``include_dp`` adds the preset's
    per-scrip delivery-sell DP (Upstox default ₹20) plus GST on it. ``include_exercise``
    adds exercise STT on ``intrinsic_value`` and does not replace premium STT.
    """
    return _as_floats(_compute_decimal(
        segment, buy_value, sell_value, preset=preset, trade_date=trade_date,
        include_dp=include_dp, dp_per_scrip=dp_per_scrip,
        include_exercise=include_exercise, intrinsic_value=intrinsic_value,
    ))


class _IndiaFee:
    """Per-leg India commission, plus delivery DP once per exit day.

    backtesting.py calls ``fee(size, price)`` with no timestamp. While a backtest
    is running, the caller is the broker, whose current bar supplies the exit
    date. DP (₹ amount + 18% GST) is added on the cash-deducted exit leg the
    first time that calendar day is seen, matching :func:`charges_for_trades`.
    Called outside a backtest (no broker on the stack) it returns the statutory
    leg only, so the symmetric round-trip check stays exact.
    """

    def __init__(self, segment: str, preset: str, as_of, dp_per_scrip):
        self.seg, self.pre = resolve_segment_preset(segment, preset)
        self.r = _rates(self.seg, as_of)
        self.stt_leg = (self.r["stt_buy"] + self.r["stt_sell"]) / _D("2")
        self.stamp_leg = self.r["stamp_buy"] / _D("2")
        if dp_per_scrip is not None:
            self.dp = _q(dp_per_scrip)
        else:
            self.dp = default_dp(self.pre, self.seg)

    def _statutory(self, order_size, price) -> float:
        notional = _q(abs(order_size)) * _q(price)
        brokerage = _order_brokerage(self.pre, self.seg, notional)
        txn = (self.r["exch"] + self.r["sebi"]) * notional
        gst_amt = self.r["gst"] * (brokerage + txn)
        total = (self.stt_leg + self.stamp_leg) * notional + txn + brokerage + gst_amt
        return float(total)

    def _exit_dp(self, size, caller) -> float:
        """₹ DP+GST for a delivery exit, once per exit date. 0 when it does not apply."""
        if self.seg != "Equity Delivery" or self.dp <= 0 or caller is None:
            return 0.0
        name = caller.f_code.co_name
        # _close_trade bills the exit, then recomputes the entry commission.
        # Only the first of those calls (before ``commission`` is bound) is the sell.
        if name != "_close_trade" or not (size > 0 or size < 0):
            return 0.0
        if "commission" in caller.f_locals:
            return 0.0
        broker = caller.f_locals.get("self")
        if broker is None or not hasattr(broker, "_data"):
            return 0.0
        time_index = caller.f_locals.get("time_index", getattr(broker, "_i", None))
        try:
            ts = broker._data.index[int(time_index)]
            day = pd.Timestamp(ts).date()
        except Exception:  # noqa: BLE001
            return 0.0
        seen = getattr(broker, "_qd_dp_days", None)
        if seen is None:
            seen = set()
            broker._qd_dp_days = seen
        if day in seen:
            return 0.0
        seen.add(day)
        return float(self.dp * (_D("1") + self.r["gst"]))

    def __call__(self, order_size, price) -> float:
        import inspect
        base = self._statutory(order_size, price)
        caller = inspect.currentframe()
        caller = caller.f_back if caller is not None else None
        try:
            size = float(order_size)
        except (TypeError, ValueError):
            return base
        return base + self._exit_dp(size, caller)


def make_fee_model(segment: str, preset: str = "zerodha", as_of=None, dp_per_scrip=None):
    """Return a backtesting.py commission callable ``fee(order_size, price) -> cash``.

    India's one-sided STT and stamp are split evenly across the two legs (exact when
    entry ≈ exit). For equity delivery, depository charges are added once per exit
    day (Upstox default ₹20 + GST, or ``dp_per_scrip``). ``as_of`` selects the
    statutory schedule (default: today).
    """
    return _IndiaFee(segment, preset, as_of, dp_per_scrip)


def _trade_date_of(row) -> Optional[date]:
    for key in ("ExitTime", "EntryTime"):
        if key in row.index:
            d = _as_date(row.get(key))
            if d is not None:
                return d
    return None


def charges_for_trades(
    trades: pd.DataFrame,
    segment: str,
    preset: str = "zerodha",
    *,
    trade_date=None,
    include_dp: bool = True,
    dp_per_scrip=None,
) -> Dict[str, float]:
    """Aggregate itemised charges across a backtesting.py ``_trades`` frame.

    Delivery DP is charged once per exit date (per scrip per day), not once per
    trade. Pass ``include_dp=False`` to omit it. When ``trade_date`` is set, every
    trade uses that schedule; otherwise each trade uses its exit timestamp.
    """
    seg, pre = resolve_segment_preset(segment, preset)
    agg = _blank()
    if trades is None or trades.empty:
        out = _as_floats(agg)
        out["num_trades"] = 0
        return out

    dp_amount = _q(dp_per_scrip) if dp_per_scrip is not None else _PRESETS[pre]["dp"]
    seen_sell_days: set = set()
    fixed_date = _as_date(trade_date)

    for _, t in trades.iterrows():
        size = abs(float(t["Size"]))
        ep, xp = float(t["EntryPrice"]), float(t["ExitPrice"])
        if float(t["Size"]) >= 0:
            buy_value, sell_value = ep * size, xp * size
        else:
            sell_value, buy_value = ep * size, xp * size
        when = fixed_date if fixed_date is not None else _trade_date_of(t)
        part = _compute_decimal(
            seg, buy_value, sell_value, preset=pre, trade_date=when, include_dp=False,
        )
        for k in ("stt", "stamp_duty", "exchange", "sebi", "brokerage", "gst"):
            agg[k] += part[k]
        if include_dp and seg == "Equity Delivery" and sell_value > 0 and dp_amount > 0:
            day = when or date.today()
            if day not in seen_sell_days:
                seen_sell_days.add(day)
                agg["dp"] += dp_amount
                agg["gst"] += _GST * dp_amount

    agg["total"] = sum(agg[k] for k in ("stt", "stamp_duty", "exchange", "sebi", "brokerage", "gst", "dp"))
    out = _as_floats(agg)
    out["num_trades"] = int(len(trades))
    return out
