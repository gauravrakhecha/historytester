"""Analyzer paper runs and the paper-vs-backtest fill report.

The paper cycle evaluates the shared strategy (the same ``build_strategy_code``
path research and the live runner use) and routes orders only through
:class:`quantdesk.execution.openalgo_adapter.OpenAlgoAdapter`. It reads analyzer
mode and refuses to trade when the account is not already in analyzer mode. It
never toggles the account into live and never calls account-wide closeposition.

The report compares two in-memory fill lists. It does not place orders and does
not talk to the network.
"""
from __future__ import annotations

import math
from dataclasses import replace
from datetime import datetime
from typing import Any

import pandas as pd

from quantdesk.execution.openalgo_adapter import OpenAlgoAdapter
from quantdesk.live.risk_guard import LiveRiskState
from quantdesk.live.signal_runner import (
    LiveDeploymentSpec,
    closed_bars,
    step_once,
)
from quantdesk.strategy.compiler import compile_strategy
from quantdesk.strategy.shared import load_shared_strategy, shared_strategy_code

PAPER_MODE = "sandbox"

_PRICE_KEYS = (
    "price",
    "average_price",
    "avg_price",
    "averageprice",
    "fillprice",
    "fill_price",
    "trade_price",
    "traded_price",
)
_SIDE_KEYS = ("action", "side", "transaction_type", "order_action")
_QTY_KEYS = ("quantity", "qty", "filledqty", "filled_quantity", "filled_qty")
_TIME_KEYS = (
    "fill_time",
    "timestamp",
    "datetime",
    "order_timestamp",
    "tradetime",
    "time",
    "date",
)
_BOOK_KEYS = ("trades", "tradebook", "data", "fills")


def as_paper_spec(spec: LiveDeploymentSpec) -> LiveDeploymentSpec:
    """Copy ``spec`` into analyzer paper mode.

    ``live_confirmed`` is cleared so a live deployment cannot be reused as a
    paper run without an explicit new confirmation later.
    """
    risk = replace(spec.risk_config, execution_mode=PAPER_MODE, live_confirmed=False)
    return replace(spec, risk_config=risk)


