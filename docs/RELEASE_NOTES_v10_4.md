# QuantDesk v10.4.0 release notes

Notes for package **10.4.0**. Paste this file into the GitHub Release body for tag `v10.4.0`. Creating that tag and publishing the Release are a separate step.

User guide: [WALKTHROUGH.md](WALKTHROUGH.md). Previous release: [RELEASE_NOTES_v10_3.md](RELEASE_NOTES_v10_3.md). Full history: [../CHANGELOG.md](../CHANGELOG.md).

Shipped from pull request [#18](https://github.com/gauravrakhecha/historytester/pull/18) (`e9e6ced`).

## Summary

v10.4.0 adds a Research Lab (Market DNA and Flash-Trend Vector Pattern Store) and an Underlying-Driven Index F&O Backtester. The sidebar now has **21** pages. Charges, options premiums, the robustness panel, the Pine Script engine, the OpenAlgo gateway, the ISIN-keyed data lake, the portfolio backtester, and order routing are the same as 10.3.0.

## Added

- **Research Lab** sidebar page. Market DNA profiles Hurst exponent, variance ratio, lag autocorrelation, volatility clustering / ATR compression, intraday time-of-day edge, and return skew/kurtosis.
- Cost-hurdle strategy recommendations. After a transaction-cost hurdle the lab recommends Breakout / Trend-Following / Adaptive MA, Mean-Reversion / RSI / VWAP Fade, or Vol-Compression Squeeze.
- Event forensics for flash trends, volatility-expansion breakouts, gap-and-go, and exhaustion reversals.
- Zero-lookahead pre-event feature vectors. Snapshots use bars strictly before the fire (ATR/Bollinger compression, volume surge/dry-up, EMA/KAMA slopes, RSI/momentum, VWAP/pivot distance, candle geometry, HTF trend).
- Flash-Trend Vector Pattern Store. Labelled vectors, params, regime/scenario tags, and forward outcomes persist in DuckDB tables `pattern_runs` and `pattern_vectors` under gitignored `datalake/`.
- Cosine or Euclidean analog scanner over stored vectors, with empirical forward-return distributions.
- Regime slices and slippage/gap stress tests on stored patterns.
- Promotion gates: purged/embargoed walk-forward, Deflated Sharpe, and Benjamini–Hochberg FDR (BH-FDR).
- **Underlying F&O Backtester** sidebar page. Signals and SL / TGT / trailing SL are evaluated directly on the underlying index in points, percent, or ATR.
- Optional dual-mode derivative hard stop or time exit, in addition to the underlying risk rules.
- Execution uses real expired option candles (ATM/ITM/OTM + expiry) or real futures candles aligned to the underlying timestamps. Missing contracts are skipped with an explicit warning. Modelled, synthetic, or Black-Scholes premiums are rejected.
- Full India F&O lots, brokerage, STT, stamp duty, GST, and slippage. The ledger records underlying and derivative entry/exit prices and P&L.

## Upgrade notes

- Python requirement remains `>=3.11`. No new runtime dependency versus 10.3.0.
- Existing lake ingest, portfolio backtests, single-instrument backtests, Pine scripts, and downloaded Parquet/CSV files keep working.
- Pattern-store tables live in the lake catalog under gitignored `datalake/`. Do not commit lake files or downloaded datasets.

## Known notes

- DNA metrics need enough bars. Short series return NaN for Hurst and related statistics rather than a guessed regime.
- Analog search ranks stored vectors. It does not invent a trade unless a later promotion gate passes.
- Underlying F&O fills require real contract candles. A missing option or futures bar skips that trade; the engine does not substitute a modelled premium.
- The BSE overlay, reference-table verification, holiday expiry shift, and the other 10.0.0 / 10.1.0 / 10.2.0 / 10.3.0 caveats still apply.
- Data-backed tests skip unless `QUANTDESK_TEST_CSV` is set.
- Regression coverage for this release is `tests/test_market_dna.py`, `tests/test_pattern_store.py`, and `tests/test_underlying_fo.py`. `python -m pytest tests/` on 2026-12-24 (Python 3.12.3) reported 378 passed, 67 skipped, 0 failed. `python tests/verify_app.py` rendered all 21 pages.

## Not in this branch

No git tag and no GitHub Release. No change was made to order routing.
