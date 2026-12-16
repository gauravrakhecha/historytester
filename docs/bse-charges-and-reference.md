# BSE charges and index reference tables

SENSEX and BANKEX options and futures are no longer priced on the NSE rows. Lot size, expiry weekday and strike step for NIFTY, BANKNIFTY, FINNIFTY, SENSEX and BANKEX live in one module next to the charges code.

## Charges

`Futures` and `Options` are unchanged NSE rows. Two segments were added to both existing schedules:

| Segment | What it prices | Exchange charge |
|---|---|---|
| `BSE Futures` | SENSEX and BANKEX futures | nil |
| `BSE Options` | SENSEX and BANKEX options, on premium | 0.000325 (₹3,250 per crore) |

STT, stamp duty, SEBI and GST on those rows are the same numbers already on the NSE futures or options row of that schedule. Brokerage is the same Zerodha and Upstox preset already used for NSE futures and options (Zerodha futures min(₹20, 0.03%), options ₹20; Upstox futures min(₹20, 0.05%), options ₹20). Those brokerage figures were not re-read against a BSE-specific broker page for this change.

`compute_trade_charges("SENSEX", ...)` and `"BANKEX"` select `BSE Options`. `"SENSEX Futures"` and `"BANKEX Futures"` select `BSE Futures`. The settings grid lists the new segments because it already edits every entry of `india.SEGMENTS`.

The exchange figures were read from BSE notice 20240927-37 (27 Sep 2024, effective 1 Oct 2024): SENSEX options and BANKEX options ₹3,250 per crore of premium turnover, all expiries; index futures nil. The same notice leaves SENSEX 50 options and stock options at ₹500 per crore. Those contracts are not a separate segment.

A round trip of 75 units, premium buy 120 / sell 150, Zerodha, is ₹66.50977 on 2025-06-02 and ₹72.13477 on 2026-05-04. The NSE option row for the same inputs stays ₹67.2337885 and ₹72.8587885. The NSE regression totals in `tests/test_charges_in_equity.py` (including options ₹65.1072062 and futures ₹932.852911 on 2026-04-01) are unchanged. Schedule ids stay `pre-2026-04-01` and `2026-04-01`.

### Earlier BSE slabs, seeded as an editable overlay

OpenAlgo Python SDK 2.4.1 (`openalgo.backtest` cost schedules) has more BSE exchange history than the two STT schedules. Those figures are now `bse_option_schedules` on the charge config (Settings, and `india.bse_option_schedule_for`). They replace only the BSE Futures and BSE Options exchange charge on the dates they cover. They are not extra entries in `schedules`, so `schedules[0]` stays `pre-2026-04-01`, `schedules[1]` stays `2026-04-01`, and `schedule_for` on 2026-03-31 and 2026-04-01 is unchanged. NSE rows are not copied onto the overlay, so an NSE round trip on a date inside a BSE window still uses the STT schedule already in force.

The notices below were not re-read for this change. The figures are OpenAlgo's, and they are **unverified** here. Edit or delete the rows in Settings; an empty list turns the overlay off and every date uses the BSE exchange rate on the STT schedule.

| OpenAlgo schedule | BSE index futures exchange | SENSEX/BANKEX options exchange |
|---|---|---|
| IN-2020-07-01 through IN-2022-05-01 | 0 | 0 |
| IN-2022-05-02 through IN-2023-10-31 | 0 | 0.00005 (₹500 / crore) |
| IN-2023-11-01 through IN-2024-05-12 | 0 | flat 0.00005; nearest-expiry SENSEX slabs 0.00005 then 0.000375 |
| IN-2024-05-13 through IN-2024-09-30 | 0 | 0.000495 (₹4,950 / crore) |
| IN-2024-10-01 onward | 0 | 0.000325 (₹3,250 / crore) |

OpenAlgo's note on IN-2023-11-01 says BSE notice 20231020-46 charged nearest-expiry SENSEX options by monthly premium slabs (₹500 per crore up to ₹3 crore a month, then ₹3,750) and left other SENSEX expiries and BANKEX options at ₹500 per crore, and that the ₹3,750 row overcharges the other expiries. Notice 20240927-37 cites 20231020-46 and 20240430-42 and replaces the SENSEX and BANKEX option fee from 2024-10-01.

The flat `options_exch` is what a trade pays when `nearest_expiry` is left false. On `bse-opt-2023-11-01` that flat rate is ₹500 per crore, which is also the rate OpenAlgo records for other SENSEX expiries and for BANKEX. Pass `monthly_turnover` and `nearest_expiry=True` to select the slab (₹500 per crore up to ₹3 crore of monthly premium, then ₹3,750). Dates before 2020-07-01 are not covered by the overlay, so they still use the main schedule's ₹3,250 rate: the open `pre-2026-04-01` schedule has no earlier end, and giving it one would have been a second schedule with the same effective-from.

From 2024-10-01 the overlay has ended. SENSEX and BANKEX options use the ₹3,250 rate on the STT schedule. The NSE reference totals, including options ₹65.1072062 and futures ₹932.852911 on 2026-04-01, are unchanged.

