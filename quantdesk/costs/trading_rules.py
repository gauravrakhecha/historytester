"""User-tunable trading behaviour, stored like ``india_charges_json``.

An empty settings value means the defaults below. Engines call the readers in
this module instead of module constants. The robustness panel and the paper/live
order path read :func:`robustness_thresholds` and :func:`live_risk_defaults`.

The index backtest's flat commission and slippage fraction stay on the existing
Settings keys ``brokerage_commission`` and ``slippage`` (see
:func:`quantdesk.core.settings_repo.backtest_params`). This document holds the
other knobs.
"""
from __future__ import annotations

import json
import re
from datetime import date
from typing import Optional

SETTINGS_KEY = "trading_rules_json"
_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_STRIKE = re.compile(r"^(ATM|ITM\d+|OTM\d+)$", re.IGNORECASE)

_ROBUSTNESS = {
    "min_oos_retention": "0.5",
    "max_drawdown_pct": "25",
    "min_trades": "30",
    "min_sharpe": "0.5",
    "plateau_score": "0.6",
}

# Inclusive ranges accepted by Settings. The Backtester widgets use the same bounds.
OPTIMIZER_TRIALS_MIN = 1
OPTIMIZER_TRIALS_MAX = 5000
WFO_WINDOWS_MIN = 2
WFO_WINDOWS_MAX = 24
WFO_OOS_MIN = 0.05
WFO_OOS_MAX = 0.9


def _config_defaults() -> dict:
    """Seed from ``quantdesk.config`` so an env override still wins until the user saves."""
    from quantdesk.config import (
        KELLY_MIN_TRADES,
        ML_FDR_ALPHA,
        ML_HOLDOUT_FRAC,
        ML_SAMPLE_FLOOR,
        QUALITY_BLOCK_THRESHOLD,
        QUALITY_WARN_THRESHOLD,
    )
    return {
        "version": 1,
        "session_open": "09:15",
        "session_close": "15:30",
        "square_off": "15:15",
        "daily_bar_close": "15:30",
        "closing_auction_end": "15:40",
        "options_slippage_points": "0",
        "options_min_days": "1",
        "options_max_positions": "1",
        "options_default_strike": "ATM",
        "options_max_strike_steps": "3",
        "options_expiry_series": "weekly",
        "options_time_bars": "15",
        "optimizer_n_trials": "50",
        "wfo_n_trials": "30",
        "wfo_n_windows": "4",
        "wfo_oos_frac": "0.4",
        "kelly_min_trades": str(int(KELLY_MIN_TRADES)),
        "equity_deploy_fraction": "0.99",
        "quality_warn": str(QUALITY_WARN_THRESHOLD),
        "quality_block": str(QUALITY_BLOCK_THRESHOLD),
        "ml_sample_floor": str(int(ML_SAMPLE_FLOOR)),
        "ml_holdout_frac": str(ML_HOLDOUT_FRAC),
        "ml_fdr_alpha": str(ML_FDR_ALPHA),
        "live_daily_loss_limit": "5000",
        "live_max_trades": "10",
        "live_max_positions": "3",
        "live_cooldown_seconds": "60",
        "premium_data_dir": "",
        "extra_holidays": [],
        "robustness": dict(_ROBUSTNESS),
    }


def default_trading_rules() -> dict:
    return _config_defaults()


def _num(value, field: str) -> tuple[float | None, str | None]:
    try:
        num = float(str(value).strip())
    except (TypeError, ValueError):
        return None, f"{field} must be a number."
    if num != num or num in (float("inf"), float("-inf")):
        return None, f"{field} must be finite."
    return num, None


def _hhmm(value, field: str) -> str | None:
    text = str(value or "").strip()
    if not _HHMM.fullmatch(text):
        return f"{field} must be HH:MM (24-hour)."
    return None