def _book_rows(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    if not isinstance(payload, dict) or payload.get("status") == "error":
        return []
    data = payload.get("data")
    if isinstance(data, list):
        return [row for row in data if isinstance(row, dict)]
    if isinstance(data, dict):
        for key in _BOOK_KEYS:
            val = data.get(key)
            if isinstance(val, list):
                return [row for row in val if isinstance(row, dict)]
        return [data] if data else []
    for key in _BOOK_KEYS:
        val = payload.get(key)
        if isinstance(val, list):
            return [row for row in val if isinstance(row, dict)]
    return []


def _first(row: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        if key in row and row[key] not in (None, ""):
            return row[key]
    return None


def _time_text(val: Any) -> str:
    if val is None or val == "":
        return ""
    try:
        ts = pd.Timestamp(val)
    except Exception:  # noqa: BLE001
        return str(val).strip()
    if pd.isna(ts):
        return ""
    if ts.tzinfo is not None:
        ts = ts.tz_convert("Asia/Kolkata").tz_localize(None)
    return ts.isoformat()


def _finite(val: Any) -> float | None:
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num):
        return None
    return num


def normalize_fill(raw: dict[str, Any], *, strict: bool = True) -> dict[str, Any] | None:
    """Normalize one fill dict. Strict mode raises; tradebook parsing skips bad rows."""
    if not isinstance(raw, dict):
        if strict:
            raise ValueError("fill must be a dict")
        return None
    side_raw = _first(raw, _SIDE_KEYS)
    side = str(side_raw or "").strip().upper()
    if side not in ("BUY", "SELL"):
        if strict:
            raise ValueError(f"fill side must be BUY or SELL, got {side_raw!r}")
        return None
    price = _finite(raw.get("price"))
    if price is None:
        price = _finite(_first(raw, _PRICE_KEYS))
    if price is None:
        if strict:
            raise ValueError("fill price must be a finite number")
        return None
    qty = _finite(_first(raw, _QTY_KEYS))
    if qty is None:
        qty = 1.0
    leg = str(raw.get("leg") or "").strip().lower()
    if leg not in ("", "entry", "exit"):
        if strict:
            raise ValueError(f"fill leg must be entry or exit, got {leg!r}")
        return None
    symbol = str(raw.get("symbol") or raw.get("tradingsymbol") or "").strip().upper()
    bar_time = _time_text(raw.get("bar_time") or raw.get("signal_time"))
    fill_time = _time_text(_first(raw, _TIME_KEYS) if raw.get("fill_time") in (None, "") else raw.get("fill_time"))
    if not fill_time:
        fill_time = _time_text(_first(raw, _TIME_KEYS))
    trade_key = str(raw.get("trade_key") or raw.get("orderid") or raw.get("order_id") or "").strip()
    return {
        "trade_key": trade_key,
        "symbol": symbol,
        "side": side,
        "leg": leg,
        "price": price,
        "quantity": qty,
        "bar_time": bar_time,
        "fill_time": fill_time or bar_time,
    }


def _order_ids(order_result: dict[str, Any] | None) -> set[str]:
    found: set[str] = set()
    if not isinstance(order_result, dict):
        return found

    def _take(body: Any) -> None:
        if not isinstance(body, dict):
            return
        for key in ("orderid", "order_id"):
            if body.get(key) not in (None, ""):
                found.add(str(body[key]))
        data = body.get("data")
        if isinstance(data, dict):
            _take(data)
        for order in body.get("orders") or []:
            _take(order)

    _take(order_result)
    return found


def fills_from_tradebook(
    payload: Any,
    *,
    symbol: str,
    bar_time: str = "",
    order_ids: set[str] | None = None,
    leg: str = "entry",
) -> list[dict[str, Any]]:
    """Turn an OpenAlgo tradebook payload into fills for one symbol.

    When ``order_ids`` is provided, rows for other orders are dropped. Rows
    that omit an order id are kept only if nothing matched an id, so a book
    that does not echo ids still yields the symbol's fills.
    """
    want = str(symbol or "").strip().upper()
    ids = {str(item) for item in (order_ids or set()) if str(item).strip()}
    tagged: list[dict[str, Any]] = []
    untagged: list[dict[str, Any]] = []
    signal_time = _time_text(bar_time)
    for row in _book_rows(payload):
        row_symbol = str(row.get("symbol") or row.get("tradingsymbol") or "").strip().upper()
        if want and row_symbol and row_symbol != want:
            continue
        prepared = dict(row)
        prepared.setdefault("symbol", want or row_symbol)
        prepared.setdefault("leg", leg)
        if signal_time and not prepared.get("bar_time"):
            prepared["bar_time"] = signal_time
        fill = normalize_fill(prepared, strict=False)
        if fill is None:
            continue
        if ids and fill["trade_key"] in ids:
            tagged.append(fill)
        elif not fill["trade_key"]:
            untagged.append(fill)
        elif not ids:
            tagged.append(fill)
    if ids and tagged:
        return tagged
    if ids and untagged:
        return untagged
    return tagged or untagged


def run_analyzer_paper(
    spec: LiveDeploymentSpec,
    adapter: OpenAlgoAdapter,
    bars_df: pd.DataFrame | None = None,
    risk_state: LiveRiskState | None = None,
    webhook_url: str = "",
    event_log_path: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Run one shared-strategy cycle in OpenAlgo analyzer (paper) mode.

    Confirms analyzer mode through the adapter and does not toggle it. When the
    account is not already in analyzer mode, no order is sent. Exits stay on
    the adapter's symbol-scoped path.
    """
    paper = as_paper_spec(spec)
    state = risk_state if risk_state is not None else LiveRiskState()
    confirmation = adapter.confirm_analyzer_mode()
    confirmed = bool(confirmation.get("confirmed"))
    event = step_once(
        paper,
        adapter,
        state,
        bars_df=bars_df,
        webhook_url=webhook_url,
        event_log_path=event_log_path,
        now=now,
    )
    order_result = event.get("order_result") if isinstance(event.get("order_result"), dict) else None
    placed = bool(event.get("order_placed"))
    fills: list[dict[str, Any]] = []
    if confirmed and placed:
        leg = "exit" if event.get("is_exit") else "entry"
        fills = fills_from_tradebook(
            adapter.tradebook(),
            symbol=paper.symbol,
            bar_time=str(event.get("bar_time") or ""),
            order_ids=_order_ids(order_result),
            leg=leg,
        )
    if not confirmed:
        status = "blocked"
        reason = (
            "Analyzer mode is not active. QuantDesk will not toggle the account into live."
        )
    elif isinstance(order_result, dict) and order_result.get("status") == "error":
        status = "error"
        reason = str(order_result.get("error") or "Paper order was rejected.")
    else:
        status = "ok"
        reason = "Paper cycle used the shared strategy in analyzer mode."
    return {
        "status": status,
        "reason": reason,
        "mode": "paper",
        "analyzer": confirmation,
        "event": event,
        "fills": fills,
        "order_placed": placed and confirmed,
    }


def _collapse(fills: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not fills:
        return None
    weight = sum((fill["quantity"] or 1.0) for fill in fills)
    price = sum(fill["price"] * (fill["quantity"] or 1.0) for fill in fills) / weight
    bar_times = [fill["bar_time"] for fill in fills if fill["bar_time"]]
    fill_times = [fill["fill_time"] for fill in fills if fill["fill_time"]]
    qty = sum(fill["quantity"] for fill in fills)
    return {
        "trade_key": fills[0]["trade_key"],
        "symbol": fills[0]["symbol"],
        "side": fills[0]["side"],
        "leg": fills[0]["leg"],
        "price": price,
        "quantity": qty or weight,
        "bar_time": min(bar_times) if bar_times else "",
        "fill_time": max(fill_times) if fill_times else (min(bar_times) if bar_times else ""),
    }


def _trade_from_parts(
    trade_key: str,
    entry: dict[str, Any] | None,
    exit_fill: dict[str, Any] | None,
) -> dict[str, Any]:
    anchor = entry or exit_fill or {}
    if entry is not None:
        side = "LONG" if entry["side"] == "BUY" else "SHORT"
    elif exit_fill is not None:
        side = "LONG" if exit_fill["side"] == "SELL" else "SHORT"
    else:
        side = "LONG"
    return {
        "trade_key": trade_key,
        "symbol": str(anchor.get("symbol") or ""),
        "side": side,
        "entry": entry,
        "exit": exit_fill,
    }


def _trade_from_group(trade_key: str, fills: list[dict[str, Any]]) -> dict[str, Any]:
    entries = [fill for fill in fills if fill["leg"] == "entry"]
    exits = [fill for fill in fills if fill["leg"] == "exit"]
    unlabeled = [fill for fill in fills if fill["leg"] not in ("entry", "exit")]
    if not entries and not exits:
        ordered = sorted(fills, key=lambda fill: (fill["bar_time"], fill["fill_time"]))
        entry = _collapse(ordered[:1])
        exit_fill = _collapse(ordered[1:]) if len(ordered) > 1 else None
        return _trade_from_parts(trade_key, entry, exit_fill)
    if unlabeled and not entries:
        entries = unlabeled
    elif unlabeled and not exits:
        exits = unlabeled
    return _trade_from_parts(trade_key, _collapse(entries), _collapse(exits))


def _fifo_trades(fills: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_symbol: dict[str, list[dict[str, Any]]] = {}
    for fill in fills:
        by_symbol.setdefault(fill["symbol"], []).append(fill)
    trades: list[dict[str, Any]] = []
    for symbol, group in by_symbol.items():
        ordered = sorted(group, key=lambda fill: (fill["bar_time"], fill["fill_time"]))
        open_entry: dict[str, Any] | None = None
        seq = 0
        for fill in ordered:
            if open_entry is None:
                open_entry = fill
                continue
            if fill["side"] != open_entry["side"]:
                trades.append(_trade_from_parts(f"{symbol}:{seq}", open_entry, fill))
                seq += 1
                open_entry = None
            else:
                trades.append(_trade_from_parts(f"{symbol}:{seq}", open_entry, None))
                seq += 1
                open_entry = fill
        if open_entry is not None:
            trades.append(_trade_from_parts(f"{symbol}:{seq}", open_entry, None))
    return trades


def pair_fills(fills: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group fills into round-trip trades.

    Fills that share a ``trade_key`` are one trade. Other fills are paired
    first-in-first-out per symbol: an opposite side closes the open trade.
    """
    normalized: list[dict[str, Any]] = []
    for raw in fills:
        fill = raw if _is_normalized(raw) else normalize_fill(raw, strict=True)
        if fill is not None:
            normalized.append(fill)
    grouped: dict[str, list[dict[str, Any]]] = {}
    loose: list[dict[str, Any]] = []
    for fill in normalized:
        if fill["trade_key"]:
            grouped.setdefault(fill["trade_key"], []).append(fill)
        else:
            loose.append(fill)
    trades = [_trade_from_group(key, group) for key, group in grouped.items()]
    trades.extend(_fifo_trades(loose))
    return trades


def _is_normalized(raw: Any) -> bool:
    return isinstance(raw, dict) and raw.get("side") in ("BUY", "SELL") and "price" in raw and "leg" in raw


def _adverse(trade_side: str, leg: str, backtest_price: float, paper_price: float) -> float:
    paying = (trade_side == "LONG" and leg == "entry") or (trade_side == "SHORT" and leg == "exit")
    if paying:
        return paper_price - backtest_price
    return backtest_price - paper_price


def _bps(slippage: float | None, reference: float | None) -> float | None:
    if slippage is None or reference is None or reference == 0 or not math.isfinite(reference):
        return None
    if not math.isfinite(slippage):
        return None
    return slippage / reference * 10000.0


def _latency_seconds(signal_time: str, fill_time: str) -> float | None:
    if not signal_time or not fill_time:
        return None
    try:
        start = pd.Timestamp(signal_time)
        end = pd.Timestamp(fill_time)
    except Exception:  # noqa: BLE001
        return None
    if pd.isna(start) or pd.isna(end):
        return None
    return float((end - start) / pd.Timedelta(seconds=1))


def _leg_prices(
    trade_side: str,
    leg: str,
    backtest_leg: dict[str, Any] | None,
    paper_leg: dict[str, Any] | None,
) -> dict[str, Any]:
    bt_price = None if backtest_leg is None else backtest_leg["price"]
    paper_price = None if paper_leg is None else paper_leg["price"]
    slippage = None
    if bt_price is not None and paper_price is not None:
        slippage = _adverse(trade_side, leg, bt_price, paper_price)
    prefix = "entry" if leg == "entry" else "exit"
    return {
        f"backtest_{prefix}_price": bt_price,
        f"paper_{prefix}_price": paper_price,
        f"{prefix}_slippage": slippage,
        f"{prefix}_slippage_bps": _bps(slippage, bt_price),
    }


def _comparison_row(
    backtest_trade: dict[str, Any] | None,
    paper_trade: dict[str, Any] | None,
    *,
    status: str,
) -> dict[str, Any]:
    anchor = backtest_trade or paper_trade or {}
    side = str(anchor.get("side") or "LONG")
    row: dict[str, Any] = {
        "trade_key": str(anchor.get("trade_key") or ""),
        "symbol": str(anchor.get("symbol") or ""),
        "side": side,
        "status": status,
        "missed": status == "missed",
    }
    bt_entry = None if backtest_trade is None else backtest_trade.get("entry")
    bt_exit = None if backtest_trade is None else backtest_trade.get("exit")
    paper_entry = None if paper_trade is None else paper_trade.get("entry")
    paper_exit = None if paper_trade is None else paper_trade.get("exit")
    row.update(_leg_prices(side, "entry", bt_entry, paper_entry))
    row.update(_leg_prices(side, "exit", bt_exit, paper_exit))
    parts = [row["entry_slippage"], row["exit_slippage"]]
    present = [part for part in parts if part is not None]
    row["slippage"] = float(sum(present)) if present else None
    signal_time = "" if bt_entry is None else (bt_entry.get("bar_time") or bt_entry.get("fill_time") or "")
    paper_time = ""
    if paper_entry is not None:
        paper_time = paper_entry.get("fill_time") or paper_entry.get("bar_time") or ""
    row["latency_seconds"] = _latency_seconds(signal_time, paper_time) if status == "matched" else None
    return row


def _entry_time(trade: dict[str, Any]) -> str:
    entry = trade.get("entry")
    if not isinstance(entry, dict):
        return ""
    return str(entry.get("bar_time") or entry.get("fill_time") or "")


def _same_instrument(left: dict[str, Any], right: dict[str, Any]) -> bool:
    if left["symbol"] != right["symbol"] or left["side"] != right["side"]:
        return False
    return True


def _closest_paper_index(
    trade: dict[str, Any],
    paper_trades: list[dict[str, Any]],
    used: set[int],
) -> int | None:
    """Pick an unused paper trade with the same symbol and side.

    When both sides have an entry time, the closest one wins. Otherwise the
    earliest unused trade wins. Explicit trade keys are matched earlier, so
    this pass joins a backtest index with an OpenAlgo order id.
    """
    ranked: list[tuple[bool, float, int]] = []
    signal = _entry_time(trade)
    for index, paper_trade in enumerate(paper_trades):
        if index in used or not _same_instrument(trade, paper_trade):
            continue
        paper_time = _entry_time(paper_trade)
        delta = _latency_seconds(signal, paper_time) if signal and paper_time else None
        if delta is None:
            ranked.append((True, 0.0, index))
        else:
            ranked.append((False, abs(delta), index))
    if not ranked:
        return None
    ranked.sort()
    return ranked[0][2]


def _keys_match(left: dict[str, Any], right: dict[str, Any]) -> bool:
    if not left["trade_key"] or left["trade_key"] != right["trade_key"]:
        return False
    if left["symbol"] and right["symbol"] and left["symbol"] != right["symbol"]:
        return False
    return True


def compare_paper_and_backtest(
    backtest_fills: list[dict[str, Any]],
    paper_fills: list[dict[str, Any]],
) -> dict[str, Any]:
    """Compare paper fills with backtest fills, per trade.

    Slippage is adverse to the trader: positive means the paper fill was worse
    than the backtest fill (bought higher or sold lower). Latency is the paper
    entry fill time minus the backtest signal bar, in seconds. A missed signal
    is a backtest trade with no paper fill.

    Both lists are in memory. This function does not place orders.
    """
    backtest_trades = pair_fills(backtest_fills)
    paper_trades = pair_fills(paper_fills)
    used: set[int] = set()
    matched_pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
    unmatched_backtest: list[dict[str, Any]] = []

    def _take(predicate) -> None:
        nonlocal unmatched_backtest
        still: list[dict[str, Any]] = []
        for trade in unmatched_backtest:
            choice = None
            for index, paper_trade in enumerate(paper_trades):
                if index in used:
                    continue
                if predicate(trade, paper_trade):
                    choice = index
                    break
            if choice is None:
                still.append(trade)
            else:
                used.add(choice)
                matched_pairs.append((trade, paper_trades[choice]))
        unmatched_backtest = still

    unmatched_backtest = list(backtest_trades)
    _take(_keys_match)

    still_open: list[dict[str, Any]] = []
    for trade in unmatched_backtest:
        choice = _closest_paper_index(trade, paper_trades, used)
        if choice is None:
            still_open.append(trade)
        else:
            used.add(choice)
            matched_pairs.append((trade, paper_trades[choice]))
    unmatched_backtest = still_open

    rows = [_comparison_row(bt, paper, status="matched") for bt, paper in matched_pairs]
    rows.extend(_comparison_row(trade, None, status="missed") for trade in unmatched_backtest)
    rows.extend(
        _comparison_row(None, paper_trades[index], status="extra")
        for index in range(len(paper_trades))
        if index not in used
    )

    def _mean(values: list[float]) -> float | None:
        if not values:
            return None
        return float(sum(values) / len(values))

    entry_slips = [row["entry_slippage"] for row in rows if row["entry_slippage"] is not None]
    exit_slips = [row["exit_slippage"] for row in rows if row["exit_slippage"] is not None]
    trade_slips = [row["slippage"] for row in rows if row["status"] == "matched" and row["slippage"] is not None]
    bps_values = [
        value
        for row in rows
        if row["status"] == "matched"
        for value in (row["entry_slippage_bps"], row["exit_slippage_bps"])
        if value is not None
    ]
    latencies = [row["latency_seconds"] for row in rows if row["latency_seconds"] is not None]
    return {
        "trades": rows,
        "backtest_trades": len(backtest_trades),
        "paper_trades": len(paper_trades),
        "matched": sum(1 for row in rows if row["status"] == "matched"),
        "missed_signals": sum(1 for row in rows if row["missed"]),
        "extra_paper_trades": sum(1 for row in rows if row["status"] == "extra"),
        "mean_slippage": _mean(trade_slips),
        "mean_entry_slippage": _mean(entry_slips),
        "mean_exit_slippage": _mean(exit_slips),
        "mean_slippage_bps": _mean(bps_values),
        "mean_latency_seconds": _mean(latencies),
    }


def fills_from_backtest_trades(trades: pd.DataFrame, symbol: str) -> list[dict[str, Any]]:
    """Turn a backtesting.py ``_trades`` frame into comparable fills."""
    if trades is None or not isinstance(trades, pd.DataFrame) or trades.empty:
        return []
    symbol_text = str(symbol or "").strip().upper()
    fills: list[dict[str, Any]] = []
    for index, trade in trades.iterrows():
        size = float(trade.get("Size", 0) or 0)
        entry_side = "BUY" if size >= 0 else "SELL"
        exit_side = "SELL" if size >= 0 else "BUY"
        key = str(index)
        qty = abs(size) or 1.0
        entry_time = _time_text(trade.get("EntryTime"))
        exit_time = _time_text(trade.get("ExitTime"))
        fills.append(
            {
                "trade_key": key,
                "symbol": symbol_text,
                "side": entry_side,
                "leg": "entry",
                "price": float(trade.get("EntryPrice", 0) or 0),
                "quantity": qty,
                "bar_time": entry_time,
                "fill_time": entry_time,
            }
        )
        fills.append(
            {
                "trade_key": key,
                "symbol": symbol_text,
                "side": exit_side,
                "leg": "exit",
                "price": float(trade.get("ExitPrice", 0) or 0),
                "quantity": qty,
                "bar_time": exit_time,
                "fill_time": exit_time,
            }
        )
    return fills


def backtest_fills(
    cfg: Any,
    bars: pd.DataFrame,
    *,
    symbol: str,
    initial_capital: float = 100000.0,
) -> list[dict[str, Any]]:
    """Run the shared strategy on ``bars`` and return its fills. Local only."""
    if bars is None or not isinstance(bars, pd.DataFrame) or bars.empty:
        return []
    from backtesting import Backtest

    strategy = load_shared_strategy(cfg)
    code = shared_strategy_code(strategy)
    strat_cls = compile_strategy(code)
    engine = Backtest(
        bars,
        strat_cls,
        cash=float(initial_capital),
        commission=0.0,
        finalize_trades=True,
    )
    stats = engine.run()
    trades = stats.get("_trades")
    if not isinstance(trades, pd.DataFrame):
        return []
    return fills_from_backtest_trades(trades, symbol)


def paper_backtest_report(
    cfg: Any,
    bars: pd.DataFrame,
    paper_fills: list[dict[str, Any]],
    *,
    symbol: str,
    interval: str | None = None,
    initial_capital: float = 100000.0,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Backtest ``cfg`` on the same closed bars and compare with paper fills."""
    frame = bars
    if isinstance(bars, pd.DataFrame) and not bars.empty:
        closed = closed_bars(bars, interval, now=now)
        if isinstance(closed, pd.DataFrame) and not closed.empty:
            frame = closed
    simulated = backtest_fills(
        cfg,
        frame,
        symbol=symbol,
        initial_capital=initial_capital,
    )
    report = compare_paper_and_backtest(simulated, paper_fills)
    report["symbol"] = str(symbol or "").strip().upper()
    report["interval"] = interval or ""
    return report
