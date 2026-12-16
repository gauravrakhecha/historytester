# Options premium backtests

Signals stay on the index or the futures. Fills are the open of an expired option contract. The module is `quantdesk.backtest.options_premium`. Premiums live in `quantdesk.data.option_premiums` as Parquet. Lot size, expiry weekday and strike step come from `quantdesk.costs.reference`. Charges come from `quantdesk.costs.india.compute_trade_charges`.

## What a run does

1. A signal is a time and a direction on the underlying. Direction `+1` buys the call. Direction `-1` buys the put.
2. The expiry is the nearest weekly date with at least `min_days` calendar days left. The weekday is `expiry_weekday(symbol, on, series="weekly")`. When that series is not listed the signal is skipped. A holiday does not move the weekday.
3. The strike is ATM, ITM±n or OTM±n, in steps of `strike_step(symbol, on)` on the fill date. ATM rounds a half-step up. For a call, ITM is below ATM and OTM is above. A put is the mirror.
4. The fill is the option open on the next underlying bar after the signal. Pass `entry_on_next_bar=False` when the timestamp is already that bar, which is how a compiled strategy's entry time is used.
5. The position is flat by 15:15. A bar timestamped at 15:15 or later is not traded. Earlier exits are a time stop (that bar's close), a target percent, a stop percent, a trailing percent off the prior high, or the strategy's exit signal (that bar's option open). The first of those wins. On one bar, a gap through the stop or target is first, then the signal at the open, then an intrabar stop or trail, then an intrabar target, then the time stop at the close.
6. Slippage is points per side, added to the buy and taken off the sell. Quantity is `lot_size(symbol, on, expiry=expiry)`.
7. `SENSEX` and `BANKEX` are handed to `compute_trade_charges` as those names, which selects BSE Options. NIFTY, BANKNIFTY and FINNIFTY use the NSE `Options` row. One position is the default. `max_positions` allows overlaps.

Paths are built once per premium file. Each exit spec then scans the same NumPy arrays, so a grid does not re-read Parquet.

## Public names

| Name | Role |
|---|---|
| `charges_segment(symbol)` | `SENSEX` / `BANKEX`, or `Options` for the NSE indexes |
| `select_expiry(expiries, on, min_days, symbol=None)` | Nearest weekly with `min_days` left |
| `select_strike(spot, side, offset, step)` | ATM / ITM±n / OTM±n |
| `parse_strike_offset(offset)` | `("ATM"\|"ITM"\|"OTM", n)` |
| `make_signals(times, directions, exit_times=None)` | Signal frame |
| `signals_from_strategy(code, underlying)` | Entry and exit times from a compiled strategy |
| `build_premium_paths(...)` | Option OHLC paths for those signals |
| `resolve_exits(paths, spec)` | Vectorised exit bar, price and reason |
| `simulate_paths(...)` | Lots, slippage, charges, position cap, equity, metrics |
| `evaluate_exit_grid(...)` | Several `ExitSpec`s on one path build |
| `run_options_backtest(...)` | Build paths and simulate one spec |
| `quantdesk.data.option_premiums.PremiumStore` | Read and write `SYMBOL/YYYY-MM-DD/{strike}CE.parquet` |
| `UpstoxExpiredSource(token)` | Expiries, option contract, historical candles via the existing Upstox helpers |
| `sync_premiums(store, ...)` | Write that download into the store. Same module as `PremiumStore` |

`normalize_options_config` and `exit_spec_from_config` are the dict the Strategy Builder stores and the Backtester reads.

## UI

- **Backtester.** Checkbox **Execute on options**. The compiled strategy is the signal. The premium folder is the fill. The index optimizer is not used on this path. **Compare an exit grid** scores several exits on one path build. **Walk-forward** is the same Backtester section: with Execute on options on, its Window type control (Anchored or Rolling) re-scores those exits on each in-sample slice and trades the frozen exit out of sample. The purge gap is the longer of the exit time stop (`time_bars`) and the session flat at 15:15 (the longest same-day index distance from the first bar to the last bar still before 15:15), measured in underlying bars, so no trade spans the split. **Sync Upstox expired premiums** runs only after a click, and only with the Upstox session already open on this machine. The token is not written into the page error text.
- **Strategy Builder.** The same fields, under **Execute on options**, saved on the session for the Backtester.

## Tests

`tests/test_options_premium.py` uses synthetic candles and a fake expired-contract source. It does not call Upstox.
