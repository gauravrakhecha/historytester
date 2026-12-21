"""Public API for parsing, inspecting, and evaluating Pine-style indicator scripts."""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from quantdesk.strategy.models import safe_name
from quantdesk.strategy.pine.errors import PineError, PineRuntimeError, PineSyntaxError
from quantdesk.strategy.pine.evaluator import EvalResult, InspectResult, evaluate_parsed, inspect_tree
from quantdesk.strategy.pine.parser import parse_script

__all__ = [
    "PineError",
    "PineInspectResult",
    "PineRuntimeError",
    "PineSyntaxError",
    "compute_pine_indicator",
    "evaluate_script",
    "inspect_script",
    "pine_indicator_dict",
    "pine_output_columns",
]


class PineInspectResult:
    """UI-friendly inspection payload with line-numbered errors."""

    def __init__(
        self,
        ok: bool,
        title: str = "",
        shorttitle: str = "",
        overlay: bool = False,
        version: Optional[int] = None,
        inputs: Optional[List[dict]] = None,
        outputs: Optional[List[dict]] = None,
        uses_state: bool = False,
        errors: Optional[List[str]] = None,
    ):
        self.ok = ok
        self.title = title
        self.shorttitle = shorttitle
        self.overlay = overlay
        self.version = version
        self.inputs = inputs or []
        self.outputs = outputs or []
        self.uses_state = uses_state
        self.errors = errors or []

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "title": self.title,
            "shorttitle": self.shorttitle,
            "overlay": self.overlay,
            "version": self.version,
            "inputs": self.inputs,
            "outputs": self.outputs,
            "uses_state": self.uses_state,
            "errors": self.errors,
        }


def inspect_script(source: str) -> PineInspectResult:
    """Parse ``source`` and return detected inputs/outputs or line-numbered errors."""
    try:
        tree = parse_script(source)
        info = inspect_tree(tree)
        return PineInspectResult(
            ok=True,
            title=info.title,
            shorttitle=info.shorttitle,
            overlay=info.overlay,
            version=info.version,
            inputs=[
                {
                    "key": s.key,
                    "kind": s.kind,
                    "defval": s.defval,
                    "title": s.title,
                    "minval": s.minval,
                    "maxval": s.maxval,
                    "step": s.step,
                    "options": s.options,
                    "line": s.line,
                }
                for s in info.inputs
            ],
            outputs=[{"title": o.title, "kind": o.kind, "line": o.line} for o in info.outputs],
            uses_state=info.uses_state,
        )
    except PineError as e:
        return PineInspectResult(ok=False, errors=[str(e)])
    except Exception as e:  # noqa: BLE001 — surface unexpected parser bugs as validation errors
        return PineInspectResult(ok=False, errors=[f"line 0: {e}"])


def _ohlcv_arrays(df_or_map) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, Any]:
    if isinstance(df_or_map, pd.DataFrame):
        df = df_or_map
        cols = {c.lower(): c for c in df.columns}
        def col(name):
            key = cols.get(name.lower())
            if key is None:
                raise PineRuntimeError(f"OHLCV frame is missing {name}.")
            return df[key].to_numpy(dtype="float64")
        return col("Open"), col("High"), col("Low"), col("Close"), col("Volume") if "volume" in cols else np.ones(len(df)), df.index
    raise PineRuntimeError("evaluate_script expects a pandas DataFrame.")


def evaluate_script(
    source: str,
    data: pd.DataFrame,
    params: Optional[Dict[str, Any]] = None,
) -> EvalResult:
    tree = parse_script(source)
    o, h, l, c, v, idx = _ohlcv_arrays(data)
    return evaluate_parsed(tree, o, h, l, c, v, index=idx, params=params)


def pine_output_columns(indicator_name: str, outputs: Sequence[str]) -> List[str]:
    """Map plot titles onto QuantDesk column names."""
    titles = [str(t) for t in outputs]
    if not titles:
        return [indicator_name]
    if len(titles) == 1:
        return [indicator_name]
    cols = []
    used = set()
    for title in titles:
        col = f"{indicator_name}_{safe_name(title)}"
        base = col
        n = 2
        while col in used:
            col = f"{base}_{n}"
            n += 1
        used.add(col)
        cols.append(col)
    return cols


def pine_indicator_dict(
    name: str,
    script: str,
    params: Optional[Dict[str, Any]] = None,
) -> dict:
    """Build a Strategy Builder indicator dict from a Pine script."""
    info = inspect_script(script)
    if not info.ok:
        raise PineSyntaxError(info.errors[0] if info.errors else "Invalid Pine script.")
    resolved = {}
    incoming = dict(params or {})
    for spec in info.inputs:
        key = spec["key"]
        val = incoming.get(key, spec["defval"])
        if spec["kind"] == "int" and val is not None and not isinstance(val, str):
            val = int(val)
        elif spec["kind"] == "float" and val is not None and not isinstance(val, str):
            val = float(val)
        elif spec["kind"] == "bool":
            val = bool(val)
        resolved[key] = val
    outputs = [o["title"] for o in info.outputs]
    return {
        "name": name,
        "type": "Pine Script",
        "source": "Close",
        "script": script,
        "params": resolved,
        "outputs": outputs,
        "output_columns": pine_output_columns(name, outputs),
        "placement": "overlay" if info.overlay else "panel",
        "pine_title": info.title,
    }


def compute_pine_indicator(
    script: str,
    open_,
    high,
    low,
    close,
    volume,
    index=None,
    params: Optional[Dict[str, Any]] = None,
):
    """Evaluate ``script`` and return a tuple of output arrays in plot order.

    Signature is designed for ``Strategy.I`` inside generated backtesting.py code.
    """
    close_a = np.asarray(close, dtype="float64")
    n = len(close_a)
    open_a = np.asarray(open_, dtype="float64")
    high_a = np.asarray(high, dtype="float64")
    low_a = np.asarray(low, dtype="float64")
    vol_a = np.asarray(volume, dtype="float64") if volume is not None else np.ones(n, dtype="float64")
    tree = parse_script(script)
    result = evaluate_parsed(tree, open_a, high_a, low_a, close_a, vol_a, index=index, params=params or {})
    arrays = []
    for title in result.output_order:
        arr = np.asarray(result.outputs[title], dtype="float64")
        if arr.shape[-1] != n:
            raise PineRuntimeError("Pine output length does not match the price series.")
        arrays.append(arr)
    if not arrays:
        raise PineRuntimeError("Pine script produced no outputs.")
    if len(arrays) == 1:
        return arrays[0]
    return tuple(arrays)
