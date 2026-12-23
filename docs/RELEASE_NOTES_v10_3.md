# QuantDesk v10.3.0 release notes

Notes for package **10.3.0**. Paste this file into the GitHub Release body for tag `v10.3.0`. Creating that tag and publishing the Release are a separate step.

User guide: [WALKTHROUGH.md](WALKTHROUGH.md). Previous release: [RELEASE_NOTES_v10_2.md](RELEASE_NOTES_v10_2.md). Full history: [../CHANGELOG.md](../CHANGELOG.md).

Shipped from pull request [#17](https://github.com/gauravrakhecha/historytester/pull/17).

## Summary

v10.3.0 adds an ISIN-keyed DuckDB + Parquet Data Lake and a Multi-Symbol Portfolio Backtester. The sidebar now has **19** pages. Charges, options premiums, the robustness panel, the Pine Script engine, the OpenAlgo gateway, and order routing are the same as 10.2.0.

## Added

- **Data Lake** sidebar page. Ingest local QuantDesk Parquet/CSV, NSE/BSE Bhavcopy CSVs, or files already downloaded through the Upstox/OpenAlgo adapters. Inspect coverage and session gaps, manage corporate actions and symbol aliases, define named universes, and run DuckDB cross-sectional scans.
- ISIN as the instrument key. Ticker symbols are aliases, so a rename such as ZOMATO → ETERNAL and a dual NSE/BSE listing map to one security. Listing and delisting dates are stored. Delisted names stay in the lake so historical backtests can avoid survivorship bias.
- Partitioned Parquet bars under gitignored `datalake/` (`exchange/timeframe/year`), queried through DuckDB. Override the lake root with `QUANTDESK_DATALAKE_DIR`.
- Corporate-action table for splits, bonuses, dividends, and mergers/demergers. Queries can return raw or backward-adjusted OHLCV. Split and bonus math matches the existing QuantDesk corporate-action engine.
- Incremental upsert on `(isin, exchange, timeframe, timestamp)`. Re-ingesting the same file does not duplicate bars.
- Named universes, including NIFTY 50 / NIFTY BANK seeds from the config symbol lists, with optional point-in-time effective dates.
- **Portfolio Backtester** sidebar page. Shared portfolio cash, max concurrent positions, equal-weight / fixed ₹ per slot / ATR sizing, daily / weekly / monthly / signal rebalance, and sector exposure caps.
- Ranking models (momentum, RSI, moving-average trend, RSI+momentum) plus compiled Strategy Builder signals and Pine Script scores.
- Indian-market execution filters: skip buys on an upper-circuit lock, skip sells on a lower-circuit lock, cap fill quantity at a configurable share of bar volume, and optionally drop illiquid bars by minimum daily turnover. Fills use the existing India brokerage, STT, stamp duty, GST, and slippage cost model.
- Portfolio analytics: equity and drawdown chart, CAGR, Sharpe, Sortino, Calmar, win rate, turnover, average exposure, monthly returns, per-symbol and per-sector P&L, and a downloadable trade ledger CSV.
- File fallback: the portfolio engine can run from a multi-file Parquet/CSV selection when a lake universe is not used.

## Upgrade notes

- Python requirement remains `>=3.11`. New runtime dependency: `duckdb>=1.1`.
- Existing single-instrument backtests, Pine scripts, and downloaded Parquet/CSV files keep working. The lake is an additional store; ingest copies local files into `datalake/`.
- Lake files, `datalake/lake.duckdb`, and downloaded datasets stay gitignored. Do not commit them.

## Known notes

- Placeholder ISINs (`LOCAL:EXCHANGE:SYMBOL`) are used only when a source file has a ticker and no ISIN. Attach the real ISIN on the Data Lake page when you have it.
- Circuit detection treats a bar as locked when open, high, low, and close are equal, or when the close-to-previous-close move meets the configured percent. Exchange circuit bands themselves are not downloaded.
- Portfolio ranking uses the current bar's close. That is a research convention, not a live fill model.
- The BSE overlay, reference-table verification, holiday expiry shift, and the other 10.0.0 / 10.1.0 / 10.2.0 caveats still apply.
- Data-backed tests skip unless `QUANTDESK_TEST_CSV` is set.
- Regression coverage for this release is `tests/test_data_lake.py` and `tests/test_portfolio_backtest.py`. `python -m pytest tests/` on 2026-12-23 (Python 3.12.3) reported 357 passed, 67 skipped, 0 failed. `python tests/verify_app.py` rendered all 19 pages.

## Not in this branch

No git tag and no GitHub Release. No change was made to order routing.
