# Trading rules in Settings

Lot size, expiry weekday, strike step, tick size, freeze quantity, session times, square-off, and the NSE/BSE charge mapping are edited in Settings. So are the option, optimiser, walk-forward, quality, ML, and paper/live limits. Nothing here changes a broker token, a host URL, or places an order.

The seed for lot size, expiry weekday and strike step is `quantdesk.costs.reference`, adapted from the OpenAlgo Python SDK 2.4.1 tables (`lot_sizes.csv`, `expiry_rules.csv`, `strike_steps.csv`). That package is MIT licensed, Copyright (c) 2024-2026 Rajandran R. The permission notice is in the module docstring. QuantDesk stays AGPL-3.0-or-later.

## What is configurable

| Where | What |
|---|---|
| Settings → backtest defaults | Flat commission fraction, slippage fraction, margin, capital, plot and data folders. Already stored as settings rows. |
| Settings → India charges | Dated statutory schedules and broker presets, per segment, including an optional exchange-slab list on a segment. |
| Settings → BSE option exchange history | Dated BSE futures and options exchange rates before 1 Oct 2024, including the nearest-expiry SENSEX monthly slabs. NSE rows are not on these records. |
| Settings → instrument reference | One row per underlying, exchange and segment (futures and options), with effective-from and effective-to. Fields: lot size, weekly and monthly expiry weekday, strike step, tick size, freeze quantity, session open/close, square-off, charge segment, verified, source, notes. Expiry-from and expiry-to are the contract window a lot applies to. Add MIDCPNIFTY, or a new row when a rule changes. |
| Settings → trading rules | Global square-off (default 15:15), session open/close, daily bar close, closing-auction end, option min-days, default strike, strike steps listed in the form, expiry series, option slippage in points, option position cap, time stop, optimiser trials, walk-forward trials/windows/OOS fraction, Kelly warmup, equity deploy fraction, quality warn/block, ML sample floor/holdout/FDR, live daily loss, max trades, max positions, cooldown, premium folder, extra holidays, robustness thresholds. |

Empty stored JSON means the defaults. Restore is per section. Export JSON covers all four parts. Export CSV covers the instrument table, the statutory rate grid, and the BSE history. Import of the JSON drops API keys, tokens, passwords and broker host URLs and does not delete ones already stored.

Engines read the settings layer:

- Index backtest: `settings_repo.backtest_params` for capital and the slippage fraction, `costs.india` for the dated charges, and the quality block threshold from trading rules. Optimiser trial count comes from trading rules when the caller omits it.
- Options-premium backtest: lot, expiry weekday, strike step, square-off and charge segment from the instrument rows; min-days, strike, slippage and position cap from trading rules when the form is using defaults.
- Walk-forward: the same option lookups, and the purge flat time from the instrument square-off (global rule when the table has none). Trial count from trading rules when omitted.
- Optimiser: `optimizer.default_n_trials`.
- Paper and live: `trading_rules.live_risk_defaults`, which `LiveRiskConfig` and `signal_runner` use when a limit is not passed on the command line. Orders still go through the existing OpenAlgo adapter.
- Robustness: `trading_rules.robustness_thresholds`. The panel passes or fails min OOS retention, max drawdown, min trades, min Sharpe, and plateau score against those saved values.

A saved instrument table replaces the embedded seed for lot, expiry, strike, and square-off lookups. QuantDesk `status` stays the date-specific circular check in `reference.py`. The Settings checkbox **QuantDesk verified** is a separate attestation. **OpenAlgo status** is stored on the row and is not copied into QuantDesk `status`.

## Left in code, and why

- **The charge formula.** What GST is applied to, the even split of one-sided STT and stamp across the two legs, and the 2.5% cash-brokerage ceiling. The rates are settings. The formula stays in code so a Settings typo cannot drop GST or SEBI from the base.
- **The embedded OpenAlgo seed** in `quantdesk/costs/reference.py`. It is the default the Settings table is copied from. The MIT notice has to travel with those rows.
- **Date-specific verification text** in `reference._verification`. It records which circular this project re-read. It is not a trading rule.
- **The published NSE holiday file** `quantdesk/data/nse_holidays.csv`. Settings can add extra holidays. It cannot delete a published one, so a bad edit cannot hide a gap from the data-quality check.
- **ATM/ITM/OTM sign convention and half-up strike rounding.** The default strike and how many steps the form lists are settings. The rounding rule is the convention the selector uses.
- **No holiday shift of the expiry weekday.** A weekday expiry is not moved when that day is a trading holiday. That is a stated limitation of the reference tables.
- **Per-strategy entry window** (the strategy builder's 09:30–14:45 filter). Each strategy already stores its own window.
- **Equity intraday square-off** flattens on the last bar of the loaded session, because that bar is the session in the compiled strategy. The 15:15 flat is the options rule and is a setting.
- **Kelly maths and the other position-sizing formulas.** The warmup trade count and the fraction of equity deployed are settings.
- **Data-quality penalty weights** (how many points a hole or a bad bar costs). The warn and block cutoffs are settings. The weights are the scoring model.
- **Walk-forward efficiency** (out-of-sample return divided by in-sample return) and the rule that the purge is the longer of the time stop and the flat. The flat time and the default window count are settings.
- **Broker credentials, host URLs, and order routing.** Not part of this screen. Live orders stay on the existing OpenAlgo adapter.
- **The robustness panel and the paper/live runner** read `robustness_thresholds` and `live_risk_defaults`. Orders stay on the existing OpenAlgo adapter.
