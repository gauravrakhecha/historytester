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

**BSE (SENSEX and BANKEX).** ``Futures`` and ``Options`` stay the NSE rows. ``BSE Futures``
and ``BSE Options`` use the same STT, stamp, SEBI and GST as the NSE row in that schedule,
and the same broker preset as NSE futures or options. The exchange charge is the BSE one:
index futures nil, and SENSEX and BANKEX options ₹3,250 per crore of premium (0.000325),
from BSE notice 20240927-37 effective 2024-10-01. These two schedules already apply the
post-2024-10-01 NSE picture to earlier trade dates, so the BSE rows do the same. Earlier BSE option exchange slabs are a separate dated overlay,
``bse_option_schedules``. They change only the BSE Futures and BSE Options
exchange charge on the dates they cover. They do not add NSE schedules and they
do not move the locked NSE round-trip totals. See
``docs/bse-charges-and-reference.md``.

``"SENSEX"`` and ``"BANKEX"`` select ``BSE Options``. ``"SENSEX Futures"`` and
``"BANKEX Futures"`` select ``BSE Futures``.

Exercise STT is not part of a normal premium round-trip. Use
:func:`options_exercise_stt` or ``include_exercise=True``.
"""
from __future__ import annotations

import copy
import json
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Dict, Optional

import pandas as pd

SEGMENTS = [
    "Equity Intraday",
    "Equity Delivery",
    "Futures",
    "Options",
    "BSE Futures",
    "BSE Options",
]
# Segments added after the first editable-charges release. Older saved JSON is
# completed with these on load and save; a missing NSE segment is still an error.
_NEW_SEGMENTS = ("BSE Futures", "BSE Options")
_BROKER_SEGMENT_FROM = {"BSE Futures": "Futures", "BSE Options": "Options"}
_OPTION_SEGMENTS = frozenset({"Options", "BSE Options"})
PRESET_LABELS = ["Zerodha", "Upstox"]
SETTINGS_KEY = "india_charges_json"
BROKERAGE_KINDS = ("zero", "flat", "cap_pct")
RATE_FIELDS = ("stt_buy", "stt_sell", "exercise_stt", "stamp_buy", "exch", "sebi", "gst", "dp")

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
    # BSE notice 20240927-37 (2024-09-27), effective 2024-10-01: index futures nil;
    # SENSEX and BANKEX options ₹3,250 per crore of premium. No IPFT on these rows.
    "BSE Futures": _D("0"),
    "BSE Options": _D("0.000325"),
}
_STAMP = {
    "Equity Intraday": _D("0.00003"),
    "Equity Delivery": _D("0.00015"),
    "Futures": _D("0.00002"),
    "Options": _D("0.00003"),
    # Same stamp rates as NSE F&O (Indian Stamp Act Schedule I Article 56A).
    "BSE Futures": _D("0.00002"),
    "BSE Options": _D("0.00003"),
}

# (stt_buy, stt_sell, exercise_stt) — exercise applies to options intrinsic value only.
_STT_PRE = {
    "Equity Intraday": (_D("0"), _D("0.00025"), _D("0")),
    "Equity Delivery": (_D("0.001"), _D("0.001"), _D("0")),
    "Futures": (_D("0"), _D("0.0002"), _D("0")),
    "Options": (_D("0"), _D("0.001"), _D("0.00125")),
    "BSE Futures": (_D("0"), _D("0.0002"), _D("0")),
    "BSE Options": (_D("0"), _D("0.001"), _D("0.00125")),
}
_STT_POST = {
    "Equity Intraday": (_D("0"), _D("0.00025"), _D("0")),
    "Equity Delivery": (_D("0.001"), _D("0.001"), _D("0")),
    "Futures": (_D("0"), _D("0.0005"), _D("0")),
    "Options": (_D("0"), _D("0.0015"), _D("0.0015")),
    "BSE Futures": (_D("0"), _D("0.0005"), _D("0")),
    "BSE Options": (_D("0"), _D("0.0015"), _D("0.0015")),
}

# kind: zero | flat | cap_pct. cap_pct charges min(cap, pct * order value).
_PRESETS = {
    "zerodha": {
        "Equity Intraday": ("cap_pct", _D("20"), _D("0.0003")),
        "Equity Delivery": ("zero", _D("0"), _D("0")),
        "Futures": ("cap_pct", _D("20"), _D("0.0003")),
        "Options": ("flat", _D("20"), _D("0")),
        "BSE Futures": ("cap_pct", _D("20"), _D("0.0003")),
        "BSE Options": ("flat", _D("20"), _D("0")),
        "dp": _D("0"),
    },
    "upstox": {
        "Equity Intraday": ("cap_pct", _D("20"), _D("0.001")),
        "Equity Delivery": ("flat", _D("20"), _D("0")),
        "Futures": ("cap_pct", _D("20"), _D("0.0005")),
        "Options": ("flat", _D("20"), _D("0")),
        "BSE Futures": ("cap_pct", _D("20"), _D("0.0005")),
        "BSE Options": ("flat", _D("20"), _D("0")),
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
    "bse futures": "BSE Futures",
    "bfo futures": "BSE Futures",
    "bfo_fut": "BSE Futures",
    "sensex futures": "BSE Futures",
    "bankex futures": "BSE Futures",
    "bse options": "BSE Options",
    "bfo options": "BSE Options",
    "bfo_opt": "BSE Options",
    "sensex options": "BSE Options",
    "bankex options": "BSE Options",
    "sensex": "BSE Options",
    "bankex": "BSE Options",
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


def _segment_block(stt_table: dict, seg: str) -> dict:
    stt_buy, stt_sell, exercise = stt_table[seg]
    return {
        "stt_buy": format(stt_buy, "f"),
        "stt_sell": format(stt_sell, "f"),
        "exercise_stt": format(exercise, "f"),
        "stamp_buy": format(_STAMP[seg], "f"),
        "exch": format(_EXCH[seg], "f"),
        "sebi": format(_SEBI, "f"),
        "gst": format(_GST, "f"),
        "dp": "0",
    }


def _broker_block(spec: dict, label: str) -> dict:
    segments = {}
    for seg in SEGMENTS:
        kind, cap, pct = spec[seg]
        segments[seg] = {"kind": kind, "cap": format(cap, "f"), "pct": format(pct, "f")}
    return {"label": label, "dp": format(spec["dp"], "f"), "segments": segments}


def _bse_option_history() -> list[dict]:
    """Dated BSE index-option exchange charges before the 1 Oct 2024 flat rate.

    OpenAlgo Python SDK 2.4.1 recorded these. They were not re-read from the
    notices for this change, so the notes say unverified. NSE rows are not
    copied onto these records: the overlay replaces only the BSE exchange charge
    of whichever STT schedule is already in force. The flat ``options_exch`` is
    what a trade pays when ``nearest_expiry`` is left false. The 2023-11-01
    slabs apply only when the caller passes ``monthly_turnover`` and
    ``nearest_expiry=True`` (nearest-expiry SENSEX, monthly premium).
    """
    return [
        {
            "id": "bse-opt-2020-07-01",
            "effective_from": "2020-07-01",
            "effective_to": "2022-05-01",
            "futures_exch": "0",
            "options_exch": "0",
            "note": (
                "OpenAlgo IN-2020-07-01 through IN-2022-05-01. BSE index option exchange nil. "
                "Unverified here. Does not change NSE rows. Dates before 2020-07-01 stay on the "
                "main schedule (the seeded ₹3,250 rate), because that schedule has no earlier end."
            ),
        },
        {
            "id": "bse-opt-2022-05-02",
            "effective_from": "2022-05-02",
            "effective_to": "2023-10-31",
            "futures_exch": "0",
            "options_exch": "0.00005",
            "note": "OpenAlgo: ₹500 per crore of premium. Unverified here. Does not change NSE rows.",
        },
        {
            "id": "bse-opt-2023-11-01",
            "effective_from": "2023-11-01",
            "effective_to": "2024-05-12",
            "futures_exch": "0",
            "options_exch": "0.00005",
            "exch_slabs": [
                {"upto": "30000000", "rate": "0.00005"},
                {"upto": "", "rate": "0.000375"},
            ],
            "note": (
                "BSE notice 20231020-46 as recorded by OpenAlgo, unverified here. "
                "Nearest-expiry SENSEX options: ₹500 per crore up to ₹3 crore of monthly premium, "
                "then ₹3,750 per crore. Pass monthly_turnover and nearest_expiry=True to select the slab. "
                "The flat options_exch (₹500 per crore) is also the rate recorded for other SENSEX "
                "expiries and for BANKEX. Does not change NSE rows."
            ),
        },
        {
            "id": "bse-opt-2024-05-13",
            "effective_from": "2024-05-13",
            "effective_to": "2024-09-30",
            "futures_exch": "0",
            "options_exch": "0.000495",
            "note": (
                "OpenAlgo IN-2024-05-13 through IN-2024-09-30: ₹4,950 per crore. Unverified here. "
                "From 2024-10-01 the main schedule's ₹3,250 rate applies. Does not change NSE rows."
            ),
        },
    ]


def default_charge_config() -> dict:
    """Seeded statutory schedules and broker presets. These are the hardcoded defaults."""
    return {
        "version": 1,
        "schedules": [
            {
                "id": "pre-2026-04-01",
                "effective_from": "1900-01-01",
                "segments": {seg: _segment_block(_STT_PRE, seg) for seg in SEGMENTS},
            },
            {
                "id": "2026-04-01",
                "effective_from": "2026-04-01",
                "segments": {seg: _segment_block(_STT_POST, seg) for seg in SEGMENTS},
            },
        ],
        "bse_option_schedules": _bse_option_history(),
        "brokers": {
            "zerodha": _broker_block(_PRESETS["zerodha"], "Zerodha"),
            "upstox": _broker_block(_PRESETS["upstox"], "Upstox"),
        },
    }


def _default_segments_as_of(effective_from, defaults: dict) -> dict:
    when = effective_from or "1900-01-01"
    return _schedule_on(when, defaults)["segments"]


def _complete_charge_config(cfg: dict) -> dict:
    """Copy BSE segments onto a config saved before those rows existed.

    Statutory BSE rates come from the seeded schedule in force on that effective
    date. Brokerage is copied from the same broker's NSE futures or options row
    when the user had customised it, and otherwise from the Zerodha preset.
    Existing segment values are left as they are. The caller's dict is not mutated.
    """
    if not isinstance(cfg, dict):
        return cfg
    out = copy.deepcopy(cfg)
    defaults = default_charge_config()
    schedules = out.get("schedules")
    if isinstance(schedules, list):
        for sched in schedules:
            if not isinstance(sched, dict):
                continue
            segments = sched.get("segments")
            if not isinstance(segments, dict):
                continue
            donor = _default_segments_as_of(sched.get("effective_from"), defaults)
            for seg in _NEW_SEGMENTS:
                if seg not in segments and seg in donor:
                    segments[seg] = copy.deepcopy(donor[seg])
    if "bse_option_schedules" not in out:
        out["bse_option_schedules"] = copy.deepcopy(_bse_option_history())
    brokers = out.get("brokers")
    if isinstance(brokers, dict):
        fallback = defaults["brokers"]["zerodha"]["segments"]
        for broker in brokers.values():
            if not isinstance(broker, dict):
                continue
            segments = broker.get("segments")
            if not isinstance(segments, dict):
                continue
            for seg, sibling in _BROKER_SEGMENT_FROM.items():
                if seg in segments:
                    continue
                if sibling in segments:
                    segments[seg] = copy.deepcopy(segments[sibling])
                else:
                    segments[seg] = copy.deepcopy(fallback[seg])
    return out


def _dec(value, field: str) -> tuple[Decimal | None, str | None]:
    try:
        num = _D(str(value).strip())
    except (InvalidOperation, ValueError, AttributeError):
        return None, f"{field} must be a number."
    if not num.is_finite():
        return None, f"{field} must be finite."
    return num, None


def _validate_exch_slabs(slabs, label: str) -> list[str]:
    """Optional turnover slabs. Absent, blank and ``[]`` mean there are none."""
    if slabs is None or slabs == "" or slabs == []:
        return []
    if isinstance(slabs, str):
        text = slabs.strip()
        if text in {"", "[]"}:
            return []
        try:
            slabs = json.loads(text)
        except (TypeError, ValueError):
            return [f"{label} exchange slabs must be a JSON list."]
    if not isinstance(slabs, list):
        return [f"{label} exchange slabs must be a list."]
    errors: list[str] = []
    open_ended = 0
    for i, slab in enumerate(slabs):
        if not isinstance(slab, dict):
            errors.append(f"{label} slab {i + 1} is not an object.")
            continue
        num, err = _dec(slab.get("rate", ""), f"{label} slab {i + 1} rate")
        if err:
            errors.append(err)
        elif num is not None and num < 0:
            errors.append(f"{label} slab {i + 1} rate cannot be negative.")
        elif num is not None and num > _D("0.05"):
            errors.append(f"{label} slab {i + 1} rate cannot exceed 5% (0.05).")
        upto = str(slab.get("upto") or "").strip()
        if not upto:
            open_ended += 1
            if i != len(slabs) - 1:
                errors.append(f"{label} only the last exchange slab can omit upto.")
        else:
            cap, cap_err = _dec(upto, f"{label} slab {i + 1} upto")
            if cap_err:
                errors.append(cap_err)
            elif cap is not None and cap <= 0:
                errors.append(f"{label} slab {i + 1} upto must be greater than zero.")
    if open_ended > 1:
        errors.append(f"{label} can have only one open-ended exchange slab.")
    return errors


def _validate_bse_history(history) -> list[str]:
    if not isinstance(history, list):
        return ["BSE option history must be a list of dated schedules."]
    errors: list[str] = []
    windows: list[tuple[date, date, str]] = []
    for i, row in enumerate(history):
        label = f"BSE history {i + 1}"
        if not isinstance(row, dict):
            errors.append(f"{label} is not an object.")
            continue
        start = _as_date(str(row.get("effective_from") or "").strip())
        end_raw = str(row.get("effective_to") or "").strip()
        end = _as_date(end_raw) if end_raw else None
        if start is None:
            errors.append(f"{label} needs an effective-from date (YYYY-MM-DD).")
        if end_raw and end is None:
            errors.append(f"{label} effective-to must be YYYY-MM-DD.")
        if start is not None and end is not None and end < start:
            errors.append(f"{label} effective-to is before effective-from.")
        ident = str(row.get("id") or "").strip() or label
        for field in ("futures_exch", "options_exch"):
            num, err = _dec(row.get(field, ""), f"{ident} {field}")
            if err:
                errors.append(err)
            elif num is not None and num < 0:
                errors.append(f"{ident} {field} cannot be negative.")
            elif num is not None and num > _D("0.05"):
                errors.append(f"{ident} {field} cannot exceed 5% (0.05).")
        errors.extend(_validate_exch_slabs(row.get("exch_slabs"), ident))
        if start is not None and end is not None:
            windows.append((start, end, ident))
    windows.sort()
    for prev, nxt in zip(windows, windows[1:]):
        if nxt[0] <= prev[1]:
            errors.append(f"BSE history {prev[2]} overlaps {nxt[2]}.")
    return errors


def validate_charge_config(cfg) -> list[str]:
    """Return human-readable errors. An empty list means the config can be saved."""
    errors: list[str] = []
    if not isinstance(cfg, dict):
        return ["Charges config must be a JSON object."]
    schedules = cfg.get("schedules")
    brokers = cfg.get("brokers")
    if not isinstance(schedules, list) or not schedules:
        errors.append("Add at least one rate schedule.")
        schedules = []
    if not isinstance(brokers, dict) or not brokers:
        errors.append("Add at least one broker preset.")
        brokers = {}
    seen_dates: set[str] = set()
    for i, sched in enumerate(schedules):
        if not isinstance(sched, dict):
            errors.append(f"Schedule {i + 1} is not an object.")
            continue
        raw_date = str(sched.get("effective_from") or "").strip()
        parsed = _as_date(raw_date)
        label = raw_date or f"#{i + 1}"
        if parsed is None:
            errors.append(f"Schedule {label} needs an effective-from date (YYYY-MM-DD).")
        elif raw_date in seen_dates:
            errors.append(f"Two schedules share the effective date {raw_date}.")
        else:
            seen_dates.add(raw_date)
        raw_to = str(sched.get("effective_to") or "").strip()
        if raw_to:
            parsed_to = _as_date(raw_to)
            if parsed_to is None:
                errors.append(f"Schedule {label} effective-to must be YYYY-MM-DD.")
            elif parsed is not None and parsed_to < parsed:
                errors.append(f"Schedule {label} effective-to is before effective-from.")
        segments = sched.get("segments") if isinstance(sched.get("segments"), dict) else {}
        for seg in SEGMENTS:
            block = segments.get(seg)
            if not isinstance(block, dict):
                errors.append(f"Schedule {label} is missing {seg}.")
                continue
            for field in RATE_FIELDS:
                num, err = _dec(block.get(field, ""), f"{label} {seg} {field}")
                if err:
                    errors.append(err)
                    continue
                assert num is not None
                if num < 0:
                    errors.append(f"{label} {seg} {field} cannot be negative.")
                elif field == "gst" and num > _D("0.28"):
                    errors.append(f"{label} {seg} GST cannot exceed 28%.")
                elif field == "dp" and num > _D("5000"):
                    errors.append(f"{label} {seg} DP cannot exceed ₹5000 per scrip.")
                elif field != "dp" and field != "gst" and num > _D("0.05"):
                    errors.append(f"{label} {seg} {field} cannot exceed 5% (0.05).")
            errors.extend(_validate_exch_slabs(block.get("exch_slabs"), f"{label} {seg}"))
    seen_labels: set[str] = set()
    for key, broker in brokers.items():
        name = str(key).strip()
        if not name or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,40}", name):
            errors.append(f"Broker id {key!r} must be a short lowercase slug.")
        if not isinstance(broker, dict):
            errors.append(f"Broker {name} is not an object.")
            continue
        label = str(broker.get("label") or "").strip()
        if not label:
            errors.append(f"Broker {name} needs a display name.")
        elif label.lower() in seen_labels:
            errors.append(f"Two brokers share the name {label}.")
        else:
            seen_labels.add(label.lower())
        if "dp" in broker and str(broker.get("dp")).strip() != "":
            num, err = _dec(broker.get("dp"), f"{label or name} DP")
            if err:
                errors.append(err)
            elif num is not None and num < 0:
                errors.append(f"{label or name} DP cannot be negative.")
            elif num is not None and num > _D("5000"):
                errors.append(f"{label or name} DP cannot exceed ₹5000 per scrip.")
        segments = broker.get("segments") if isinstance(broker.get("segments"), dict) else {}
        for seg in SEGMENTS:
            block = segments.get(seg)
            if not isinstance(block, dict):
                errors.append(f"Broker {label or name} is missing {seg}.")
                continue
            kind = str(block.get("kind") or "").strip()
            if kind not in BROKERAGE_KINDS:
                errors.append(f"{label or name} {seg} kind must be zero, flat, or cap_pct.")
            for field, limit in (("cap", _D("100000")), ("pct", _D("0.05"))):
                num, err = _dec(block.get(field, "0"), f"{label or name} {seg} {field}")
                if err:
                    errors.append(err)
                elif num is not None and num < 0:
                    errors.append(f"{label or name} {seg} {field} cannot be negative.")
                elif num is not None and num > limit:
                    errors.append(f"{label or name} {seg} {field} is above the allowed bound.")
    history = cfg.get("bse_option_schedules", None)
    if history is not None:
        errors.extend(_validate_bse_history(history))
    return errors


def load_charge_config() -> dict:
    """Active charges. Empty or invalid stored JSON falls back to the seeded defaults.

    Read on every calculation via the settings cache, which is cleared on save,
    so the next backtest in this process sees the edit without a restart.
    """
    raw = ""
    try:
        from quantdesk.core import settings_repo
        raw = settings_repo.get(SETTINGS_KEY, "") or ""
    except Exception:  # noqa: BLE001
        raw = ""
    if not str(raw).strip():
        return default_charge_config()
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return default_charge_config()
    data = _complete_charge_config(data)
    if validate_charge_config(data):
        return default_charge_config()
    return data


def save_charge_config(cfg: dict) -> list[str]:
    """Persist ``cfg``. Returns validation errors and writes nothing when they are present."""
    cfg = _complete_charge_config(cfg)
    errors = validate_charge_config(cfg)
    if errors:
        return errors
    from quantdesk.core import settings_repo
    settings_repo.save({SETTINGS_KEY: json.dumps(cfg, separators=(",", ":"))})
    return []


def reset_charge_config() -> dict:
    """Drop the stored override so calculations use the seeded defaults again."""
    from quantdesk.core import settings_repo
    settings_repo.save({SETTINGS_KEY: ""})
    return default_charge_config()


def export_charge_config_json(cfg: dict | None = None) -> str:
    return json.dumps(cfg if cfg is not None else load_charge_config(), indent=2)


def export_charge_schedules_csv(cfg: dict | None = None) -> str:
    """Flat CSV of every statutory segment row, including exchange slabs."""
    import csv
    import io
    data = cfg if cfg is not None else load_charge_config()
    fields = ("schedule_id", "effective_from", "effective_to", "segment", *RATE_FIELDS, "exch_slabs")
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fields, lineterminator="\n")
    writer.writeheader()
    for sched in data.get("schedules") or []:
        segments = sched.get("segments") or {}
        for seg in SEGMENTS:
            block = segments.get(seg) or {}
            row = {
                "schedule_id": sched.get("id") or "",
                "effective_from": sched.get("effective_from") or "",
                "effective_to": sched.get("effective_to") or "",
                "segment": seg,
            }
            for field in RATE_FIELDS:
                row[field] = block.get(field, "")
            slabs = block.get("exch_slabs") or []
            row["exch_slabs"] = json.dumps(slabs, separators=(",", ":")) if slabs else ""
            writer.writerow(row)
    return buf.getvalue()


def export_bse_history_csv(cfg: dict | None = None) -> str:
    import csv
    import io
    data = cfg if cfg is not None else load_charge_config()
    fields = ("id", "effective_from", "effective_to", "futures_exch", "options_exch", "exch_slabs", "note")
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fields, lineterminator="\n")
    writer.writeheader()
    for row in data.get("bse_option_schedules") or []:
        out = {field: row.get(field, "") for field in fields}
        slabs = row.get("exch_slabs") or []
        out["exch_slabs"] = json.dumps(slabs, separators=(",", ":")) if slabs else ""
        writer.writerow(out)
    return buf.getvalue()


def import_charge_config_json(text: str) -> tuple[dict | None, list[str]]:
    try:
        data = json.loads(text)
    except (TypeError, ValueError) as exc:
        return None, [f"JSON could not be parsed: {exc}"]
    data = _complete_charge_config(data)
    errors = validate_charge_config(data)
    if errors:
        return None, errors
    save_errors = save_charge_config(data)
    if save_errors:
        return None, save_errors
    return data, []


def _active(cfg: dict | None = None) -> dict:
    return cfg if cfg is not None else load_charge_config()


def _sorted_schedules(cfg: dict) -> list[dict]:
    return sorted(cfg["schedules"], key=lambda s: str(s.get("effective_from") or ""))


def _schedule_covers(sched: dict, day: date) -> bool:
    start = _as_date(sched.get("effective_from"))
    if start is None or start > day:
        return False
    raw_end = str(sched.get("effective_to") or "").strip()
    if not raw_end:
        return True
    end = _as_date(raw_end)
    return end is not None and day <= end


def _schedule_on(trade_date, cfg: dict | None = None) -> dict:
    """Latest schedule whose window contains ``trade_date``.

    A blank ``effective_to`` means the schedule is still open. When every
    matching schedule is open-ended this is the latest ``effective_from`` on or
    before the date, which is how the two seeded STT schedules are chosen.
    """
    cfg = _active(cfg)
    d = _as_date(trade_date) or date.today()
    ordered = _sorted_schedules(cfg)
    covering = [sched for sched in ordered if _schedule_covers(sched, d)]
    if covering:
        return covering[-1]
    chosen = ordered[0]
    for sched in ordered:
        start = _as_date(sched.get("effective_from"))
        if start is not None and start <= d:
            chosen = sched
    return chosen


def _bse_history_on(trade_date, cfg: dict | None = None) -> dict | None:
    """BSE exchange overlay in force on ``trade_date``, or None after 2024-09-30."""
    cfg = _active(cfg)
    rows = cfg.get("bse_option_schedules")
    if not isinstance(rows, list) or not rows:
        return None
    day = _as_date(trade_date) or date.today()
    chosen = None
    for row in rows:
        if not isinstance(row, dict) or not _schedule_covers(row, day):
            continue
        if chosen is None or str(row.get("effective_from") or "") >= str(chosen.get("effective_from") or ""):
            chosen = row
    return chosen


def bse_option_schedule_for(trade_date=None, cfg: dict | None = None) -> str:
    """Id of the BSE option exchange overlay on ``trade_date``, or ``""`` when none applies."""
    row = _bse_history_on(trade_date, cfg)
    if not row:
        return ""
    return str(row.get("id") or row.get("effective_from") or "")


def _apply_bse_history(seg: str, block: dict, trade_date, cfg: dict) -> dict:
    if seg not in ("BSE Futures", "BSE Options"):
        return block
    hist = _bse_history_on(trade_date, cfg)
    if not hist:
        return block
    out = dict(block)
    if seg == "BSE Futures":
        out["exch"] = str(hist.get("futures_exch", out.get("exch", "0")))
        out.pop("exch_slabs", None)
        return out
    out["exch"] = str(hist.get("options_exch", out.get("exch")))
    if hist.get("exch_slabs"):
        out["exch_slabs"] = hist["exch_slabs"]
    else:
        out.pop("exch_slabs", None)
    return out


def _exch_amount(block: dict, monthly_turnover, nearest_expiry: bool) -> Decimal:
    """Flat exchange rate, or a turnover slab for nearest-expiry SENSEX options."""
    slabs = block.get("exch_slabs")
    if nearest_expiry and monthly_turnover is not None and isinstance(slabs, list) and slabs:
        turnover = _q(monthly_turnover)
        chosen = None
        for slab in slabs:
            if not isinstance(slab, dict):
                continue
            chosen = _q(slab.get("rate") or 0)
            upto = str(slab.get("upto") or "").strip()
            if not upto or turnover <= _q(upto):
                return chosen
        if chosen is not None:
            return chosen
    return _q(block["exch"])


def preset_labels(cfg: dict | None = None) -> list[str]:
    """Display names of the saved broker presets, in storage order."""
    cfg = _active(cfg)
    return [str(b.get("label") or key) for key, b in cfg["brokers"].items()]


def normalize_preset(preset: Optional[str], cfg: dict | None = None) -> str:
    cfg = _active(cfg)
    key = str(preset or "zerodha").strip().lower()
    brokers = cfg["brokers"]
    if key in brokers:
        return key
    for bid, broker in brokers.items():
        if str(broker.get("label") or "").strip().lower() == key:
            return bid
    if "zerodha" in brokers:
        return "zerodha"
    return next(iter(brokers))


def resolve_segment_preset(segment: Optional[str], preset: Optional[str] = None, cfg: dict | None = None) -> tuple[str, str]:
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
    return seg, normalize_preset(preset or embedded or "zerodha", cfg)


def schedule_for(trade_date=None, cfg: dict | None = None) -> str:
    """Id of the schedule in force on ``trade_date`` (default: today).

    The seeded schedules keep the ids ``pre-2026-04-01`` and ``2026-04-01``.
    A schedule you add is identified by its effective date when it has no id.
    The pre-October 2024 BSE option exchange rows are an overlay
    (:func:`bse_option_schedule_for`); they do not change this id.
    """
    sched = _schedule_on(trade_date, cfg)
    return str(sched.get("id") or sched.get("effective_from") or "")


def _rates(
    segment: str,
    trade_date=None,
    cfg: dict | None = None,
    *,
    monthly_turnover=None,
    nearest_expiry: bool = False,
) -> dict:
    cfg = _active(cfg)
    seg, _ = resolve_segment_preset(segment, cfg=cfg)
    block = _apply_bse_history(seg, _schedule_on(trade_date, cfg)["segments"][seg], trade_date, cfg)
    return {
        "segment": seg,
        "stt_buy": _q(block["stt_buy"]),
        "stt_sell": _q(block["stt_sell"]),
        "exercise_stt": _q(block["exercise_stt"]),
        "stamp_buy": _q(block["stamp_buy"]),
        "exch": _exch_amount(block, monthly_turnover, nearest_expiry),
        "sebi": _q(block["sebi"]),
        "gst": _q(block["gst"]),
        "dp": _q(block.get("dp") or 0),
    }


def _order_brokerage(preset: str, segment: str, order_value: Decimal, cfg: dict | None = None) -> Decimal:
    if order_value <= 0:
        return _D("0")
    cfg = _active(cfg)
    seg, pre = resolve_segment_preset(segment, preset, cfg)
    block = cfg["brokers"][pre]["segments"][seg]
    kind = str(block.get("kind") or "zero")
    cap = _q(block.get("cap") or 0)
    pct = _q(block.get("pct") or 0)
    if kind == "zero":
        raw = _D("0")
    elif kind == "flat":
        raw = cap
    else:  # cap_pct — min(₹ cap, percent of order). Futures uses this percentage cap.
        raw = min(cap, pct * order_value)
    if seg in ("Equity Intraday", "Equity Delivery"):
        raw = min(raw, order_value * _CASH_BROKERAGE_CAP)
    return raw


def default_dp(preset: str, segment: str, trade_date=None, cfg: dict | None = None) -> Decimal:
    """Per-scrip delivery-sell DP before GST.

    The broker amount wins when it is set (Zerodha ₹0, Upstox ₹20). A blank broker
    DP falls back to that segment's DP on the schedule in force.
    """
    cfg = _active(cfg)
    seg, pre = resolve_segment_preset(segment, preset, cfg)
    if seg != "Equity Delivery":
        return _D("0")
    raw = cfg["brokers"][pre].get("dp", None)
    if raw is None or str(raw).strip() == "":
        return _rates(seg, trade_date, cfg)["dp"]
    return _q(raw)


def options_exercise_stt(intrinsic_value, trade_date=None, *, segment: str = "Options") -> float:
    """STT on an exercised option: rate × intrinsic value (settlement), not premium.

    0.125% before 2026-04-01 and 0.15% from that date (Upstox statutory table).
    ``segment`` selects the options row (``Options`` or ``BSE Options``). The seeded
    schedules use the same exercise rate on both.
    """
    return float(_rates(segment, trade_date)["exercise_stt"] * _q(intrinsic_value))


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
    monthly_turnover=None,
    nearest_expiry: bool = False,
) -> Dict[str, Decimal]:
    seg, pre = resolve_segment_preset(segment, preset)
    r = _rates(
        seg, trade_date, monthly_turnover=monthly_turnover, nearest_expiry=nearest_expiry,
    )
    bv, sv = _q(buy_value), _q(sell_value)
    stt = r["stt_buy"] * bv + r["stt_sell"] * sv
    if include_exercise and seg in _OPTION_SEGMENTS:
        stt += r["exercise_stt"] * _q(intrinsic_value or 0)
    stamp = r["stamp_buy"] * bv
    exch = r["exch"] * (bv + sv)
    sebi = r["sebi"] * (bv + sv)
    brokerage = _order_brokerage(pre, seg, bv) + _order_brokerage(pre, seg, sv)
    dp = _D("0")
    if include_dp and seg == "Equity Delivery" and sv > 0:
        dp = _q(dp_per_scrip) if dp_per_scrip is not None else default_dp(pre, seg, trade_date)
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
    monthly_turnover=None,
    nearest_expiry: bool = False,
) -> Dict[str, float]:
    """Itemised charges for one round-trip (buy-leg and sell-leg notionals).

    Options notionals are premium × quantity. ``include_dp`` adds the preset's
    per-scrip delivery-sell DP (Upstox default ₹20) plus GST on it. ``include_exercise``
    adds exercise STT on ``intrinsic_value`` and does not replace premium STT.
    ``monthly_turnover`` and ``nearest_expiry`` select a BSE option exchange slab
    when the trade date falls in a slab schedule. Omit them to use that schedule's
    flat exchange rate.
    """
    return _as_floats(_compute_decimal(
        segment, buy_value, sell_value, preset=preset, trade_date=trade_date,
        include_dp=include_dp, dp_per_scrip=dp_per_scrip,
        include_exercise=include_exercise, intrinsic_value=intrinsic_value,
        monthly_turnover=monthly_turnover, nearest_expiry=nearest_expiry,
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
            self.dp = default_dp(self.pre, self.seg, as_of)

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

    dp_amount = None if dp_per_scrip is None else _q(dp_per_scrip)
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
        if include_dp and seg == "Equity Delivery" and sell_value > 0:
            charge = dp_amount if dp_amount is not None else default_dp(pre, seg, when)
            if charge > 0:
                day = when or date.today()
                if day not in seen_sell_days:
                    seen_sell_days.add(day)
                    agg["dp"] += charge
                    agg["gst"] += _rates(seg, when)["gst"] * charge

    agg["total"] = sum(agg[k] for k in ("stt", "stamp_duty", "exchange", "sebi", "brokerage", "gst", "dp"))
    out = _as_floats(agg)
    out["num_trades"] = int(len(trades))
    return out