def validate_trading_rules(cfg) -> list[str]:
    """Return human-readable errors. An empty list means the config can be saved."""
    if not isinstance(cfg, dict):
        return ["Trading rules must be a JSON object."]
    errors: list[str] = []
    for field in (
        "session_open", "session_close", "square_off", "daily_bar_close", "closing_auction_end",
    ):
        err = _hhmm(cfg.get(field), field)
        if err:
            errors.append(err)
    checks = (
        ("options_slippage_points", 0.0, None),
        ("options_min_days", 0.0, 60.0),
        ("options_max_positions", 1.0, 100.0),
        ("options_max_strike_steps", 0.0, 20.0),
        ("options_time_bars", 0.0, 375.0),
        ("optimizer_n_trials", float(OPTIMIZER_TRIALS_MIN), float(OPTIMIZER_TRIALS_MAX)),
        ("wfo_n_trials", 1.0, 5000.0),
        ("wfo_n_windows", float(WFO_WINDOWS_MIN), float(WFO_WINDOWS_MAX)),
        ("wfo_oos_frac", WFO_OOS_MIN, WFO_OOS_MAX),
        ("kelly_min_trades", 1.0, 10000.0),
        ("equity_deploy_fraction", 0.01, 1.0),
        ("quality_warn", 0.0, 100.0),
        ("quality_block", 0.0, 100.0),
        ("ml_sample_floor", 1.0, 100000.0),
        ("ml_holdout_frac", 0.05, 0.9),
        ("ml_fdr_alpha", 0.001, 0.5),
        ("live_daily_loss_limit", 0.0, None),
        ("live_max_trades", 1.0, 10000.0),
        ("live_max_positions", 1.0, 10000.0),
        ("live_cooldown_seconds", 0.0, 86400.0),
    )
    parsed: dict[str, float] = {}
    for field, lo, hi in checks:
        num, err = _num(cfg.get(field), field)
        if err:
            errors.append(err)
            continue
        assert num is not None
        if lo is not None and num < lo:
            errors.append(f"{field} must be at least {lo}.")
        elif hi is not None and num > hi:
            errors.append(f"{field} must be at most {hi}.")
        else:
            parsed[field] = num
    if "quality_warn" in parsed and "quality_block" in parsed:
        if parsed["quality_block"] > parsed["quality_warn"]:
            errors.append("quality_block cannot be higher than quality_warn.")
    integers = {
        "options_min_days", "options_max_positions", "options_max_strike_steps", "options_time_bars",
        "optimizer_n_trials", "wfo_n_trials", "wfo_n_windows", "kelly_min_trades", "ml_sample_floor",
        "live_max_trades", "live_max_positions", "live_cooldown_seconds",
    }
    for field in integers:
        if field in parsed and parsed[field] != int(parsed[field]):
            errors.append(f"{field} must be a whole number.")
    strike = str(cfg.get("options_default_strike") or "").strip()
    if not _STRIKE.fullmatch(strike):
        errors.append("options_default_strike must look like ATM, ITM2 or OTM3.")
    series = str(cfg.get("options_expiry_series") or "").strip().lower()
    if series not in {"weekly", "monthly"}:
        errors.append('options_expiry_series must be "weekly" or "monthly".')
    premium = cfg.get("premium_data_dir", "")
    if premium is None:
        premium = ""
    if not isinstance(premium, str) or "\x00" in premium or len(premium) > 500:
        errors.append("premium_data_dir must be a short path or blank.")
    holidays = cfg.get("extra_holidays", [])
    if not isinstance(holidays, list):
        errors.append("extra_holidays must be a list of YYYY-MM-DD dates.")
    else:
        for item in holidays:
            text = str(item or "").strip()
            try:
                date.fromisoformat(text[:10])
            except ValueError:
                errors.append(f"extra holiday {item!r} is not YYYY-MM-DD.")
    robust = cfg.get("robustness")
    if not isinstance(robust, dict):
        errors.append("robustness must be an object of thresholds.")
    else:
        bounds = {
            "min_oos_retention": (0.0, 5.0),
            "max_drawdown_pct": (0.0, 100.0),
            "min_trades": (1.0, 100000.0),
            "min_sharpe": (-5.0, 10.0),
            "plateau_score": (0.0, 1.0),
        }
        for field, (lo, hi) in bounds.items():
            num, err = _num(robust.get(field), f"robustness.{field}")
            if err:
                errors.append(err)
            elif num is not None and (num < lo or num > hi):
                errors.append(f"robustness.{field} must be between {lo} and {hi}.")
            elif field == "min_trades" and num is not None and num != int(num):
                errors.append("robustness.min_trades must be a whole number.")
    return errors


def _stored() -> str:
    try:
        from quantdesk.core import settings_repo
        return str(settings_repo.get(SETTINGS_KEY, "") or "")
    except Exception:  # noqa: BLE001
        return ""


def load_trading_rules() -> dict:
    """Active rules. Empty or invalid stored JSON falls back to the defaults."""
    raw = _stored().strip()
    if not raw:
        return default_trading_rules()
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return default_trading_rules()
    if validate_trading_rules(data):
        return default_trading_rules()
    return data


def save_trading_rules(cfg: dict) -> list[str]:
    errors = validate_trading_rules(cfg)
    if errors:
        return errors
    from quantdesk.core import settings_repo
    settings_repo.save({SETTINGS_KEY: json.dumps(cfg, separators=(",", ":"))})
    return []


def reset_trading_rules() -> dict:
    from quantdesk.core import settings_repo
    settings_repo.save({SETTINGS_KEY: ""})
    return default_trading_rules()


def export_trading_rules_json(cfg: dict | None = None) -> str:
    return json.dumps(cfg if cfg is not None else load_trading_rules(), indent=2)


def import_trading_rules_json(text: str) -> tuple[dict | None, list[str]]:
    try:
        data = json.loads(text)
    except (TypeError, ValueError) as exc:
        return None, [f"JSON could not be parsed: {exc}"]
    errors = validate_trading_rules(data)
    if errors:
        return None, errors
    save_errors = save_trading_rules(data)
    if save_errors:
        return None, save_errors
    return data, []


def _rules() -> dict:
    return load_trading_rules()


def clock_hhmm(field: str, fallback: str = "15:15") -> str:
    rules = _rules()
    text = str(rules.get(field) or fallback).strip()
    return text if _HHMM.fullmatch(text) else fallback


