"""Editable instrument reference rows, one per underlying, exchange and segment.

Seeded from :mod:`quantdesk.costs.reference` (OpenAlgo Python SDK 2.4.1 tables,
MIT, Copyright (c) 2024-2026 Rajandran R). The full permission notice stays in
that module. QuantDesk stays AGPL-3.0-or-later.

A row's effective window is the trade-date window. Lot rows also carry the
contract-expiry window the dated lot tables need, because two expiries of one
index can have different lots on the same trade date. Blank cells mean "this
row does not set that field". Add a row to introduce MIDCPNIFTY, BANKEX, or a
new effective date. No code edit is required.
"""
from __future__ import annotations

import csv
import io
import json
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Optional

SETTINGS_KEY = "instrument_rules_json"

COLUMNS = (
    "underlying", "exchange", "segment",
    "effective_from", "effective_to", "expiry_from", "expiry_to",
    "lot_size", "weekly_expiry", "monthly_expiry", "strike_step",
    "tick_size", "freeze_qty",
    "session_open", "session_close", "square_off",
    "charge_segment", "verified", "openalgo_status", "source", "notes",
)

_WEEKDAYS = {
    "MON": "Monday", "TUE": "Tuesday", "WED": "Wednesday", "THU": "Thursday", "FRI": "Friday",
    "NONE": None,
    "MONDAY": "Monday", "TUESDAY": "Tuesday", "WEDNESDAY": "Wednesday",
    "THURSDAY": "Thursday", "FRIDAY": "Friday",
}
_WEEKDAY_CODE = {name: code for code, name in _WEEKDAYS.items() if name and len(code) == 3}
_SLUG = re.compile(r"^[A-Z][A-Z0-9]{0,24}$")
_EXCHANGE = re.compile(r"^[A-Z0-9]{2,8}$")
_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_CHARGE_SEGMENTS = (
    "Equity Intraday", "Equity Delivery", "Futures", "Options", "BSE Futures", "BSE Options",
    "SENSEX", "BANKEX", "SENSEX Futures", "BANKEX Futures",
)

ATTRIBUTION = (
    "Lot size, expiry weekday and strike step are adapted from the OpenAlgo Python SDK 2.4.1 "
    "tables lot_sizes.csv, expiry_rules.csv and strike_steps.csv (MIT License, "
    "Copyright (c) 2024-2026 Rajandran R). The full permission notice is in "
    "quantdesk/costs/reference.py. Tick size 0.05, the 09:15–15:30 session and the 15:15 "
    "square-off are QuantDesk defaults on each lot row, not part of that verification. "
    "Freeze quantity is left blank until you fill it. QuantDesk stays AGPL-3.0-or-later."
)

# charge_segment stored on a seed row, and the legacy string charges_segment() returns
# for that symbol when the user has not changed the mapping.
_SEED_CHARGE = {
    ("NIFTY", "Options"): "Options",
    ("NIFTY", "Futures"): "Futures",
    ("BANKNIFTY", "Options"): "Options",
    ("BANKNIFTY", "Futures"): "Futures",
    ("FINNIFTY", "Options"): "Options",
    ("FINNIFTY", "Futures"): "Futures",
    ("SENSEX", "Options"): "BSE Options",
    ("SENSEX", "Futures"): "BSE Futures",
    ("BANKEX", "Options"): "BSE Options",
    ("BANKEX", "Futures"): "BSE Futures",
}
_LEGACY_CHARGE = {
    ("SENSEX", "Options"): "SENSEX",
    ("SENSEX", "Futures"): "SENSEX Futures",
    ("BANKEX", "Options"): "BANKEX",
    ("BANKEX", "Futures"): "BANKEX Futures",
}

_compiled_key: str | None = None
_compiled_value: dict | None = None


def _blank() -> dict:
    return {col: "" for col in COLUMNS}


def _as_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"1", "true", "yes", "y"}


def _openalgo_status_text(value) -> str:
    text = str(value or "").strip().lower()
    return text if text in {"verified", "unverified"} else ""


def _profile(symbol: str, segment: str) -> dict:
    charge = _SEED_CHARGE.get((symbol, segment), "Options" if segment == "Options" else "Futures")
    exchange = "BFO" if symbol in {"SENSEX", "BANKEX"} else "NFO"
    return {
        "exchange": exchange,
        "tick_size": "0.05",
        "freeze_qty": "",
        "session_open": "09:15",
        "session_close": "15:30",
        "square_off": "15:15",
        "charge_segment": charge,
    }


