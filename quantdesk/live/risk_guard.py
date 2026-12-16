"""
quantdesk.live.risk_guard — Pre-trade risk limits and live execution safety gates.

All order-emitting actions (including ``alert_only`` notifications, ``sandbox`` analyzer
runs, and ``live`` broker routing) pass through :func:`evaluate_pretrade_risk`.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo

_IST = ZoneInfo("Asia/Kolkata")
VALID_EXECUTION_MODES = frozenset({"alert_only", "sandbox", "live"})


def _today_ist_str(now: datetime | None = None) -> str:
    moment = now.astimezone(_IST) if now is not None else datetime.now(_IST)
    return moment.strftime("%Y-%m-%d")


def roll_trading_day(state: LiveRiskState, now: datetime | None = None) -> bool:
    """Reset per-day counters when the IST trading date changes.

    ``trades_today`` and ``daily_pnl`` are session counters. Without this roll they
    keep yesterday's loss and fill count and the circuit breaker never re-opens.
    Returns True when a new day was started.
    """
    today = _today_ist_str(now)
    if str(state.date_str or "") == today:
        return False
    state.date_str = today
    state.trades_today = 0
    state.daily_pnl = 0.0
    state.last_signal_bar_ts = ""
    state.last_order_monotonic = 0.0
    return True


def _risk_default(key: str, fallback):
    try:
        from quantdesk.costs.trading_rules import live_risk_defaults
        return live_risk_defaults()[key]
    except Exception:  # noqa: BLE001
        return fallback


def _default_daily_loss() -> float:
    return float(_risk_default("daily_loss_limit", 5000.0))


def _default_max_trades() -> int:
    return int(_risk_default("max_trades_per_day", 10))


def _default_max_positions() -> int:
    return int(_risk_default("max_open_positions", 3))


def _default_cooldown() -> int:
    return int(_risk_default("cooldown_seconds", 60))


@dataclass
class LiveRiskConfig:
    """Static pre-trade risk limits for a live deployment.

    Numeric defaults come from Settings (trading rules). Pass a value to override.
    """

    execution_mode: str = "alert_only"
    daily_loss_limit: float = field(default_factory=_default_daily_loss)
    max_trades_per_day: int = field(default_factory=_default_max_trades)
    max_open_positions: int = field(default_factory=_default_max_positions)
    cooldown_seconds: int = field(default_factory=_default_cooldown)
    live_confirmed: bool = False


@dataclass
class LiveRiskState:
    """Mutable session risk counters tracked across evaluation cycles."""

    date_str: str = field(default_factory=_today_ist_str)
    daily_pnl: float = 0.0
    trades_today: int = 0
    open_positions: int = 0
    last_signal_bar_ts: str = ""
    last_order_monotonic: float = 0.0


@dataclass(frozen=True)
class RiskDecision:
    """Result of evaluating pre-trade risk controls."""

    allowed: bool
    reason: str


def evaluate_pretrade_risk(
    action: str,
    bar_ts: str,
    cfg: LiveRiskConfig,
    state: LiveRiskState,
    now_mono: float | None = None,
    is_exit: bool = False,
    now: datetime | None = None,
) -> RiskDecision:
    """Evaluate whether a strategy signal may proceed to alerting/order placement.

    Enforces:
    1. Action validity (``HOLD`` is never emitted).
    2. Valid ``execution_mode`` and explicit ``live_confirmed=True`` gate for ``live``.
    3. Duplicate-bar replay guard (``bar_ts == state.last_signal_bar_ts``).
    4. Daily loss circuit-breaker (``daily_pnl <= -abs(daily_loss_limit)``).
    5. ``max_trades_per_day`` and ``max_open_positions`` for opening actions
       (bypassed when ``is_exit=True`` so open positions can still close).
    6. Inter-order ``cooldown_seconds``.
    """
    roll_trading_day(state, now)

    act = str(action or "HOLD").strip().upper()
    if act == "HOLD":
        return RiskDecision(False, "No signal (HOLD)")
    if act not in ("BUY", "SELL"):
        return RiskDecision(False, f"Unsupported action: {act}")

    mode = str(cfg.execution_mode or "").strip()
    if mode not in VALID_EXECUTION_MODES:
        return RiskDecision(False, f"Invalid execution_mode: {mode!r}")

    if mode == "live" and not cfg.live_confirmed:
        return RiskDecision(False, "Live execution blocked: live_confirmed must be True")

    bar_key = str(bar_ts or "").strip()
    if bar_key and state.last_signal_bar_ts and bar_key == str(state.last_signal_bar_ts).strip():
        return RiskDecision(False, "Duplicate signal for same bar")

    if cfg.daily_loss_limit > 0 and state.daily_pnl <= -abs(float(cfg.daily_loss_limit)):
        return RiskDecision(
            False,
            f"Daily loss limit breached (daily_pnl={state.daily_pnl:.2f} <= -{abs(cfg.daily_loss_limit):.2f})",
        )

    if not is_exit:
        if cfg.max_trades_per_day > 0 and state.trades_today >= int(cfg.max_trades_per_day):
            return RiskDecision(
                False,
                f"Max trades per day reached ({state.trades_today}/{cfg.max_trades_per_day})",
            )
        if cfg.max_open_positions > 0 and state.open_positions >= int(cfg.max_open_positions):
            return RiskDecision(
                False,
                f"Max open positions reached ({state.open_positions}/{cfg.max_open_positions})",
            )

    if cfg.cooldown_seconds > 0 and state.last_order_monotonic > 0:
        now = time.monotonic() if now_mono is None else float(now_mono)
        elapsed = now - float(state.last_order_monotonic)
        if elapsed < float(cfg.cooldown_seconds):
            return RiskDecision(
                False,
                f"Order cooldown active ({elapsed:.1f}s < {cfg.cooldown_seconds}s)",
            )

    return RiskDecision(True, f"Risk checks passed ({mode})")