def clock_minutes(field: str, fallback: str = "15:15") -> int:
    """Minutes from midnight for a clock field such as ``square_off``."""
    text = clock_hhmm(field, fallback)
    hour, minute = text.split(":")
    return int(hour) * 60 + int(minute)


def clock_hour_minute(field: str, fallback: str = "15:30") -> tuple[int, int]:
    text = clock_hhmm(field, fallback)
    hour, minute = text.split(":")
    return int(hour), int(minute)


def flat_minute() -> int:
    """Global square-off clock. An instrument row can override this per underlying."""
    return clock_minutes("square_off", "15:15")


def session_bounds() -> tuple[str, str]:
    return clock_hhmm("session_open", "09:15"), clock_hhmm("session_close", "15:30")


def closing_auction_end() -> str:
    return clock_hhmm("closing_auction_end", "15:40")


def _int_field(name: str, fallback: int) -> int:
    try:
        return int(float(_rules()[name]))
    except (KeyError, TypeError, ValueError):
        return fallback


def _float_field(name: str, fallback: float) -> float:
    try:
        return float(_rules()[name])
    except (KeyError, TypeError, ValueError):
        return fallback


def option_defaults() -> dict:
    """Defaults the options-premium form and runner use when a caller omits them."""
    rules = _rules()
    return {
        "min_days": _int_field("options_min_days", 1),
        "strike": str(rules.get("options_default_strike") or "ATM"),
        "slippage": _float_field("options_slippage_points", 0.0),
        "max_positions": _int_field("options_max_positions", 1),
        "time_bars": _int_field("options_time_bars", 15),
        "expiry_series": str(rules.get("options_expiry_series") or "weekly"),
        "max_strike_steps": _int_field("options_max_strike_steps", 3),
        "premium_data_dir": str(rules.get("premium_data_dir") or ""),
    }


def clip_int(value, lo: int, hi: int) -> int:
    """Return ``value`` inside ``[lo, hi]``. A saved Settings number in range is unchanged."""
    number = int(value)
    return min(hi, max(lo, number))


def clip_float(value, lo: float, hi: float) -> float:
    """Return ``value`` inside ``[lo, hi]``. A saved Settings number in range is unchanged."""
    number = float(value)
    return min(hi, max(lo, number))


def optimizer_trials() -> int:
    return _int_field("optimizer_n_trials", 50)


def wfo_trials() -> int:
    return _int_field("wfo_n_trials", 30)


def wfo_windows() -> int:
    return _int_field("wfo_n_windows", 4)


def wfo_oos_fraction() -> float:
    return _float_field("wfo_oos_frac", 0.4)


def kelly_min_trades() -> int:
    return _int_field("kelly_min_trades", 20)


def equity_deploy_fraction() -> float:
    return _float_field("equity_deploy_fraction", 0.99)


def quality_warn_threshold() -> float:
    return _float_field("quality_warn", 80.0)


def quality_block_threshold() -> float:
    return _float_field("quality_block", 40.0)


def ml_defaults() -> dict:
    return {
        "sample_floor": _int_field("ml_sample_floor", 30),
        "holdout_frac": _float_field("ml_holdout_frac", 0.3),
        "fdr_alpha": _float_field("ml_fdr_alpha", 0.10),
    }


def extra_holiday_dates() -> set[date]:
    """Dates the user added. The published NSE calendar is not edited here."""
    found: set[date] = set()
    for item in _rules().get("extra_holidays") or []:
        try:
            found.add(date.fromisoformat(str(item).strip()[:10]))
        except ValueError:
            continue
    return found


def robustness_thresholds() -> dict:
    """Thresholds the robustness panel uses to pass or fail a run.

    Keys: ``min_oos_retention``, ``max_drawdown_pct``, ``min_trades``,
    ``min_sharpe``, ``plateau_score``.
    """
    raw = _rules().get("robustness") or {}
    out = {}
    for key, fallback in _ROBUSTNESS.items():
        try:
            value = float(raw.get(key, fallback))
        except (TypeError, ValueError):
            value = float(fallback)
        out[key] = int(value) if key == "min_trades" else value
    return out


def live_risk_defaults() -> dict:
    """Paper and live runner limits.

    ``LiveRiskConfig`` and ``signal_runner`` read these when a flag is omitted.
    Orders still go through the existing OpenAlgo adapter.
    """
    return {
        "daily_loss_limit": _float_field("live_daily_loss_limit", 5000.0),
        "max_trades_per_day": _int_field("live_max_trades", 10),
        "max_open_positions": _int_field("live_max_positions", 3),
        "cooldown_seconds": _int_field("live_cooldown_seconds", 60),
    }


def strike_choices(max_steps: Optional[int] = None) -> list[str]:
    """ATM plus ITM/OTM steps the options form should list."""
    steps = option_defaults()["max_strike_steps"] if max_steps is None else int(max_steps)
    steps = max(0, min(20, steps))
    choices = ["ATM"]
    for n in range(1, steps + 1):
        choices.append(f"ITM{n}")
        choices.append(f"OTM{n}")
    return choices