def default_instrument_rules() -> dict:
    """One Futures row and one Options row for every seeded reference record."""
    from quantdesk.costs.reference import seed_tables
    tables = seed_tables()
    rows: list[dict] = []
    for symbol, exchange, valid_from, valid_to, expiry_from, expiry_to, lot, source, status, note in tables["lots"]:
        for segment in ("Futures", "Options"):
            row = _blank()
            row.update({
                "underlying": symbol,
                "exchange": exchange,
                "segment": segment,
                "effective_from": valid_from,
                "effective_to": valid_to,
                "expiry_from": expiry_from,
                "expiry_to": expiry_to,
                "lot_size": str(int(lot)),
                "verified": False,
                "openalgo_status": status if status in {"verified", "unverified"} else "unverified",
                "source": source,
                "notes": note,
            })
            row.update(_profile(symbol, segment))
            row["exchange"] = exchange
            rows.append(row)
    for symbol, exchange, series, valid_from, valid_to, weekday, source, status, note in tables["expiries"]:
        for segment in ("Futures", "Options"):
            row = _blank()
            row.update({
                "underlying": symbol,
                "exchange": exchange,
                "segment": segment,
                "effective_from": valid_from,
                "effective_to": valid_to,
                "verified": False,
                "openalgo_status": status if status in {"verified", "unverified"} else "unverified",
                "source": source,
                "notes": note,
            })
            field = "weekly_expiry" if series == "weekly" else "monthly_expiry"
            row[field] = weekday
            rows.append(row)
    for symbol, exchange, valid_from, valid_to, step, source, status, note in tables["strikes"]:
        for segment in ("Futures", "Options"):
            row = _blank()
            row.update({
                "underlying": symbol,
                "exchange": exchange,
                "segment": segment,
                "effective_from": valid_from,
                "effective_to": valid_to,
                "strike_step": str(int(step)),
                "verified": False,
                "openalgo_status": status if status in {"verified", "unverified"} else "unverified",
                "source": source,
                "notes": note,
            })
            rows.append(row)
    return {"version": 1, "attribution": ATTRIBUTION, "rows": rows}


def _cell(value) -> str:
    if value is None or (isinstance(value, float) and value != value):
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value).strip()


def _parse_date(value, field: str, *, required: bool) -> tuple[date | None, str | None]:
    text = _cell(value)
    if not text:
        if required:
            return None, f"{field} is required (YYYY-MM-DD)."
        return None, None
    try:
        return date.fromisoformat(text[:10]), None
    except ValueError:
        return None, f"{field} must be YYYY-MM-DD."


def _weekday_code(value, field: str) -> tuple[str, str | None]:
    text = _cell(value).upper().replace(" ", "")
    if not text:
        return "", None
    if text in {"NONE", "NO", "DISCONTINUED"}:
        return "NONE", None
    if text in _WEEKDAYS and len(text) == 3:
        return text, None
    mapped = _WEEKDAY_CODE.get(text.title() if text.isalpha() else "")
    # "THURSDAY" is in _WEEKDAYS as a long key.
    if text in _WEEKDAYS and _WEEKDAYS[text] is not None:
        return _WEEKDAY_CODE[_WEEKDAYS[text]], None
    if mapped:
        return mapped, None
    return "", f"{field} must be Mon–Fri, NONE, or blank."


def _whole(value, field: str, *, positive: bool) -> tuple[str, str | None]:
    text = _cell(value)
    if not text:
        return "", None
    try:
        num = Decimal(text)
    except (InvalidOperation, ValueError):
        return "", f"{field} must be a whole number."
    if num != num.to_integral_value():
        return "", f"{field} must be a whole number."
    if positive and num <= 0:
        return "", f"{field} must be greater than zero."
    if not positive and num < 0:
        return "", f"{field} cannot be negative."
    return str(int(num)), None


def _decimal_text(value, field: str) -> tuple[str, str | None]:
    text = _cell(value)
    if not text:
        return "", None
    try:
        num = Decimal(text)
    except (InvalidOperation, ValueError):
        return "", f"{field} must be a number."
    if not num.is_finite() or num < 0:
        return "", f"{field} cannot be negative."
    if num > Decimal("100000"):
        return "", f"{field} is above the allowed bound."
    return format(num, "f"), None


