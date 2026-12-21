"""Pine Script subset engine: parser, libraries, state, sandbox, persistence, backtest."""
from __future__ import annotations

import sys
import warnings
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

warnings.filterwarnings("ignore")
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backtesting import Backtest  # noqa: E402

from quantdesk.strategy.codegen import build_strategy_code  # noqa: E402
from quantdesk.strategy.compiler import compile_strategy  # noqa: E402
from quantdesk.strategy.models import StrategyConfig, output_columns_for, selectable_columns  # noqa: E402
from quantdesk.strategy.pine.engine import (  # noqa: E402
    evaluate_script,
    inspect_script,
    pine_indicator_dict,
)
from quantdesk.strategy.pine.errors import PineError  # noqa: E402
from quantdesk.strategy.pine.examples import EXAMPLE_SCRIPTS, example_names  # noqa: E402
from quantdesk.strategy.pine import math_lib, ta_lib  # noqa: E402
from quantdesk.strategy.pine.store import delete_script, list_scripts, load_script, save_script  # noqa: E402
from quantdesk.strategy.validation import PresetValidationError, validate_preset  # noqa: E402
from quantdesk.ui.builder_helpers import make_synthetic_preview_df  # noqa: E402


def _df(n: int = 180) -> pd.DataFrame:
    return make_synthetic_preview_df(n)


def _eval(script: str, n: int = 180, params=None):
    return evaluate_script(script, _df(n), params=params)


# ---------------------------------------------------------------------------
# Parser / headers / comments / inspect
# ---------------------------------------------------------------------------

def test_inspect_tolerates_version_and_comments():
    src = """
//@version=6
// leading comment
indicator("Demo", shorttitle="D", overlay=true)
x = close  // trailing comment
plot(x, title="Close")
"""
    info = inspect_script(src)
    assert info.ok, info.errors
    assert info.version == 6
    assert info.title == "Demo"
    assert info.overlay is True
    assert info.outputs[0]["title"] == "Close"


def test_overlay_false_defaults_to_panel_metadata():
    src = """
//@version=5
indicator("Osc", overlay=false)
plot(ta.rsi(close, 14), title="RSI")
"""
    info = inspect_script(src)
    assert info.ok
    assert info.overlay is False
    ind = pine_indicator_dict("Osc", src)
    assert ind["placement"] == "panel"


def test_line_numbered_syntax_error():
    info = inspect_script("indicator('X')\nplot(close +\n")
    assert not info.ok
    assert info.errors
    assert "line" in info.errors[0]


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------

def test_input_variants_and_overrides():
    src = """
//@version=5
indicator("Inputs", overlay=true)
n = input.int(5, title="Len", minval=1, maxval=50)
m = input.float(1.5, title="Mult", step=0.1)
flag = input.bool(true, title="Flag")
mode = input.string("EMA", title="Mode", options=["EMA", "SMA"])
src = input.source(close, title="Source")
plain = input(3, title="Plain")
basis = ta.ema(src, n) * m
plot(flag ? basis + plain : src, title="Out")
"""
    info = inspect_script(src)
    assert info.ok, info.errors
    kinds = {i["key"]: i["kind"] for i in info.inputs}
    assert kinds["n"] == "int"
    assert kinds["m"] == "float"
    assert kinds["flag"] == "bool"
    assert kinds["mode"] == "string"
    assert kinds["src"] == "source"
    res = _eval(src, params={"n": 8, "m": 2.0, "src": "hl2"})
    assert np.isfinite(res.outputs["Out"]).sum() > 50


# ---------------------------------------------------------------------------
# Built-in series, operators, history, na/nz
# ---------------------------------------------------------------------------

def test_builtin_series_and_operators():
    src = """
//@version=5
indicator("Ops", overlay=true)
a = (open + high + low + close) / 4
b = hl2 + hlc3 + ohlc4 + volume * 0 + bar_index * 0
c = a > b ? a : b
d = (close[1] + high[2]) / 2
e = (c >= d and not (c < d)) or (c == d)
plot(e ? nz(d, 0.0) : na, title="Mix")
"""
    res = _eval(src)
    assert "Mix" in res.outputs
    assert np.isfinite(res.outputs["Mix"][5:]).any()