A saved `india_charges_json` document that predates the BSE segments keeps its NSE edits; the missing BSE rows are filled from these seeds on load. A document with no `bse_option_schedules` key receives this overlay on load. Saving an empty list keeps the overlay off.

## Reference tables

Import `quantdesk.costs.reference`.

| Function | In | Out |
|---|---|---|
| `lot_size(symbol, on, expiry=None)` | symbol; trade date `on`; optional contract expiry | lot size in units (`int`) |
| `expiry_weekday(symbol, on, series="weekly")` | symbol; a date in the rule period; `"weekly"` or `"monthly"` | `"Monday"` … `"Friday"`, or `None` when that series is not listed |
| `strike_step(symbol, on)` | symbol; trade date | near-the-money strike interval in index points (`int`) |
| `reference_source(table, symbol, on, expiry=None, series="weekly")` | `table` is `"lot_size"`, `"expiry_weekday"` or `"strike_step"` | `value`, `source`, `status`, `openalgo_status`, `checked_against`, `note`, `symbol`, `exchange` |

`symbol` is `NIFTY`, `BANKNIFTY`, `FINNIFTY`, `SENSEX` or `BANKEX`. When `lot_size` is called without `expiry`, `on` is also the expiry, so the result is the lot of the contract that expires that day. Two expiries can have different lots on one trade date. Pass `expiry` to choose. Expiry weekdays are not shifted when the weekday is a trading holiday.

`status` is `"verified"` only where this change read a circular or notice that covers that lookup. Otherwise it is `"unverified"`. `source` and `openalgo_status` are what OpenAlgo Python SDK 2.4.1 recorded. `openalgo_status` can be `"verified"` while `status` is `"unverified"`.

The rows are adapted from the MIT-licensed OpenAlgo Python SDK 2.4.1 tables `openalgo.backtest.reference.data` (`lot_sizes.csv`, `expiry_rules.csv`, `strike_steps.csv`). Copyright (c) 2024-2026 Rajandran R. The MIT permission notice is in the module docstring. QuantDesk stays AGPL-3.0-or-later.

### Lookups checked against a circular

- NIFTY lot 50 on the expiry of 2024-04-25, and lot 25 on 2024-05-02 and 2024-05-30. NSE/FAOP/61415 (2 Apr 2024): the April 2024 monthly expiry is not revised; from the trade date 26 Apr 2024 the lot is 25; the first revised weekly expiry is 2 May 2024 and the first revised monthly expiry is 30 May 2024. The same circular keeps FINNIFTY weekly expiries up to 23 Jul 2024 at lot 40, puts the first revised FINNIFTY monthly expiry on 30 Jul 2024, and puts weekly expiries from 6 Aug 2024 at lot 25.
- NIFTY weekly and monthly expiries from 17 Jun 2025 through 31 Aug 2025 are Thursday, and from 1 Sep 2025 are Tuesday. NSE/FAOP/68589 (17 Jun 2025) and NSE/FAOP/68685 (23 Jun 2025). The same NSE circular moves BANKNIFTY and FINNIFTY monthly expiries on or after 1 Sep 2025 to the last Tuesday. It does not restore a BANKNIFTY weekly series. Thursday NIFTY expiries before 17 Jun 2025 are the same table row but were not treated as re-checked.
- SENSEX weekly expiries from 23 Jun 2025 through 31 Aug 2025 stay Tuesday, and from 1 Sep 2025 are Thursday (the 2 Sep 2025 weekly was revised to 4 Sep 2025). SENSEX and BANKEX monthly expiries from September 2025 are the last Thursday (30 Sep 2025 revised to 25 Sep 2025 for BANKEX). BSE notice 20250623-59 (23 Jun 2025).

### Not re-read, so unverified here

Every other lot, weekday and strike row. The OpenAlgo source string is on the row, via `reference_source(...)["source"]`. In particular:

- SENSEX lot 10 on the 2025-01-03 expiry and 20 on 2025-01-07. OpenAlgo cites BSE notices 20230327-65 and 20241021-13. Those notices were not opened for this change.
- SENSEX contracts expiring from January 2027 at lot 25. OpenAlgo's own note says BSE notice 20260930-58 could not be read and cites BSE F&O bhavcopies of 2026-10-30 and 2026-11-11. Those were not re-read. OpenAlgo still marks that row verified. This module marks the lookup unverified.
- FINNIFTY near strike step 100 through 2022-10-18 and 50 from 2022-10-19. OpenAlgo cites NSE/FAOP/53728 (16 Sep 2022) and marks it verified. That circular was not opened here.
- SENSEX and BANKEX strike step 100. OpenAlgo marks dates before 2026-11-12 unverified ("no dated BSE document … was read") and 2026-11-12 onward verified from the BSE contract specifications page read that day. This change did not re-read that page, so both lookups are unverified here. The value seeded from OpenAlgo is 100.
- NIFTY's Thursday expiry before 2025, SENSEX Friday expiries through 2025-01-03, and the Tuesday SENSEX expiries of January 2025. The June 2025 notices describe the expiry day then in force; they were not used to verify 2019–2024.