def normalize_row(raw: dict, index: int) -> tuple[dict | None, list[str]]:
    """Return a cleaned row, or errors. ``index`` is the 1-based display number."""
    label = f"Row {index}"
    if not isinstance(raw, dict):
        return None, [f"{label} is not an object."]
    errors: list[str] = []
    underlying = _cell(raw.get("underlying")).upper().replace(" ", "")
    if not _SLUG.fullmatch(underlying):
        errors.append(f"{label} underlying must be a short symbol such as NIFTY or MIDCPNIFTY.")
    exchange = _cell(raw.get("exchange")).upper()
    if not _EXCHANGE.fullmatch(exchange):
        errors.append(f"{label} exchange must be a short code such as NFO or BFO.")
    segment_raw = _cell(raw.get("segment")).lower()
    if segment_raw in {"futures", "future", "fut"}:
        segment = "Futures"
    elif segment_raw in {"options", "option", "opt"}:
        segment = "Options"
    else:
        segment = ""
        errors.append(f"{label} segment must be Futures or Options.")
    start, err = _parse_date(raw.get("effective_from"), f"{label} effective_from", required=True)
    if err:
        errors.append(err)
    end, err = _parse_date(raw.get("effective_to"), f"{label} effective_to", required=False)
    if err:
        errors.append(err)
    elif start is not None and end is not None and end < start:
        errors.append(f"{label} effective_to is before effective_from.")
    exp_from, err = _parse_date(raw.get("expiry_from"), f"{label} expiry_from", required=False)
    if err:
        errors.append(err)
    exp_to, err = _parse_date(raw.get("expiry_to"), f"{label} expiry_to", required=False)
    if err:
        errors.append(err)
    elif exp_from is not None and exp_to is not None and exp_to < exp_from:
        errors.append(f"{label} expiry_to is before expiry_from.")
    lot, err = _whole(raw.get("lot_size"), f"{label} lot_size", positive=True)
    if err:
        errors.append(err)
    step, err = _whole(raw.get("strike_step"), f"{label} strike_step", positive=True)
    if err:
        errors.append(err)
    freeze, err = _whole(raw.get("freeze_qty"), f"{label} freeze_qty", positive=False)
    if err:
        errors.append(err)
    weekly, err = _weekday_code(raw.get("weekly_expiry"), f"{label} weekly_expiry")
    if err:
        errors.append(err)
    monthly, err = _weekday_code(raw.get("monthly_expiry"), f"{label} monthly_expiry")
    if err:
        errors.append(err)
    tick, err = _decimal_text(raw.get("tick_size"), f"{label} tick_size")
    if err:
        errors.append(err)
    clocks = {}
    for field in ("session_open", "session_close", "square_off"):
        text = _cell(raw.get(field))
        if text and not _HHMM.fullmatch(text):
            errors.append(f"{label} {field} must be HH:MM or blank.")
        clocks[field] = text
    charge = _cell(raw.get("charge_segment"))
    if charge and charge not in _CHARGE_SEGMENTS:
        errors.append(
            f"{label} charge_segment must be one of {', '.join(_CHARGE_SEGMENTS)}, or blank."
        )
    has_rule = any((
        lot, step, weekly, monthly, tick, freeze, charge,
        clocks["session_open"], clocks["session_close"], clocks["square_off"],
    ))
    if not has_rule:
        errors.append(f"{label} needs a lot, expiry weekday, strike step, tick, freeze, session, or charge segment.")
    if errors:
        return None, errors
    row = _blank()
    row.update({
        "underlying": underlying,
        "exchange": exchange,
        "segment": segment,
        "effective_from": start.isoformat() if start else "",
        "effective_to": end.isoformat() if end else "",
        "expiry_from": exp_from.isoformat() if exp_from else "",
        "expiry_to": exp_to.isoformat() if exp_to else "",
        "lot_size": lot,
        "weekly_expiry": weekly,
        "monthly_expiry": monthly,
        "strike_step": step,
        "tick_size": tick,
        "freeze_qty": freeze,
        "session_open": clocks["session_open"],
        "session_close": clocks["session_close"],
        "square_off": clocks["square_off"],
        "charge_segment": charge,
        "verified": _as_bool(raw.get("verified")),
        "openalgo_status": _openalgo_status_text(raw.get("openalgo_status")) or "unverified",
        "source": _cell(raw.get("source"))[:500],
        "notes": _cell(raw.get("notes"))[:1000],
    })
    # Rows saved before openalgo_status existed stored OpenAlgo's flag in `verified`.
    # Keep that flag as openalgo_status and leave QuantDesk's checkbox unset.
    if "openalgo_status" not in raw:
        row["openalgo_status"] = "verified" if row["verified"] else "unverified"
        row["verified"] = False
    return row, []