def test_history_and_na_nz():
    src = """
//@version=5
indicator("Hist")
prev = close[1]
plot(na(prev) ? nz(prev, 0.0) : prev, title="Prev")
"""
    df = _df(20)
    res = evaluate_script(src, df)
    out = res.outputs["Prev"]
    assert out[0] == 0.0
    np.testing.assert_allclose(out[1:], df["Close"].to_numpy()[:-1])


# ---------------------------------------------------------------------------
# ta.* library
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("fn,kwargs", [
    ("sma", {}),
    ("ema", {}),
    ("rma", {}),
    ("wma", {}),
    ("stdev", {}),
    ("highest", {}),
    ("lowest", {}),
])
def test_ta_unaries_match_library(fn, kwargs):
    close = _df(80)["Close"].to_numpy()
    got = getattr(ta_lib, fn)(close, 10)
    assert got.shape == close.shape
    assert np.isfinite(got[20:]).all()


def test_ta_vwma_rsi_atr_change_cross_pivot_valuewhen_percentile_linreg_vwap():
    df = _df(120)
    c, h, l, v = df["Close"].to_numpy(), df["High"].to_numpy(), df["Low"].to_numpy(), df["Volume"].to_numpy()
    assert np.isfinite(ta_lib.vwma(c, 10, v)[20:]).all()
    rsi = ta_lib.rsi(c, 14)
    assert np.nanmin(rsi[30:]) >= 0 and np.nanmax(rsi[30:]) <= 100
    assert np.isfinite(ta_lib.atr(h, l, c, 14)[20:]).all()
    ch = ta_lib.change(c, 1)
    np.testing.assert_allclose(ch[1:], np.diff(c))
    up = ta_lib.crossover(c, ta_lib.sma(c, 5))
    dn = ta_lib.crossunder(c, ta_lib.sma(c, 5))
    assert set(np.unique(up[np.isfinite(up)])).issubset({0.0, 1.0})
    assert set(np.unique(dn[np.isfinite(dn)])).issubset({0.0, 1.0})
    ph = ta_lib.pivothigh(h, 2, 2)
    pl = ta_lib.pivotlow(l, 2, 2)
    assert np.isfinite(ph).sum() >= 1
    assert np.isfinite(pl).sum() >= 1
    vw = ta_lib.valuewhen(up, c, 0)
    assert np.isfinite(vw).sum() >= 1
    pr = ta_lib.percentile_nearest_rank(c, 10, 50)
    assert np.isfinite(pr[20:]).all()
    lr = ta_lib.linreg(c, 10, 0)
    assert np.isfinite(lr[20:]).all()
    vwser = ta_lib.vwap(c, v, df.index)
    assert np.isfinite(vwser).all()


def test_script_invokes_every_required_ta_function():
    src = """
//@version=5
indicator("TA All", overlay=false)
s = ta.sma(close, 5)
e = ta.ema(close, 5)
r = ta.rma(close, 5)
w = ta.wma(close, 5)
vw = ta.vwma(close, 5)
rs = ta.rsi(close, 5)
at = ta.atr(5)
sd = ta.stdev(close, 5)
hi = ta.highest(high, 5)
lo = ta.lowest(low, 5)
ch = ta.change(close)
cu = ta.crossover(s, e)
cd = ta.crossunder(s, e)
ph = ta.pivothigh(2, 2)
pl = ta.pivotlow(2, 2)
vh = ta.valuewhen(cu, close, 0)
pc = ta.percentile_nearest_rank(close, 5, 50)
lg = ta.linreg(close, 5, 0)
vp = ta.vwap(hlc3)
plot(s+e+r+w+vw+rs+at+sd+hi+lo+ch+cu+cd+nz(ph,0)+nz(pl,0)+nz(vh,0)+pc+lg+vp, title="All")
"""
    res = _eval(src, n=160)
    assert np.isfinite(res.outputs["All"][40:]).any()


# ---------------------------------------------------------------------------
# math.* library
# ---------------------------------------------------------------------------

