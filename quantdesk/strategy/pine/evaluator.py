"""Safe AST evaluator for the Pine Script subset. Never uses eval() or exec()."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from quantdesk.strategy.pine import ast_nodes as ast
from quantdesk.strategy.pine import math_lib, ta_lib
from quantdesk.strategy.pine.errors import PineRuntimeError, PineSyntaxError

NAN = np.nan
MAX_BARS = 500_000
MAX_CALL_DEPTH = 32
MAX_HISTORY = 5_000

ALLOWED_NAMESPACES = {
    "ta", "math", "input", "color", "shape", "location", "size", "display",
    "plot", "format", "currency", "scale", "extend", "xloc", "yloc",
    "barmerge", "adjustment", "hline",
}

TA_FUNCS = {
    "ema", "sma", "rma", "wma", "vwma", "rsi", "atr", "stdev", "highest", "lowest",
    "change", "crossover", "crossunder", "pivothigh", "pivotlow", "valuewhen",
    "percentile_nearest_rank", "linreg", "vwap",
}

MATH_FUNCS = {
    "abs", "avg", "max", "min", "pow", "sqrt", "atan", "log", "exp", "round",
    "floor", "ceil", "sign",
}

INPUT_FUNCS = {"int", "float", "bool", "string", "source"}

IGNORED_CALLS = {
    "hline", "bgcolor", "plotcandle", "plotchar", "fill", "barcolor",
    "alertcondition", "alert",
}

VISUAL_KWARGS = {
    "color", "linewidth", "style", "location", "size", "display", "editable",
    "trackprice", "histbase", "offset", "show_last", "join", "transp",
    "text", "textcolor", "force_overlay", "precision", "format",
}

DENIED_ROOTS = {
    "request", "strategy", "array", "matrix", "map", "runtime", "ticker",
    "session", "timeframe", "syminfo", "barstate", "os", "sys", "builtins",
}

DENIED_CALLS = {
    "eval", "exec", "compile", "open", "input_raw", "__import__", "getattr",
    "setattr", "globals", "locals", "vars", "breakpoint",
}


def _is_na_scalar(v: Any) -> bool:
    if v is None:
        return True
    if isinstance(v, (str, bytes)):
        return False
    if isinstance(v, (bool, np.bool_)):
        return False
    try:
        return bool(np.isnan(v))
    except (TypeError, ValueError):
        return False


def _as_float_array(v: Any, n: int) -> np.ndarray:
    if isinstance(v, str):
        raise PineRuntimeError(f"Cannot use string {v!r} as a numeric series.")
    arr = np.asarray(v, dtype="float64")
    if arr.ndim == 0:
        return np.full(n, float(arr), dtype="float64")
    if arr.shape[-1] != n:
        raise PineRuntimeError("Series length mismatch during evaluation.")
    return arr.astype("float64", copy=False)


def _truthy_array(v: np.ndarray) -> np.ndarray:
    return np.isfinite(v) & (v != 0)


def _scalarize(v: Any) -> Any:
    if isinstance(v, np.ndarray):
        if v.ndim == 0:
            return v.item()
        return v
    return v


@dataclass
class InputSpec:
    key: str
    kind: str
    defval: Any
    title: str
    minval: Optional[float] = None
    maxval: Optional[float] = None
    step: Optional[float] = None
    options: Optional[List[Any]] = None
    line: int = 0


@dataclass
class OutputSpec:
    title: str
    kind: str  # plot | plotshape
    line: int = 0


@dataclass
class InspectResult:
    title: str = "Custom Indicator"
    shorttitle: str = ""
    overlay: bool = False
    version: Optional[int] = None
    inputs: List[InputSpec] = field(default_factory=list)
    outputs: List[OutputSpec] = field(default_factory=list)
    uses_state: bool = False
    errors: List[str] = field(default_factory=list)


@dataclass
class EvalResult:
    inspect: InspectResult
    outputs: Dict[str, np.ndarray]
    output_order: List[str]


class _SecurityVisitor:
    """Reject unsafe names, namespaces, and attribute escapes before evaluation."""

    def __init__(self):
        self.uses_state = False
        self.inputs: List[Tuple[ast.Call, Optional[str]]] = []
        self.outputs: List[ast.Call] = []
        self.indicator_call: Optional[ast.Call] = None
        self.func_names = set()

    def visit_script(self, script: ast.Script) -> None:
        for stmt in script.statements:
            self.visit_stmt(stmt, assigned=None)

    def visit_stmt(self, stmt: ast.Stmt, assigned: Optional[str]) -> None:
        if isinstance(stmt, ast.VarDecl):
            self.uses_state = True
            self._check_name(stmt.name, stmt.line, stmt.col)
            self.visit_expr(stmt.value, bind_name=stmt.name)
        elif isinstance(stmt, ast.Assign):
            self._check_name(stmt.name, stmt.line, stmt.col)
            self.visit_expr(stmt.value, bind_name=stmt.name)
        elif isinstance(stmt, ast.Reassign):
            self.uses_state = True
            self._check_name(stmt.name, stmt.line, stmt.col)
            self.visit_expr(stmt.value, bind_name=stmt.name)
        elif isinstance(stmt, ast.IfStmt):
            for cond, body in stmt.branches:
                self.visit_expr(cond)
                for s in body:
                    self.visit_stmt(s, None)
            for s in stmt.else_body:
                self.visit_stmt(s, None)
        elif isinstance(stmt, ast.FuncDef):
            self._check_name(stmt.name, stmt.line, stmt.col)
            if stmt.name in TA_FUNCS or stmt.name in MATH_FUNCS:
                raise PineSyntaxError(f"Cannot redefine built-in {stmt.name!r}.", stmt.line, stmt.col)
            self.func_names.add(stmt.name)
            for p in stmt.params:
                self._check_name(p, stmt.line, stmt.col)
            if stmt.expr_body is not None:
                self.visit_expr(stmt.expr_body)
            for s in stmt.body:
                self.visit_stmt(s, None)
        elif isinstance(stmt, ast.ExprStmt):
            self.visit_expr(stmt.expr)
        else:
            raise PineSyntaxError(f"Unsupported statement {type(stmt).__name__}.", getattr(stmt, "line", 0))

    def visit_expr(self, node: ast.Expr, bind_name: Optional[str] = None) -> None:
        if node is None:
            return
        if isinstance(node, (ast.Number, ast.String, ast.Bool, ast.NaLiteral)):
            return
        if isinstance(node, ast.ListLiteral):
            for item in node.items:
                self.visit_expr(item)
            return
        if isinstance(node, ast.Name):
            self._check_name(node.id, node.line, node.col)
            return
        if isinstance(node, ast.UnaryOp):
            self.visit_expr(node.operand)
            return
        if isinstance(node, (ast.BinOp, ast.Compare, ast.LogicalOp)):
            self.visit_expr(node.left)
            self.visit_expr(node.right)
            return
        if isinstance(node, ast.Ternary):
            self.visit_expr(node.cond)
            self.visit_expr(node.then_expr)
            self.visit_expr(node.else_expr)
            return
        if isinstance(node, ast.History):
            self.visit_expr(node.series)
            self.visit_expr(node.offset)
            return
        if isinstance(node, ast.IfExpr):
            for cond, body in node.branches:
                self.visit_expr(cond)
                for s in body:
                    self.visit_stmt(s, None)
            for s in node.else_body:
                self.visit_stmt(s, None)
            return
        if isinstance(node, ast.Attribute):
            root = self._root_name(node)
            if root in DENIED_ROOTS:
                raise PineSyntaxError(f"Disallowed namespace {root!r}.", node.line, node.col)
            if node.attr.startswith("__"):
                raise PineSyntaxError("Disallowed dunder attribute.", node.line, node.col)
            if isinstance(node.value, ast.Name) and node.value.id not in ALLOWED_NAMESPACES:
                raise PineSyntaxError(
                    f"Attribute access is only allowed on built-in namespaces, not {node.value.id!r}.",
                    node.line, node.col,
                )
            if not isinstance(node.value, (ast.Name, ast.Attribute)):
                raise PineSyntaxError("Disallowed attribute access.", node.line, node.col)
            self.visit_expr(node.value)
            return
        if isinstance(node, ast.Call):
            self._check_call(node, bind_name)
            for a in node.args:
                self.visit_expr(a)
            for a in node.kwargs.values():
                self.visit_expr(a)
            return
        raise PineSyntaxError(f"Unsupported expression {type(node).__name__}.", getattr(node, "line", 0))

    def _root_name(self, node: ast.Expr) -> Optional[str]:
        cur = node
        while isinstance(cur, ast.Attribute):
            cur = cur.value
        if isinstance(cur, ast.Name):
            return cur.id
        return None

    def _check_name(self, name: str, line: int, col: int) -> None:
        if not name or name.startswith("_"):
            raise PineSyntaxError(f"Disallowed identifier {name!r}.", line, col)
        if name in DENIED_ROOTS:
            raise PineSyntaxError(f"Disallowed identifier {name!r}.", line, col)

    def _check_call(self, node: ast.Call, bind_name: Optional[str]) -> None:
        func = node.func
        if isinstance(func, ast.NaLiteral):
            return
        if isinstance(func, ast.Name):
            if func.id in ("plot", "plotshape", "indicator", "nz", "na", "input") or func.id in IGNORED_CALLS:
                if func.id == "indicator":
                    self.indicator_call = node
                if func.id in ("plot", "plotshape"):
                    self.outputs.append(node)
                if func.id == "input":
                    self.inputs.append((node, bind_name))
                return
            if func.id in DENIED_CALLS:
                raise PineSyntaxError(f"Disallowed function call: {func.id}().", node.line, node.col)
            if func.id in self.func_names or func.id in ("nz",):
                return
            # user function may be defined later; allow identifier calls, evaluator resolves
            self._check_name(func.id, func.line, func.col)
            return
        if isinstance(func, ast.Attribute):
            root = self._root_name(func)
            if root == "ta" and func.attr not in TA_FUNCS:
                raise PineSyntaxError(f"Unsupported ta.{func.attr}().", node.line, node.col)
            if root == "math" and func.attr not in MATH_FUNCS and func.attr != "pi":
                raise PineSyntaxError(f"Unsupported math.{func.attr}().", node.line, node.col)
            if root == "input":
                if func.attr not in INPUT_FUNCS:
                    raise PineSyntaxError(f"Unsupported input.{func.attr}().", node.line, node.col)
                self.inputs.append((node, bind_name))
                return
            if root in DENIED_ROOTS:
                raise PineSyntaxError(f"Disallowed call namespace {root!r}.", node.line, node.col)
            if root not in ALLOWED_NAMESPACES and root is not None:
                raise PineSyntaxError(f"Disallowed call {root}.{func.attr}().", node.line, node.col)
            return
        raise PineSyntaxError("Disallowed call target.", node.line, node.col)


def _literal(node: ast.Expr) -> Any:
    if isinstance(node, ast.Number):
        return node.value
    if isinstance(node, ast.String):
        return node.value
    if isinstance(node, ast.Bool):
        return node.value
    if isinstance(node, ast.NaLiteral):
        return NAN
    if isinstance(node, ast.UnaryOp) and node.op == "-" and isinstance(node.operand, ast.Number):
        return -node.operand.value
    if isinstance(node, ast.Name):
        return node.id
    return None


def _call_arg(call: ast.Call, index: int, key: str, default=None):
    if key in call.kwargs:
        return _literal(call.kwargs[key])
    if index < len(call.args):
        return _literal(call.args[index])
    return default


def _sanitize_key(raw: str, fallback: str) -> str:
    text = "".join(c if c.isalnum() else "_" for c in str(raw or "")).strip("_")
    if not text:
        text = fallback
    if text[0].isdigit():
        text = "_" + text
    return text


def inspect_tree(script: ast.Script) -> InspectResult:
    visitor = _SecurityVisitor()
    visitor.visit_script(script)
    info = InspectResult(version=script.version, uses_state=visitor.uses_state)
    if visitor.indicator_call is not None:
        call = visitor.indicator_call
        title = _call_arg(call, 0, "title", "Custom Indicator")
        shorttitle = _call_arg(call, 1, "shorttitle", "")
        overlay = _call_arg(call, 2, "overlay", False)
        info.title = str(title or "Custom Indicator")
        info.shorttitle = str(shorttitle or "")
        info.overlay = bool(overlay) if not isinstance(overlay, str) else overlay.lower() == "true"
    used_keys = set()
    input_i = 0
    for call, bind_name in visitor.inputs:
        input_i += 1
        kind = "float"
        if isinstance(call.func, ast.Attribute):
            kind = call.func.attr
        elif isinstance(call.func, ast.Name) and call.func.id == "input":
            kind = "input"
        defval = _call_arg(call, 0, "defval", 0)
        title = _call_arg(call, 1, "title", bind_name or f"Input {input_i}")
        key_src = bind_name or title or f"input_{input_i}"
        key = _sanitize_key(str(key_src), f"input_{input_i}")
        base = key
        n = 2
        while key in used_keys:
            key = f"{base}_{n}"
            n += 1
        used_keys.add(key)
        options = None
        opt_node = call.kwargs.get("options")
        if isinstance(opt_node, ast.ListLiteral):
            options = [_literal(item) for item in opt_node.items]
        spec = InputSpec(
            key=key,
            kind=kind if kind != "input" else _infer_input_kind(defval),
            defval=defval if defval is not None else (close_default(kind)),
            title=str(title or key),
            minval=_as_opt_float(_call_arg(call, 2, "minval")),
            maxval=_as_opt_float(_call_arg(call, 3, "maxval")),
            step=_as_opt_float(_call_arg(call, 4, "step")),
            options=options,
            line=call.line,
        )
        if kind == "source" and isinstance(defval, str):
            spec.defval = defval
        info.inputs.append(spec)
        call._pine_input_key = key  # type: ignore[attr-defined]
    out_i = 0
    used_titles = set()
    for call in visitor.outputs:
        out_i += 1
        kind = call.func.id if isinstance(call.func, ast.Name) else "plot"
        title = _call_arg(call, 1, "title", None)
        if not title:
            title = f"{kind}_{out_i}"
        title = str(title)
        base = title
        n = 2
        while title in used_titles:
            title = f"{base}_{n}"
            n += 1
        used_titles.add(title)
        info.outputs.append(OutputSpec(title=title, kind=kind, line=call.line))
        call._pine_output_title = title  # type: ignore[attr-defined]
    if not info.outputs:
        raise PineSyntaxError("Script must contain at least one plot() or plotshape() output.")
    return info


def close_default(kind: str):
    if kind == "bool":
        return False
    if kind == "string":
        return ""
    if kind == "source":
        return "close"
    if kind == "int":
        return 0
    return 0.0


def _infer_input_kind(defval: Any) -> str:
    if isinstance(defval, bool):
        return "bool"
    if isinstance(defval, str):
        if defval in {"open", "high", "low", "close", "volume", "hl2", "hlc3", "ohlc4"}:
            return "source"
        return "string"
    if isinstance(defval, (int, float)) and float(defval).is_integer():
        return "int"
    return "float"


def _as_opt_float(v) -> Optional[float]:
    if v is None or isinstance(v, str):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


class Evaluator:
    def __init__(
        self,
        open_: np.ndarray,
        high: np.ndarray,
        low: np.ndarray,
        close: np.ndarray,
        volume: np.ndarray,
        index=None,
        params: Optional[Dict[str, Any]] = None,
        inspect: Optional[InspectResult] = None,
    ):
        self.n = len(close)
        if self.n > MAX_BARS:
            raise PineRuntimeError(f"Series length {self.n} exceeds max bars {MAX_BARS}.")
        self.open = np.asarray(open_, dtype="float64")
        self.high = np.asarray(high, dtype="float64")
        self.low = np.asarray(low, dtype="float64")
        self.close = np.asarray(close, dtype="float64")
        self.volume = np.asarray(volume, dtype="float64")
        self.index = index
        self.params = dict(params or {})
        self.inspect = inspect
        self.outputs: Dict[str, np.ndarray] = {}
        self.output_order: List[str] = []
        self.functions: Dict[str, ast.FuncDef] = {}
        self.call_depth = 0
        hl2 = (self.high + self.low) / 2.0
        hlc3 = (self.high + self.low + self.close) / 3.0
        ohlc4 = (self.open + self.high + self.low + self.close) / 4.0
        self.builtins = {
            "open": self.open,
            "high": self.high,
            "low": self.low,
            "close": self.close,
            "volume": self.volume,
            "hl2": hl2,
            "hlc3": hlc3,
            "ohlc4": ohlc4,
            "bar_index": np.arange(self.n, dtype="float64"),
        }

    def resolve_source(self, name: Any) -> np.ndarray:
        key = str(name or "close").lower()
        mapping = {
            "open": "open", "high": "high", "low": "low", "close": "close",
            "volume": "volume", "hl2": "hl2", "hlc3": "hlc3", "ohlc4": "ohlc4",
        }
        if key not in mapping:
            raise PineRuntimeError(f"Unknown source {name!r}.")
        return self.builtins[mapping[key]]

    def eval_vectorized(self, script: ast.Script) -> EvalResult:
        env: Dict[str, Any] = dict(self.builtins)
        env["math.pi"] = math_lib.PI
        self._collect_functions(script)
        for stmt in script.statements:
            self._exec_vec(stmt, env)
        return EvalResult(inspect=self.inspect, outputs=self.outputs, output_order=self.output_order)

    def eval_stateful(self, script: ast.Script) -> EvalResult:
        self._collect_functions(script)
        # History of every assigned series, filled bar by bar.
        series_hist: Dict[str, np.ndarray] = {k: v.copy() for k, v in self.builtins.items()}
        var_state: Dict[str, Any] = {}
        declared_vars = set()
        plot_bufs = {}
        for spec in (self.inspect.outputs if self.inspect else []):
            plot_bufs[spec.title] = np.full(self.n, NAN, dtype="float64")
            self.output_order.append(spec.title)

        for i in range(self.n):
            env: Dict[str, Any] = {k: series_hist[k][i] for k in self.builtins}
            env["_bar"] = i
            env["_hist"] = series_hist
            for stmt in script.statements:
                self._exec_bar(stmt, env, series_hist, var_state, declared_vars, i, plot_bufs)
            for name, val in env.items():
                if name.startswith("_") or name in self.builtins:
                    continue
                if name not in series_hist:
                    series_hist[name] = np.full(self.n, NAN, dtype="float64")
                series_hist[name][i] = self._to_bar_number(val)

        self.outputs = plot_bufs
        return EvalResult(inspect=self.inspect, outputs=self.outputs, output_order=self.output_order)

    def _collect_functions(self, script: ast.Script) -> None:
        for stmt in script.statements:
            if isinstance(stmt, ast.FuncDef):
                self.functions[stmt.name] = stmt

    def _to_bar_number(self, val: Any) -> float:
        if isinstance(val, str):
            return NAN
        if isinstance(val, (bool, np.bool_)):
            return 1.0 if val else 0.0
        try:
            f = float(val)
        except (TypeError, ValueError):
            return NAN
        return f

    # ----- vectorized execution -----
    def _exec_vec(self, stmt: ast.Stmt, env: Dict[str, Any]) -> Any:
        if isinstance(stmt, ast.FuncDef):
            return None
        if isinstance(stmt, ast.Assign):
            env[stmt.name] = self._eval_vec(stmt.value, env)
            return env[stmt.name]
        if isinstance(stmt, ast.VarDecl):
            raise PineRuntimeError("var declarations require stateful evaluation.", stmt.line, stmt.col)
        if isinstance(stmt, ast.Reassign):
            raise PineRuntimeError("':=' requires stateful evaluation.", stmt.line, stmt.col)
        if isinstance(stmt, ast.IfStmt):
            return self._exec_if_vec(stmt.branches, stmt.else_body, env)
        if isinstance(stmt, ast.ExprStmt):
            return self._eval_vec(stmt.expr, env)
        raise PineRuntimeError(f"Unsupported statement {type(stmt).__name__}.", stmt.line, stmt.col)

    def _exec_if_vec(self, branches, else_body, env: Dict[str, Any]):
        remaining = np.ones(self.n, dtype=bool)
        snapshots = []
        branch_vals = []
        for cond_expr, body in branches:
            cond = _truthy_array(_as_float_array(self._eval_vec(cond_expr, env), self.n))
            take = remaining & cond
            local = dict(env)
            last = NAN
            for s in body:
                last = self._exec_vec(s, local)
            snapshots.append((take, local))
            branch_vals.append((take, last))
            remaining = remaining & ~cond
        else_local = dict(env)
        else_last = NAN
        for s in else_body:
            else_last = self._exec_vec(s, else_local)
        keys = set()
        for _, loc in snapshots:
            keys.update(loc)
        keys.update(else_local)
        for k in keys:
            if k in self.builtins or k == "math.pi":
                continue
            merged = _as_float_array(else_local.get(k, env.get(k, NAN)), self.n)
            for take, loc in reversed(snapshots):
                merged = np.where(take, _as_float_array(loc.get(k, env.get(k, NAN)), self.n), merged)
            env[k] = merged
        result = _as_float_array(else_last, self.n)
        for take, last in reversed(branch_vals):
            result = np.where(take, _as_float_array(last, self.n), result)
        return result

    def _eval_vec(self, node: ast.Expr, env: Dict[str, Any]) -> Any:
        if isinstance(node, ast.Number):
            return float(node.value)
        if isinstance(node, ast.String):
            return node.value
        if isinstance(node, ast.Bool):
            return 1.0 if node.value else 0.0
        if isinstance(node, ast.NaLiteral):
            return NAN
        if isinstance(node, ast.Name):
            if node.id in env:
                return env[node.id]
            if node.id in self.functions:
                return node.id
            raise PineRuntimeError(f"Unknown identifier {node.id!r}.", node.line, node.col)
        if isinstance(node, ast.UnaryOp):
            val = self._eval_vec(node.operand, env)
            if node.op == "not":
                arr = _as_float_array(val, self.n)
                return (~_truthy_array(arr)).astype("float64")
            arr = _as_float_array(val, self.n)
            return arr if node.op == "+" else -arr
        if isinstance(node, ast.BinOp):
            return self._binop_vec(node, env)
        if isinstance(node, ast.Compare):
            return self._cmp_vec(node, env)
        if isinstance(node, ast.LogicalOp):
            l = _truthy_array(_as_float_array(self._eval_vec(node.left, env), self.n))
            r = _truthy_array(_as_float_array(self._eval_vec(node.right, env), self.n))
            out = (l | r) if node.op == "or" else (l & r)
            return out.astype("float64")
        if isinstance(node, ast.Ternary):
            cond = _truthy_array(_as_float_array(self._eval_vec(node.cond, env), self.n))
            a = _as_float_array(self._eval_vec(node.then_expr, env), self.n)
            b = _as_float_array(self._eval_vec(node.else_expr, env), self.n)
            return np.where(cond, a, b)
        if isinstance(node, ast.History):
            series = _as_float_array(self._eval_vec(node.series, env), self.n)
            off = self._eval_vec(node.offset, env)
            return self._history_vec(series, off, node)
        if isinstance(node, ast.ListLiteral):
            return [_literal(item) if _literal(item) is not None else self._eval_vec(item, env) for item in node.items]
        if isinstance(node, ast.IfExpr):
            return self._eval_if_expr_vec(node, env)
        if isinstance(node, ast.Attribute):
            return self._eval_attr(node, env, bar=None)
        if isinstance(node, ast.Call):
            return self._eval_call_vec(node, env)
        raise PineRuntimeError(f"Unsupported expression {type(node).__name__}.", getattr(node, "line", 0))

    def _binop_vec(self, node: ast.BinOp, env) -> np.ndarray:
        l = _as_float_array(self._eval_vec(node.left, env), self.n)
        r = _as_float_array(self._eval_vec(node.right, env), self.n)
        with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
            if node.op == "+":
                out = l + r
            elif node.op == "-":
                out = l - r
            elif node.op == "*":
                out = l * r
            elif node.op == "/":
                out = np.where(r == 0, NAN, l / r)
            elif node.op == "%":
                out = np.where(r == 0, NAN, np.remainder(l, r))
            else:
                raise PineRuntimeError(f"Unsupported operator {node.op}.", node.line, node.col)
        return np.where(np.isfinite(l) & np.isfinite(r), out, NAN)

    def _cmp_vec(self, node: ast.Compare, env) -> np.ndarray:
        l = _as_float_array(self._eval_vec(node.left, env), self.n)
        r = _as_float_array(self._eval_vec(node.right, env), self.n)
        finite = np.isfinite(l) & np.isfinite(r)
        if node.op == "==":
            res = l == r
        elif node.op == "!=":
            res = l != r
        elif node.op == "<":
            res = l < r
        elif node.op == "<=":
            res = l <= r
        elif node.op == ">":
            res = l > r
        else:
            res = l >= r
        return np.where(finite, res.astype("float64"), 0.0)

    def _history_vec(self, series: np.ndarray, off: Any, node: ast.History) -> np.ndarray:
        if isinstance(off, np.ndarray):
            if not np.all(off == off.reshape(-1)[0]):
                raise PineRuntimeError("History offset must be a constant integer.", node.line, node.col)
            off = off.reshape(-1)[0]
        k = int(off)
        if k < 0:
            raise PineRuntimeError("Negative history offsets (lookahead) are not allowed.", node.line, node.col)
        if k > MAX_HISTORY:
            raise PineRuntimeError(f"History offset {k} exceeds max {MAX_HISTORY}.", node.line, node.col)
        out = np.full(self.n, NAN, dtype="float64")
        if k == 0:
            return series.copy()
        if k < self.n:
            out[k:] = series[:-k]
        return out

    def _eval_if_expr_vec(self, node: ast.IfExpr, env) -> np.ndarray:
        remaining = np.ones(self.n, dtype=bool)
        result = np.full(self.n, NAN, dtype="float64")
        for cond_expr, body in node.branches:
            cond = _truthy_array(_as_float_array(self._eval_vec(cond_expr, env), self.n))
            take = remaining & cond
            local = dict(env)
            val = NAN
            for s in body:
                val = self._exec_vec(s, local)
            result = np.where(take, _as_float_array(val, self.n), result)
            remaining = remaining & ~cond
        if node.else_body:
            local = dict(env)
            val = NAN
            for s in node.else_body:
                val = self._exec_vec(s, local)
            result = np.where(remaining, _as_float_array(val, self.n), result)
        return result

    def _eval_attr(self, node: ast.Attribute, env, bar: Optional[int]):
        if isinstance(node.value, ast.Name) and node.value.id == "math" and node.attr == "pi":
            return math_lib.PI
        # Visual constants such as color.red evaluate to a dummy token and are ignored by plot().
        if isinstance(node.value, ast.Name) and node.value.id in ALLOWED_NAMESPACES:
            return f"{node.value.id}.{node.attr}"
        raise PineRuntimeError("Disallowed attribute access.", node.line, node.col)

    def _eval_call_vec(self, node: ast.Call, env) -> Any:
        args = [self._eval_vec(a, env) for a in node.args]
        kwargs = {k: self._eval_vec(v, env) for k, v in node.kwargs.items()}
        return self._dispatch_call(node, args, kwargs, env, bar=None)

    def _dispatch_call(self, node: ast.Call, args, kwargs, env, bar: Optional[int]) -> Any:
        func = node.func
        if isinstance(func, ast.NaLiteral) or (isinstance(func, ast.Name) and func.id == "na"):
            x = args[0] if args else kwargs.get("x", NAN)
            return self._na_check(x, bar)
        if isinstance(func, ast.Name):
            name = func.id
            if name == "nz":
                return self._nz(args, kwargs, bar)
            if name == "indicator":
                return NAN
            if name in IGNORED_CALLS:
                return NAN
            if name == "plot":
                return self._register_plot(node, args, kwargs, bar, kind="plot")
            if name == "plotshape":
                return self._register_plot(node, args, kwargs, bar, kind="plotshape")
            if name == "input":
                return self._eval_input(node, args, kwargs, kind=None, bar=bar)
            if name in self.functions:
                return self._call_user_func(name, args, kwargs, env, bar)
            raise PineRuntimeError(f"Unknown function {name}().", node.line, node.col)
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            ns, attr = func.value.id, func.attr
            if ns == "input":
                return self._eval_input(node, args, kwargs, kind=attr, bar=bar)
            if ns == "ta":
                return self._call_ta(attr, args, kwargs, bar)
            if ns == "math":
                return self._call_math(attr, args, kwargs, bar)
            if ns in ALLOWED_NAMESPACES:
                return NAN
        raise PineRuntimeError("Disallowed function call.", node.line, node.col)

    def _na_check(self, x, bar):
        if bar is None:
            arr = _as_float_array(x, self.n)
            return (~np.isfinite(arr)).astype("float64")
        return 1.0 if _is_na_scalar(x) else 0.0

    def _nz(self, args, kwargs, bar):
        x = args[0] if args else kwargs.get("x", NAN)
        repl = args[1] if len(args) > 1 else kwargs.get("replacement", 0.0)
        if bar is None:
            xa = _as_float_array(x, self.n)
            ra = _as_float_array(repl, self.n)
            return np.where(np.isfinite(xa), xa, ra)
        return repl if _is_na_scalar(x) else x

    def _eval_input(self, node, args, kwargs, kind, bar):
        key = getattr(node, "_pine_input_key", None)
        spec = None
        if self.inspect and key:
            spec = next((s for s in self.inspect.inputs if s.key == key), None)
        if kind is None:
            defval = args[0] if args else kwargs.get("defval", 0.0)
            kind = spec.kind if spec else _infer_input_kind(_scalarize(defval) if not isinstance(defval, np.ndarray) else "float")
        raw = self.params.get(key, spec.defval if spec else (args[0] if args else kwargs.get("defval")))
        if kind == "source":
            if isinstance(raw, str):
                series = self.resolve_source(raw)
            elif isinstance(raw, np.ndarray):
                series = raw
            else:
                # default may be a series from close identifier already evaluated
                defv = args[0] if args else kwargs.get("defval", self.close)
                series = defv if isinstance(defv, np.ndarray) else self.resolve_source(defv if isinstance(defv, str) else "close")
            return series if bar is None else float(series[bar])
        if kind == "bool":
            val = bool(raw) if not isinstance(raw, str) else raw.lower() in ("1", "true", "yes")
            num = 1.0 if val else 0.0
            return num if bar is not None else num
        if kind == "string":
            return "" if raw is None else str(raw)
        try:
            num = float(raw)
        except (TypeError, ValueError) as e:
            raise PineRuntimeError(f"Input {key!r} must be numeric.", node.line, node.col) from e
        if spec and spec.minval is not None and num < spec.minval:
            num = spec.minval
        if spec and spec.maxval is not None and num > spec.maxval:
            num = spec.maxval
        if kind == "int":
            num = float(int(num))
        return num if bar is not None else num

    def _call_ta(self, attr, args, kwargs, bar):
        def arg(i, key, default=None):
            if key in kwargs:
                return kwargs[key]
            if i < len(args):
                return args[i]
            return default

        # ta.* always computed on series. In bar mode, use the prefix up to the current bar
        # so future NaNs cannot leak into recursive averages.
        def pref(x):
            arr = np.asarray(x, dtype="float64")
            if bar is None or arr.ndim == 0:
                return arr
            return arr[: bar + 1]

        high = pref(self.high)
        low = pref(self.low)
        close = pref(self.close)
        volume = pref(self.volume)
        index = None if self.index is None or bar is None else self.index[: bar + 1]
        if bar is None:
            index = self.index

        if attr == "sma":
            series = ta_lib.sma(pref(self._series_arg(arg(0, "source", self.close), bar)), arg(1, "length", 9))
        elif attr == "ema":
            series = ta_lib.ema(pref(self._series_arg(arg(0, "source", self.close), bar)), arg(1, "length", 9))
        elif attr == "rma":
            series = ta_lib.rma(pref(self._series_arg(arg(0, "source", self.close), bar)), arg(1, "length", 9))
        elif attr == "wma":
            series = ta_lib.wma(pref(self._series_arg(arg(0, "source", self.close), bar)), arg(1, "length", 9))
        elif attr == "vwma":
            src = arg(0, "source", self.close)
            length = arg(1, "length", 9)
            series = ta_lib.vwma(pref(self._series_arg(src, bar)), length, volume)
        elif attr == "rsi":
            series = ta_lib.rsi(pref(self._series_arg(arg(0, "source", self.close), bar)), arg(1, "length", 14))
        elif attr == "atr":
            series = ta_lib.atr(high, low, close, arg(0, "length", 14))
        elif attr == "stdev":
            series = ta_lib.stdev(pref(self._series_arg(arg(0, "source", self.close), bar)), arg(1, "length", 9))
        elif attr == "highest":
            if len(args) + len(kwargs) == 1:
                series = ta_lib.highest(high, arg(0, "length", 9))
            else:
                series = ta_lib.highest(pref(self._series_arg(arg(0, "source", self.high), bar)), arg(1, "length", 9))
        elif attr == "lowest":
            if len(args) + len(kwargs) == 1:
                series = ta_lib.lowest(low, arg(0, "length", 9))
            else:
                series = ta_lib.lowest(pref(self._series_arg(arg(0, "source", self.low), bar)), arg(1, "length", 9))
        elif attr == "change":
            series = ta_lib.change(pref(self._series_arg(arg(0, "source", self.close), bar)), arg(1, "length", 1))
        elif attr == "crossover":
            series = ta_lib.crossover(pref(self._series_arg(arg(0, "a"), bar)), pref(self._series_arg(arg(1, "b"), bar)))
        elif attr == "crossunder":
            series = ta_lib.crossunder(pref(self._series_arg(arg(0, "a"), bar)), pref(self._series_arg(arg(1, "b"), bar)))
        elif attr == "pivothigh":
            if len(args) == 2:
                series = ta_lib.pivothigh(high, arg(0, "leftbars"), arg(1, "rightbars"))
            else:
                series = ta_lib.pivothigh(pref(self._series_arg(arg(0, "source", self.high), bar)), arg(1, "leftbars"), arg(2, "rightbars"))
        elif attr == "pivotlow":
            if len(args) == 2:
                series = ta_lib.pivotlow(low, arg(0, "leftbars"), arg(1, "rightbars"))
            else:
                series = ta_lib.pivotlow(pref(self._series_arg(arg(0, "source", self.low), bar)), arg(1, "leftbars"), arg(2, "rightbars"))
        elif attr == "valuewhen":
            series = ta_lib.valuewhen(
                pref(self._series_arg(arg(0, "condition"), bar)),
                pref(self._series_arg(arg(1, "source"), bar)),
                arg(2, "occurrence", 0),
            )
        elif attr == "percentile_nearest_rank":
            series = ta_lib.percentile_nearest_rank(
                pref(self._series_arg(arg(0, "source"), bar)), arg(1, "length"), arg(2, "percentage"),
            )
        elif attr == "linreg":
            series = ta_lib.linreg(
                pref(self._series_arg(arg(0, "source"), bar)), arg(1, "length"), arg(2, "offset", 0),
            )
        elif attr == "vwap":
            src = arg(0, "source", self.builtins["hlc3"])
            series = ta_lib.vwap(pref(self._series_arg(src, bar)), volume, index)
        else:
            raise PineRuntimeError(f"Unsupported ta.{attr}().")
        if bar is None:
            return series
        return float(series[-1]) if len(series) else NAN

    def _series_arg(self, val, bar):
        """Return a full series for ta.* even during bar-by-bar evaluation."""
        if isinstance(val, np.ndarray):
            return val
        if bar is None:
            return _as_float_array(val, self.n)
        # Scalar from current bar: reconstruct from history if possible is hard.
        # Callers in stateful mode pass history arrays via _eval_bar for names.
        return _as_float_array(val, self.n)

    def _call_math(self, attr, args, kwargs, bar):
        if attr == "abs":
            out = math_lib.abs_(args[0])
        elif attr == "avg":
            out = math_lib.avg(*args)
        elif attr == "max":
            out = math_lib.max_(*args)
        elif attr == "min":
            out = math_lib.min_(*args)
        elif attr == "pow":
            out = math_lib.pow_(args[0], args[1] if len(args) > 1 else kwargs.get("exponent", 1))
        elif attr == "sqrt":
            out = math_lib.sqrt(args[0])
        elif attr == "atan":
            out = math_lib.atan(args[0])
        elif attr == "log":
            out = math_lib.log(args[0])
        elif attr == "exp":
            out = math_lib.exp(args[0])
        elif attr == "round":
            prec = args[1] if len(args) > 1 else kwargs.get("precision")
            out = math_lib.round_(args[0], prec)
        elif attr == "floor":
            out = math_lib.floor(args[0])
        elif attr == "ceil":
            out = math_lib.ceil(args[0])
        elif attr == "sign":
            out = math_lib.sign(args[0])
        else:
            raise PineRuntimeError(f"Unsupported math.{attr}().")
        if bar is None:
            return out
        arr = np.asarray(out, dtype="float64")
        if arr.ndim == 0:
            return float(arr)
        return float(arr[bar]) if bar < arr.shape[-1] else float(arr.reshape(-1)[-1])

    def _register_plot(self, node, args, kwargs, bar, kind: str):
        title = getattr(node, "_pine_output_title", None) or kwargs.get("title") or f"{kind}"
        title = str(title)
        series = args[0] if args else kwargs.get("series", NAN)
        if kind == "plotshape":
            if bar is None:
                cond = _truthy_array(_as_float_array(series, self.n)).astype("float64")
            else:
                cond = 1.0 if (not _is_na_scalar(series) and float(series) != 0.0) else 0.0
            series = cond
        if bar is None:
            arr = _as_float_array(series, self.n)
            self.outputs[title] = arr
            if title not in self.output_order:
                self.output_order.append(title)
            return arr
        return series

    def _call_user_func(self, name, args, kwargs, env, bar):
        self.call_depth += 1
        if self.call_depth > MAX_CALL_DEPTH:
            raise PineRuntimeError("Function recursion/call depth exceeded.")
        try:
            fn = self.functions[name]
            local = dict(env)
            for i, p in enumerate(fn.params):
                if p in kwargs:
                    local[p] = kwargs[p]
                elif i < len(args):
                    local[p] = args[i]
                else:
                    raise PineRuntimeError(f"Missing argument {p!r} for {name}().")
            if fn.expr_body is not None:
                return self._eval_vec(fn.expr_body, local) if bar is None else self._eval_bar(fn.expr_body, local, env.get("_hist", {}), bar)
            result = NAN
            if bar is None:
                for s in fn.body:
                    result = self._exec_vec(s, local)
            else:
                hist = env.get("_hist", {})
                var_state = env.get("_var_state", {})
                declared = env.get("_declared_vars", set())
                plot_bufs = env.get("_plot_bufs", {})
                for s in fn.body:
                    result = self._exec_bar(s, local, hist, var_state, declared, bar, plot_bufs)
            return result
        finally:
            self.call_depth -= 1

    # ----- bar-by-bar execution -----
    def _exec_bar(self, stmt, env, hist, var_state, declared_vars, i, plot_bufs):
        env["_bar"] = i
        env["_hist"] = hist
        env["_var_state"] = var_state
        env["_declared_vars"] = declared_vars
        env["_plot_bufs"] = plot_bufs
        if isinstance(stmt, ast.FuncDef):
            return None
        if isinstance(stmt, ast.VarDecl):
            declared_vars.add(stmt.name)
            if stmt.name not in var_state:
                var_state[stmt.name] = self._eval_bar(stmt.value, env, hist, i)
            env[stmt.name] = var_state[stmt.name]
            self._store_hist(hist, stmt.name, i, env[stmt.name])
            return env[stmt.name]
        if isinstance(stmt, ast.Assign):
            env[stmt.name] = self._eval_bar(stmt.value, env, hist, i)
            self._store_hist(hist, stmt.name, i, env[stmt.name])
            return env[stmt.name]
        if isinstance(stmt, ast.Reassign):
            env[stmt.name] = self._eval_bar(stmt.value, env, hist, i)
            if stmt.name in declared_vars or stmt.name in var_state:
                var_state[stmt.name] = env[stmt.name]
            self._store_hist(hist, stmt.name, i, env[stmt.name])
            return env[stmt.name]
        if isinstance(stmt, ast.IfStmt):
            taken = False
            result = NAN
            for cond, body in stmt.branches:
                if self._bar_truthy(self._eval_bar(cond, env, hist, i)):
                    for s in body:
                        result = self._exec_bar(s, env, hist, var_state, declared_vars, i, plot_bufs)
                    taken = True
                    break
            if not taken:
                for s in stmt.else_body:
                    result = self._exec_bar(s, env, hist, var_state, declared_vars, i, plot_bufs)
            return result
        if isinstance(stmt, ast.ExprStmt):
            val = self._eval_bar(stmt.expr, env, hist, i)
            if isinstance(stmt.expr, ast.Call) and isinstance(stmt.expr.func, ast.Name) and stmt.expr.func.id in ("plot", "plotshape"):
                title = getattr(stmt.expr, "_pine_output_title", None)
                if title:
                    plot_bufs[title][i] = self._to_bar_number(val)
            return val
        raise PineRuntimeError(f"Unsupported statement {type(stmt).__name__}.", stmt.line, stmt.col)

    def _store_hist(self, hist, name, i, val) -> None:
        if name not in hist:
            hist[name] = np.full(self.n, NAN, dtype="float64")
        hist[name][i] = self._to_bar_number(val)

    def _bar_truthy(self, v) -> bool:
        if isinstance(v, str):
            return bool(v)
        if _is_na_scalar(v):
            return False
        return float(v) != 0.0

    def _eval_bar(self, node, env, hist, i) -> Any:
        if isinstance(node, ast.Number):
            return float(node.value)
        if isinstance(node, ast.String):
            return node.value
        if isinstance(node, ast.Bool):
            return 1.0 if node.value else 0.0
        if isinstance(node, ast.NaLiteral):
            return NAN
        if isinstance(node, ast.Name):
            if node.id in env and node.id not in ("_hist",):
                val = env[node.id]
                if isinstance(val, np.ndarray):
                    return float(val[i])
                return val
            if node.id in hist:
                return float(hist[node.id][i])
            if node.id in self.builtins:
                return float(self.builtins[node.id][i])
            raise PineRuntimeError(f"Unknown identifier {node.id!r}.", node.line, node.col)
        if isinstance(node, ast.UnaryOp):
            val = self._eval_bar(node.operand, env, hist, i)
            if node.op == "not":
                return 0.0 if self._bar_truthy(val) else 1.0
            if _is_na_scalar(val):
                return NAN
            return float(val) if node.op == "+" else -float(val)
        if isinstance(node, ast.BinOp):
            l = self._eval_bar(node.left, env, hist, i)
            r = self._eval_bar(node.right, env, hist, i)
            if isinstance(l, str) or isinstance(r, str):
                if node.op == "+" and isinstance(l, str) and isinstance(r, str):
                    return l + r
                raise PineRuntimeError("String arithmetic is not supported.", node.line, node.col)
            if _is_na_scalar(l) or _is_na_scalar(r):
                return NAN
            lf, rf = float(l), float(r)
            if node.op == "+":
                return lf + rf
            if node.op == "-":
                return lf - rf
            if node.op == "*":
                return lf * rf
            if node.op == "/":
                return NAN if rf == 0 else lf / rf
            if node.op == "%":
                return NAN if rf == 0 else lf % rf
            raise PineRuntimeError(f"Unsupported operator {node.op}.", node.line, node.col)
        if isinstance(node, ast.Compare):
            l = self._eval_bar(node.left, env, hist, i)
            r = self._eval_bar(node.right, env, hist, i)
            if _is_na_scalar(l) or _is_na_scalar(r):
                return 0.0
            lf, rf = float(l), float(r)
            ops = {"==": lf == rf, "!=": lf != rf, "<": lf < rf, "<=": lf <= rf, ">": lf > rf, ">=": lf >= rf}
            return 1.0 if ops[node.op] else 0.0
        if isinstance(node, ast.LogicalOp):
            l = self._bar_truthy(self._eval_bar(node.left, env, hist, i))
            r = self._bar_truthy(self._eval_bar(node.right, env, hist, i))
            return 1.0 if ((l or r) if node.op == "or" else (l and r)) else 0.0
        if isinstance(node, ast.Ternary):
            if self._bar_truthy(self._eval_bar(node.cond, env, hist, i)):
                return self._eval_bar(node.then_expr, env, hist, i)
            return self._eval_bar(node.else_expr, env, hist, i)
        if isinstance(node, ast.History):
            off = self._eval_bar(node.offset, env, hist, i)
            k = int(off)
            if k < 0:
                raise PineRuntimeError("Negative history offsets (lookahead) are not allowed.", node.line, node.col)
            if k > MAX_HISTORY:
                raise PineRuntimeError(f"History offset {k} exceeds max {MAX_HISTORY}.", node.line, node.col)
            src_series = self._history_source_series(node.series, env, hist, i)
            j = i - k
            if j < 0:
                return NAN
            return float(src_series[j])
        if isinstance(node, ast.ListLiteral):
            return [_literal(item) for item in node.items]
        if isinstance(node, ast.IfExpr):
            for cond, body in node.branches:
                if self._bar_truthy(self._eval_bar(cond, env, hist, i)):
                    val = NAN
                    local = env
                    for s in body:
                        val = self._exec_bar(s, local, hist, env.get("_var_state", {}), env.get("_declared_vars", set()), i, env.get("_plot_bufs", {}))
                    return val
            val = NAN
            for s in node.else_body:
                val = self._exec_bar(s, env, hist, env.get("_var_state", {}), env.get("_declared_vars", set()), i, env.get("_plot_bufs", {}))
            return val
        if isinstance(node, ast.Attribute):
            return self._eval_attr(node, env, bar=i)
        if isinstance(node, ast.Call):
            return self._eval_call_bar(node, env, hist, i)
        raise PineRuntimeError(f"Unsupported expression {type(node).__name__}.", getattr(node, "line", 0))

    def _history_source_series(self, series_node, env, hist, i) -> np.ndarray:
        if isinstance(series_node, ast.Name):
            name = series_node.id
            if name in hist:
                return hist[name]
            if name in self.builtins:
                return self.builtins[name]
        vec_env = dict(self.builtins)
        vec_env.update(hist)
        series = _as_float_array(self._eval_vec(series_node, vec_env), self.n)
        return series

    def _eval_call_bar(self, node, env, hist, i):
        # For ta.* we need full series arguments, not just current-bar scalars.
        if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name) and node.func.value.id == "ta":
            args = [self._eval_seriesish(a, env, hist, i) for a in node.args]
            kwargs = {k: self._eval_seriesish(v, env, hist, i) for k, v in node.kwargs.items()}
            return self._dispatch_call(node, args, kwargs, env, bar=i)
        args = [self._eval_bar(a, env, hist, i) for a in node.args]
        kwargs = {k: self._eval_bar(v, env, hist, i) for k, v in node.kwargs.items()}
        # input.source should still resolve to series then index
        if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name) and node.func.value.id == "input" and node.func.attr == "source":
            series = self._eval_input(node, args, kwargs, kind="source", bar=None)
            return float(np.asarray(series, dtype="float64")[i])
        if isinstance(node.func, ast.Name) and node.func.id == "input":
            return self._eval_input(node, args, kwargs, kind=None, bar=i)
        return self._dispatch_call(node, args, kwargs, env, bar=i)

    def _eval_seriesish(self, node, env, hist, i):
        if isinstance(node, ast.Name):
            if node.id in hist:
                return hist[node.id]
            if node.id in self.builtins:
                return self.builtins[node.id]
            if node.id in env and isinstance(env[node.id], np.ndarray):
                return env[node.id]
        if isinstance(node, ast.Call):
            # Evaluate nested calls vectorized when possible by running a mini vector eval of the node
            # using reconstructed env of full series.
            vec_env = dict(self.builtins)
            vec_env.update({k: v for k, v in hist.items()})
            try:
                return self._eval_vec(node, vec_env)
            except Exception:
                pass
        val = self._eval_bar(node, env, hist, i)
        if isinstance(val, np.ndarray):
            return val
        # Constant length / scalar
        if isinstance(val, (int, float, np.floating)):
            return float(val)
        return val


def evaluate_parsed(
    script: ast.Script,
    open_, high, low, close, volume,
    index=None,
    params: Optional[Dict[str, Any]] = None,
) -> EvalResult:
    info = inspect_tree(script)
    ev = Evaluator(open_, high, low, close, volume, index=index, params=params, inspect=info)
    if info.uses_state:
        return ev.eval_stateful(script)
    return ev.eval_vectorized(script)