def validate_instrument_rules(cfg) -> list[str]:
    if not isinstance(cfg, dict):
        return ["Instrument rules must be a JSON object."]
    rows = cfg.get("rows")
    if not isinstance(rows, list) or not rows:
        return ["Add at least one instrument row."]
    errors: list[str] = []
    for i, raw in enumerate(rows, start=1):
        _row, row_errors = normalize_row(raw if isinstance(raw, dict) else {}, i)
        errors.extend(row_errors)
    return errors


def _clean_config(cfg: dict) -> dict:
    rows = []
    for i, raw in enumerate(cfg.get("rows") or [], start=1):
        row, _errors = normalize_row(raw, i)
        if row is not None:
            rows.append(row)
    return {
        "version": 1,
        "attribution": str(cfg.get("attribution") or ATTRIBUTION),
        "rows": rows,
    }


def _stored() -> str:
    try:
        from quantdesk.core import settings_repo
        return str(settings_repo.get(SETTINGS_KEY, "") or "")
    except Exception:  # noqa: BLE001
        return ""


def has_override() -> bool:
    return bool(_stored().strip())


def load_instrument_rules() -> dict:
    raw = _stored().strip()
    if not raw:
        return default_instrument_rules()
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return default_instrument_rules()
    if validate_instrument_rules(data):
        return default_instrument_rules()
    return _clean_config(data)


def save_instrument_rules(cfg: dict) -> list[str]:
    errors = validate_instrument_rules(cfg)
    if errors:
        return errors
    global _compiled_key, _compiled_value
    cleaned = _clean_config(cfg)
    from quantdesk.core import settings_repo
    settings_repo.save({SETTINGS_KEY: json.dumps(cleaned, separators=(",", ":"))})
    _compiled_key = None
    _compiled_value = None
    return []


def reset_instrument_rules() -> dict:
    global _compiled_key, _compiled_value
    from quantdesk.core import settings_repo
    settings_repo.save({SETTINGS_KEY: ""})
    _compiled_key = None
    _compiled_value = None
    return default_instrument_rules()


def export_instrument_rules_json(cfg: dict | None = None) -> str:
    return json.dumps(cfg if cfg is not None else load_instrument_rules(), indent=2)


def import_instrument_rules_json(text: str) -> tuple[dict | None, list[str]]:
    try:
        data = json.loads(text)
    except (TypeError, ValueError) as exc:
        return None, [f"JSON could not be parsed: {exc}"]
    errors = validate_instrument_rules(data)
    if errors:
        return None, errors
    save_errors = save_instrument_rules(data)
    if save_errors:
        return None, save_errors
    return _clean_config(data), []


def export_instrument_csv(cfg: dict | None = None) -> str:
    data = cfg if cfg is not None else load_instrument_rules()
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(COLUMNS), lineterminator="\n")
    writer.writeheader()
    for row in data.get("rows") or []:
        out = {col: row.get(col, "") for col in COLUMNS}
        if isinstance(out["verified"], bool):
            out["verified"] = "true" if out["verified"] else "false"
        writer.writerow(out)
    return buf.getvalue()


def import_instrument_csv(text: str) -> tuple[dict | None, list[str]]:
    try:
        reader = csv.DictReader(io.StringIO(text))
    except csv.Error as exc:
        return None, [f"CSV could not be parsed: {exc}"]
    if not reader.fieldnames or "underlying" not in reader.fieldnames:
        return None, ["CSV needs a header row with an underlying column."]
    rows = []
    for raw in reader:
        if raw is None:
            continue
        if not any(_cell(value) for value in raw.values()):
            continue
        rows.append({col: raw.get(col, "") for col in COLUMNS})
    cfg = {"version": 1, "attribution": ATTRIBUTION, "rows": rows}
    errors = validate_instrument_rules(cfg)
    if errors:
        return None, errors
    save_errors = save_instrument_rules(cfg)
    if save_errors:
        return None, save_errors
    return _clean_config(cfg), []