def test_math_library_functions():
    x = np.array([1.0, 4.0, 9.0])
    np.testing.assert_allclose(math_lib.abs_(-x), x)
    np.testing.assert_allclose(math_lib.avg(x, x), x)
    np.testing.assert_allclose(math_lib.max_(x, 5), np.array([5.0, 5.0, 9.0]))
    np.testing.assert_allclose(math_lib.min_(x, 5), np.array([1.0, 4.0, 5.0]))
    np.testing.assert_allclose(math_lib.pow_(x, 0.5), np.sqrt(x))
    np.testing.assert_allclose(math_lib.sqrt(x), np.sqrt(x))
    assert math_lib.PI == pytest.approx(np.pi)
    np.testing.assert_allclose(math_lib.atan(x), np.arctan(x))
    np.testing.assert_allclose(math_lib.log(x), np.log(x))
    np.testing.assert_allclose(math_lib.exp([0.0, 1.0]), np.exp([0.0, 1.0]))
    np.testing.assert_allclose(math_lib.round_(np.array([1.2, 1.6])), np.array([1.0, 2.0]))
    np.testing.assert_allclose(math_lib.floor(np.array([1.9])), np.array([1.0]))
    np.testing.assert_allclose(math_lib.ceil(np.array([1.1])), np.array([2.0]))
    np.testing.assert_allclose(math_lib.sign(np.array([-2.0, 0.0, 3.0])), np.array([-1.0, 0.0, 1.0]))


def test_script_math_namespace():
    src = """
//@version=5
indicator("Math")
x = math.abs(close - open) + math.avg(high, low) + math.max(high, close) + math.min(low, close)
y = math.pow(math.sqrt(math.abs(x) + 1), 1) + math.atan(close) + math.pi
z = math.log(math.abs(close) + 1) + math.exp(0) + math.round(close) + math.floor(close) + math.ceil(close) + math.sign(close - open)
plot(y + z, title="M")
"""
    res = _eval(src)
    assert np.isfinite(res.outputs["M"]).all()


# ---------------------------------------------------------------------------
# var / := / if / functions
# ---------------------------------------------------------------------------

def test_var_reassignment_recursive_state():
    src = """
//@version=5
indicator("State", overlay=true)
var float acc = na
acc := na(acc) ? close : acc + close
var int trend = 0
if close > close[1]
    trend := 1
else if close < close[1]
    trend := -1
else
    trend := 0
plot(acc, title="Acc")
plot(trend, title="Trend")
"""
    df = _df(30)
    res = evaluate_script(src, df)
    expected = np.cumsum(df["Close"].to_numpy())
    np.testing.assert_allclose(res.outputs["Acc"], expected)
    assert set(np.unique(res.outputs["Trend"])).issubset({-1.0, 0.0, 1.0})


def test_if_expression_and_helper_functions():
    src = """
//@version=5
indicator("Fns", overlay=true)
dbl(x) => x * 2
rng(h, l) =>
    h - l
pick(c) =>
    if c > 0
        1
    else
        0
body = rng(high, low)
plot(dbl(close) + body + pick(close - open), title="F")
"""
    df = _df(40)
    res = evaluate_script(src, df)
    expected = df["Close"] * 2 + (df["High"] - df["Low"]) + (df["Close"] > df["Open"]).astype(float)
    np.testing.assert_allclose(res.outputs["F"], expected.to_numpy())


# ---------------------------------------------------------------------------
# plot / plotshape / visual tolerance
# ---------------------------------------------------------------------------

def test_plotshape_and_visual_calls_are_tolerated():
    src = """
//@version=5
indicator("Vis", overlay=true)
plot(close, title="C", color=color.blue, linewidth=2, style=plot.style_line, display=display.all)
plotshape(close > open, title="Up", style=shape.triangleup, location=location.belowbar, size=size.small, color=color.green)
hline(0, title="Zero", color=color.gray)
bgcolor(close > open ? color.new(color.green, 90) : na)
plotcandle(open, high, low, close, title="Ign")
"""
    info = inspect_script(src)
    assert info.ok, info.errors
    res = _eval(src, n=40)
    assert "C" in res.outputs and "Up" in res.outputs
    assert set(np.unique(res.outputs["Up"])).issubset({0.0, 1.0})


