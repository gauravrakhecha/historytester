"""Generic built-in Pine example scripts. No private or proprietary studies."""
from __future__ import annotations

from typing import Dict

EXAMPLE_SCRIPTS: Dict[str, str] = {
    "Dual EMA Cross": '''//@version=5
indicator("Dual EMA Cross", shorttitle="EMA X", overlay=true)
fast_len = input.int(9, title="Fast Length", minval=1)
slow_len = input.int(21, title="Slow Length", minval=1)
src = input.source(close, title="Source")
fast = ta.ema(src, fast_len)
slow = ta.ema(src, slow_len)
plot(fast, title="Fast EMA", color=color.teal, linewidth=2)
plot(slow, title="Slow EMA", color=color.orange, linewidth=2)
plotshape(ta.crossover(fast, slow), title="Bull Cross", style=shape.triangleup, location=location.belowbar, color=color.green)
plotshape(ta.crossunder(fast, slow), title="Bear Cross", style=shape.triangledown, location=location.abovebar, color=color.red)
''',
    "Generic Adaptive MA": '''//@version=5
indicator("Generic Adaptive MA", shorttitle="GAMA", overlay=true)
length = input.int(10, title="Length", minval=1)
fast_len = input.int(2, title="Fast Length", minval=1)
slow_len = input.int(30, title="Slow Length", minval=1)
src = input.source(close, title="Source")
direction = math.abs(src - src[length])
volatility = ta.stdev(src, length) * math.sqrt(length)
er = volatility == 0 ? 0.0 : direction / volatility
fast_sc = 2.0 / (fast_len + 1)
slow_sc = 2.0 / (slow_len + 1)
sc = math.pow(er * (fast_sc - slow_sc) + slow_sc, 2)
var float ama = na
ama := na(ama) ? src : ama + sc * (src - ama)
plot(ama, title="Adaptive MA", color=color.blue, linewidth=2)
''',
    "RSI Momentum Oscillator": '''//@version=5
indicator("RSI Momentum Oscillator", shorttitle="RSI Mom", overlay=false)
length = input.int(14, title="RSI Length", minval=1)
overbought = input.float(70.0, title="Overbought", minval=50.0, maxval=90.0)
oversold = input.float(30.0, title="Oversold", minval=10.0, maxval=50.0)
r = ta.rsi(close, length)
plot(r, title="RSI", color=color.purple, linewidth=2)
hline(70, title="OB", color=color.red)
hline(30, title="OS", color=color.green)
plotshape(ta.crossover(r, oversold), title="Oversold Cross")
plotshape(ta.crossunder(r, overbought), title="Overbought Cross")
''',
    "Pivot Breakout": '''//@version=5
indicator("Pivot Breakout", shorttitle="Pivot BO", overlay=true)
left_bars = input.int(5, title="Left Bars", minval=1)
right_bars = input.int(5, title="Right Bars", minval=1)
ph = ta.pivothigh(high, left_bars, right_bars)
pl = ta.pivotlow(low, left_bars, right_bars)
var float last_ph = na
var float last_pl = na
if not na(ph)
    last_ph := ph
if not na(pl)
    last_pl := pl
plot(last_ph, title="Pivot High", color=color.red)
plot(last_pl, title="Pivot Low", color=color.green)
plotshape(close > last_ph, title="Breakout Up")
plotshape(close < last_pl, title="Breakdown Down")
''',
}


def example_names() -> list[str]:
    return list(EXAMPLE_SCRIPTS.keys())


def get_example(name: str) -> str:
    if name not in EXAMPLE_SCRIPTS:
        raise KeyError(f"Unknown example script {name!r}")
    return EXAMPLE_SCRIPTS[name]
