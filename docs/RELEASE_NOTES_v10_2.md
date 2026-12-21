# QuantDesk v10.2.0 release notes

Notes for package **10.2.0**. Paste this file into the GitHub Release body for tag `v10.2.0`. Creating that tag and publishing the Release are a separate step.

User guide: [WALKTHROUGH.md](WALKTHROUGH.md). Previous release: [RELEASE_NOTES_v10_1.md](RELEASE_NOTES_v10_1.md). Full history: [../CHANGELOG.md](../CHANGELOG.md).

Shipped from pull request [#16](https://github.com/gauravrakhecha/historytester/pull/16).

## Summary

v10.2.0 adds a Pine Script v5/v6-style Custom Indicator Engine and Editor. Users can write, validate, save, plot, backtest, and optimize custom indicators without writing Python. Scripts run through a sandboxed lexer, parser, and AST evaluator. QuantDesk never calls Python `eval()` or `exec()` on user script text. Charges, options premiums, the robustness panel, the OpenAlgo gateway, and order routing are the same as 10.1.0.

## Added

- **Pine Script Editor** sidebar page. Write or paste a multi-line script, validate it live with line-numbered errors, inspect detected inputs and output series, preview sample outputs, and save, load, or delete local scripts.
- Local script store under gitignored `pine_scripts/`. Private user scripts are not part of the repository.
- Generic built-in examples only: Dual EMA Cross, Generic Adaptive MA, RSI Momentum Oscillator, and Pivot Breakout.
- A `Pine Script` indicator type in Strategy Builder Pro Mode. The script, inputs, plot titles, and chart placement travel with strategy presets.
- Numeric Pine inputs as Strategy Builder controls, Optimizer parameters, and Chart Backtester quick tweaks.
- Plot and plotshape series as named columns for Strategy Builder rules, Plotter, Backtester, Optimizer, and Chart Backtester. `overlay=true` draws on the price chart. `overlay=false` uses a lower panel.

## Supported Pine subset

- Headers: `//@version=5` / `//@version=6`, `//` comments, and `indicator("Title", shorttitle="...", overlay=true/false)`.
- Inputs: `input.int`, `input.float`, `input.bool`, `input.string`, `input.source`, and plain `input(...)`, with positional or keyword arguments (`defval`, `title`, `minval`, `maxval`, `step`, `options`).
- Series and operators: `open`, `high`, `low`, `close`, `volume`, `hl2`, `hlc3`, `ohlc4`, `bar_index`, arithmetic, comparisons, `and` / `or` / `not`, ternary, history (`close[1]`), `na`, `na(x)`, and `nz(x, replacement=0.0)`.
- State and control flow: `=`, `var`, `:=`, `if / else if / else` as statements or expressions, and `=>` helper functions.
- `ta.*`: `ema`, `sma`, `rma`, `wma`, `vwma`, `rsi`, `atr`, `stdev`, `highest`, `lowest`, `change`, `crossover`, `crossunder`, `pivothigh`, `pivotlow`, `valuewhen`, `percentile_nearest_rank`, `linreg`, `vwap`.
- `math.*`: `abs`, `avg`, `max`, `min`, `pow`, `sqrt`, `atan`, `pi`, `log`, `exp`, `round`, `floor`, `ceil`, `sign`.
- Outputs: `plot` and `plotshape`. Visual-only styling and calls (`color.*`, `linewidth`, `style`, `location`, `size`, `display`, `hline`, `bgcolor`, `plotcandle`) are ignored.

## Safety

- User scripts are tokenized and parsed. They are not executed as Python.
- The parser rejects imports, `request.*`, loops, dunder access, and other sandbox escapes.
- Script length, token count, history depth, function call depth, and bar count are capped.
- Negative history offsets (lookahead) are rejected.
- Existing Custom Formula and generated-strategy AST checks are unchanged.

## Upgrade notes

- Python requirement remains `>=3.11`. No new dependency was added.
- Existing strategies, presets, and Custom Formula blocks keep loading. Pine Script is an additional indicator type.
- Saved Pine scripts live in `pine_scripts/` on the local machine. That folder is gitignored.

## Known notes

- This is a Pine-style subset for indicators. It is not a full TradingView Pine runtime. `strategy()`, `request.security()`, arrays, and drawing objects are not supported.
- The BSE overlay, reference-table verification, holiday expiry shift, and the other 10.0.0 / 10.1.0 caveats still apply.
- Data-backed tests skip unless `QUANTDESK_TEST_CSV` is set.
- Regression coverage for this release is `tests/test_pine_engine.py`. `python -m pytest tests/` on 2026-12-21 (Python 3.12.3) reported 336 passed, 67 skipped, 0 failed.

## Not in this branch

No git tag and no GitHub Release. No change was made to order routing.