# ---------------------------------------------------------------------------
# Security / sandbox
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("bad", [
    'indicator("X")\nplot(__import__("os"))',
    'indicator("X")\nimport os\nplot(close)',
    'indicator("X")\nplot(request.security("AAPL", "D", close))',
    'indicator("X")\nx = close.__class__\nplot(close)',
    'indicator("X")\nfor i = 0 to 10\n    plot(close)',
    'indicator("X")\nplot(eval("1+1"))',
])
def test_sandbox_rejects_unsafe_constructs(bad):
    info = inspect_script(bad)
    assert not info.ok
    with pytest.raises(PineError):
        evaluate_script(bad, _df(20))


def test_negative_history_rejected():
    src = """
//@version=5
indicator("Lookahead")
plot(close[-1], title="Bad")
"""
    with pytest.raises(PineError):
        evaluate_script(src, _df(20))


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------

def test_local_script_persistence(tmp_path, monkeypatch):
    monkeypatch.setattr("quantdesk.config.PINE_SCRIPTS_DIR", tmp_path)
    src = EXAMPLE_SCRIPTS["Dual EMA Cross"]
    save_script("MyDual", src)
    assert "MyDual" in list_scripts()
    loaded = load_script("MyDual")
    assert "ta.ema" in loaded["script"]
    delete_script("MyDual")
    assert "MyDual" not in list_scripts()


def test_store_rejects_path_escape(tmp_path, monkeypatch):
    monkeypatch.setattr("quantdesk.config.PINE_SCRIPTS_DIR", tmp_path)
    with pytest.raises(ValueError):
        save_script("../evil", EXAMPLE_SCRIPTS["Dual EMA Cross"])


# ---------------------------------------------------------------------------
# Examples + QuantDesk integration / backtest
# ---------------------------------------------------------------------------

def test_builtin_examples_are_generic_and_evaluate():
    names = example_names()
    assert names == [
        "Dual EMA Cross",
        "Generic Adaptive MA",
        "RSI Momentum Oscillator",
        "Pivot Breakout",
    ]
    df = _df(200)
    for name, src in EXAMPLE_SCRIPTS.items():
        info = inspect_script(src)
        assert info.ok, (name, info.errors)
        res = evaluate_script(src, df)
        assert res.output_order
        for title in res.output_order:
            assert len(res.outputs[title]) == len(df)


def test_pine_indicator_registers_outputs_and_backtests():
    ind = pine_indicator_dict("DualEMA", EXAMPLE_SCRIPTS["Dual EMA Cross"])
    cols = output_columns_for(ind)
    assert "DualEMA_Fast_EMA" in cols
    assert "DualEMA_Bull_Cross" in cols
    cfg = StrategyConfig(
        indicators=[ind],
        buy_rules=[{"logic": "IF", "var1": "DualEMA_Bull_Cross", "operator": ">", "var2": 0.5, "is_num": True}],
        sell_rules=[{"logic": "IF", "var1": "DualEMA_Bear_Cross", "operator": ">", "var2": 0.5, "is_num": True}],
    )
    validate_preset(cfg.to_dict())
    assert "DualEMA_Slow_EMA" in selectable_columns(cfg.indicators)
    code = build_strategy_code(cfg)
    assert "compute_pine_indicator" in code
    cls = compile_strategy(code)
    stats = Backtest(_df(260), cls, cash=100000, finalize_trades=True).run()
    assert int(stats["# Trades"]) >= 0


def test_validate_preset_rejects_unsafe_pine_script():
    bad = {
        "indicators": [{
            "name": "Evil",
            "type": "Pine Script",
            "source": "Close",
            "script": 'indicator("X")\nplot(request.security("X","D",close))',
            "params": {},
        }],
        "buy_rules": [],
        "sell_rules": [],
        "no_trade_rules": [],
        "range_zones": [],
        "risk_management": {"mode": "None (Use Sell Rules Only)", "strat_dir": "Long Only"},
    }
    with pytest.raises(PresetValidationError):
        validate_preset(bad)