def _parse_bound(text: str) -> Optional[date]:
    return date.fromisoformat(text) if text else None


def _canonical_segment(segment: str | None) -> str:
    text = str(segment or "").strip().lower()
    if "fut" in text:
        return "Futures"
    return "Options"


def _filter_segment(rows: list[dict], segment: str | None) -> list[dict]:
    if not rows or not any(row.get("segment") for row in rows):
        return list(rows)
    if segment is None:
        preferred = [row for row in rows if str(row.get("segment") or "") in {"", "Options"}]
        return preferred or list(rows)
    want = _canonical_segment(segment)
    chosen = [row for row in rows if str(row.get("segment") or "") in {"", want}]
    return chosen or list(rows)


def compile_rows(rows: list[dict]) -> dict:
    """Reference-module records.

    ``user`` marks a Settings row. ``verified`` is QuantDesk's own checkbox.
    ``openalgo_status`` is OpenAlgo's flag and is not copied into ``verified``.
    """
    lots, expiries, strikes = [], [], []
    for row in rows:
        common = {
            "symbol": row["underlying"],
            "exchange": row["exchange"],
            "segment": row["segment"],
            "valid_from": date.fromisoformat(row["effective_from"]),
            "valid_to": _parse_bound(row.get("effective_to") or ""),
            "source": row.get("source") or "",
            "openalgo_status": _openalgo_status_text(row.get("openalgo_status")) or "unverified",
            "note": row.get("notes") or "",
            "verified": bool(row.get("verified")),
            "user": True,
            "tick_size": row.get("tick_size") or "",
            "freeze_qty": row.get("freeze_qty") or "",
            "session_open": row.get("session_open") or "",
            "session_close": row.get("session_close") or "",
            "square_off": row.get("square_off") or "",
            "charge_segment": row.get("charge_segment") or "",
        }
        if row.get("lot_size"):
            lots.append({
                **common,
                "expiry_from": _parse_bound(row.get("expiry_from") or ""),
                "expiry_to": _parse_bound(row.get("expiry_to") or ""),
                "value": int(row["lot_size"]),
            })
        for series, field in (("weekly", "weekly_expiry"), ("monthly", "monthly_expiry")):
            code = row.get(field) or ""
            if not code:
                continue
            expiries.append({
                **common,
                "series": series,
                "value": _WEEKDAYS.get(code),
                "code": code,
            })
        if row.get("strike_step"):
            strikes.append({**common, "value": int(row["strike_step"])})
    return {"lots": tuple(lots), "expiries": tuple(expiries), "strikes": tuple(strikes)}


def _compiled() -> dict:
    global _compiled_key, _compiled_value
    raw = _stored()
    if _compiled_value is not None and raw == _compiled_key:
        return _compiled_value
    data = json.loads(raw)
    compiled = compile_rows(_clean_config(data)["rows"])
    _compiled_key = raw
    _compiled_value = compiled
    return compiled


def _active(kind: str, seed_fn, segment: str | None = None):
    if not has_override():
        return seed_fn()
    try:
        compiled = _compiled()
    except Exception:  # noqa: BLE001
        return seed_fn()
    return tuple(_filter_segment(list(compiled[kind]), segment))


def active_lot_rows(segment: str | None = None):
    from quantdesk.costs.reference import compiled_seed_lots
    return _active("lots", compiled_seed_lots, segment)


def active_expiry_rows(segment: str | None = None):
    from quantdesk.costs.reference import compiled_seed_expiries
    return _active("expiries", compiled_seed_expiries, segment)


def active_strike_rows(segment: str | None = None):
    from quantdesk.costs.reference import compiled_seed_strikes
    return _active("strikes", compiled_seed_strikes, segment)


def match_underlying(key: str) -> str | None:
    """Canonical symbol for a user-added underlying, or None.

    ``key`` is already uppercased. The five seeded names are handled by
    :func:`quantdesk.costs.reference.normalize_symbol` before this is called.
    """
    text = " ".join(str(key or "").strip().upper().split())
    if not has_override():
        return None
    for row in load_instrument_rules()["rows"]:
        if str(row.get("underlying") or "").upper() == text:
            return text
    return None


def listed_underlyings() -> tuple[str, ...]:
    """Seeded names, plus any underlying in a saved table, in first-seen order."""
    from quantdesk.costs.reference import SYMBOLS
    if not has_override():
        return tuple(SYMBOLS)
    names: list[str] = []
    for row in load_instrument_rules()["rows"]:
        name = str(row.get("underlying") or "")
        if name and name not in names:
            names.append(name)
    for name in SYMBOLS:
        if name not in names:
            names.append(name)
    return tuple(names)


def _covers(start: Optional[date], end: Optional[date], day: date) -> bool:
    if start is not None and day < start:
        return False
    if end is not None and day > end:
        return False
    return True


def _on_date(value, fallback: date | None = None) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if value is None:
        return fallback or date.today()
    text = str(value).strip()
    if not text:
        return fallback or date.today()
    return date.fromisoformat(text[:10])


def _scan_rows(symbol: str, on, segment: str | None):
    if not has_override():
        return []
    day = _on_date(on)
    name = str(symbol or "").strip().upper()
    rows = _filter_segment(load_instrument_rules()["rows"], segment)
    return [
        row for row in rows
        if row["underlying"] == name and _covers(
            date.fromisoformat(row["effective_from"]),
            _parse_bound(row.get("effective_to") or ""),
            day,
        )
    ]


def _latest(rows: list[dict]) -> dict | None:
    if not rows:
        return None
    return max(rows, key=lambda row: row.get("effective_from") or "")


def square_off_hhmm(symbol: str | None = None, on=None, segment: str | None = None) -> str:
    """Instrument square-off when the table sets one, otherwise the global rule."""
    if symbol:
        filled = [row for row in _scan_rows(symbol, on, segment) if row.get("square_off")]
        chosen = _latest(filled)
        if chosen:
            return str(chosen["square_off"])
    from quantdesk.costs.trading_rules import clock_hhmm
    return clock_hhmm("square_off", "15:15")


def square_off_minute(symbol: str | None = None, on=None, segment: str | None = None) -> int:
    text = square_off_hhmm(symbol, on, segment)
    hour, minute = text.split(":")
    return int(hour) * 60 + int(minute)


def session_clocks(symbol: str | None = None, on=None, segment: str | None = None) -> tuple[str, str]:
    from quantdesk.costs.trading_rules import session_bounds
    open_hm, close_hm = session_bounds()
    if symbol:
        filled = [
            row for row in _scan_rows(symbol, on, segment)
            if row.get("session_open") or row.get("session_close")
        ]
        chosen = _latest(filled)
        if chosen:
            return chosen.get("session_open") or open_hm, chosen.get("session_close") or close_hm
    return open_hm, close_hm


def _legacy_charge(symbol: str, segment: str, mapped: str) -> str:
    """Keep SENSEX/BANKEX aliases when the saved mapping is still the seed."""
    seed = _SEED_CHARGE.get((symbol, segment))
    legacy = _LEGACY_CHARGE.get((symbol, segment))
    if legacy and mapped in {seed, legacy}:
        return legacy
    if seed and mapped == seed and not legacy:
        return seed
    return mapped


def charge_segment_for(symbol: str, on=None, derivative: str = "options") -> str:
    """Charge-model segment for ``symbol``.

    With no saved table, SENSEX and BANKEX keep the aliases ``compute_trade_charges``
    already accepts. A saved row wins when its ``charge_segment`` is not the seed value.
    """
    from quantdesk.costs.reference import normalize_symbol
    name = normalize_symbol(symbol)
    segment = _canonical_segment(derivative)
    if has_override():
        filled = [row for row in _scan_rows(name, on, segment) if row.get("charge_segment")]
        chosen = _latest(filled)
        if chosen:
            return _legacy_charge(name, segment, str(chosen["charge_segment"]))
    if name in {"SENSEX", "BANKEX"}:
        return name if segment == "Options" else f"{name} Futures"
    return "Options" if segment == "Options" else "Futures"


def tick_size(symbol: str, on=None, segment: str | None = None) -> float | None:
    filled = [row for row in _scan_rows(symbol, on, segment) if row.get("tick_size")]
    chosen = _latest(filled)
    if chosen is None and not has_override():
        return 0.05
    if chosen is None:
        return None
    return float(chosen["tick_size"])


def freeze_qty(symbol: str, on=None, segment: str | None = None) -> int | None:
    filled = [row for row in _scan_rows(symbol, on, segment) if str(row.get("freeze_qty") or "").strip()]
    chosen = _latest(filled)
    if chosen is None:
        return None
    return int(chosen["freeze_qty"])
