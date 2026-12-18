# QuantDesk v10.1.0 release notes

Notes for package **10.1.0**. Paste this file into the GitHub Release body for tag `v10.1.0`. Creating that tag and publishing the Release are a separate step.

User guide: [WALKTHROUGH.md](WALKTHROUGH.md). Previous release: [RELEASE_NOTES_v10.md](RELEASE_NOTES_v10.md). Full history: [../CHANGELOG.md](../CHANGELOG.md).

Shipped from pull requests [#13](https://github.com/gauravrakhecha/historytester/pull/13) and [#14](https://github.com/gauravrakhecha/historytester/pull/14).

## Summary

v10.1.0 loads the Upstox instrument universe the way OpenAlgo does (`complete.json.gz`, segment badges, a refresh button), keeps the Options Chain on underlyings that actually have contracts, and gives every saved backtest its own equity chart and an India tax CSV. OpenAlgo becomes a multi-broker historical-data gateway: live intervals, live symbol search, a one-click login link, and a live status line. Order routing is the same as 10.0.0.

## Added

- Public Upstox master contract from `https://assets.upstox.com/market-quote/instruments/exchange/complete.json.gz`, shared by the Upstox and OpenAlgo instrument lists. If that file is unavailable, the loader falls back to `NSE.json.gz`, `NSE_FO.json.gz`, `BSE.json.gz`, `MCX.json.gz`, and `NCD_FO.json.gz`.
- Cleanup on that file: drop `NSE_COM`, drop rows with a blank instrument key or symbol, dedupe on `instrument_key`, and label each row `SYMBOL [segment]` with the instrument name after an em dash when the name is present.
- A 24-hour disk cache under `.master_cache/` (schema 2). **Master Data Downloader** and **Data Hub & OpenAlgo** show the valid instrument count, last update, and source, and a **Refresh Master Contract** button that re-downloads the public file.
- Options Chain underlying list limited to names with CE/PE (or `OPT…`) contracts. The box opens on **NIFTY**, then **BANKNIFTY**, then **SENSEX**.
- Local Data Converter completion text that counts unique output files and duplicate source writes merged into the same path.
- Per-run equity chart on **Backtest Results**, including options runs, and an **India Tax Breakdown (CSV)** download (STT, stamp, exchange, SEBI, brokerage, GST, gross vs net) from the saved trade log.
- Live Monitor caption `OpenAlgo Endpoint · Broker · Mode` once an API key is set. The broker name is a read-only ping.
- OpenAlgo `POST /api/v1/intervals`. Broker codes map to QuantDesk labels (`1m` → `1Minute`, `1h` and `60m` → `1Hour`, `D` → `1Day`, `W` → `1Week`, `M` → `1Month`, plus any other code the mapper can name). Cached per host and API-key fingerprint. **Check Connection** refreshes the cache.
- OpenAlgo `POST /api/v1/search` on Single, Master, and Bulk downloaders and on Data Hub. A chosen row is downloaded with its `symbol` and `openalgo_exchange`. Bulk takes an exact symbol match only.
- Sidebar and Data Hub status line: `Connected` or `Offline`, broker name, and `Live`, `Paper (Analyzer)`, or `Unknown`. **Open OpenAlgo Login** opens `{host}/auth/login`.

## Improved

- New backtests store gross return separately from the charge-inclusive net return (`gross = net + charges / initial capital`), because the engine's `Return [%]` is already net. `trades_json` and `equity_curve_json` are stored for single-file and options runs.
- Backtest Results rebuilds gross on older rows where the stored gross equals the net and charges are non-zero, using the capital saved in `full_stats`.
- A missing interval list leaves Single and Bulk on `1 Minute`, `Day`, and `Custom (Minutes)`, and leaves Master on its minute list and continuous range. An empty search, an offline host, or no hits leaves the downloaders on the cached master list.
- The API key is omitted from status text, interval cache keys, and logs. The cache id is a host plus a short hash of the key.

## Safety

- **Refresh Master Contract** re-downloads the public instrument file. It does not send orders or change the broker session.
- The historical-data gateway reads intervals, search, history, ping, and analyzer status. It does not place, modify, or cancel orders, and it does not call `/api/v1/analyzer/toggle`.
- Native Upstox, Zerodha, and Dhan candle fetchers are unchanged, including Upstox expired-options historical candles.
- Live Monitor's broker badge is display only. Paper remains the default. Live still requires `live_confirmed`. Account-wide `POST /api/v1/closeposition` stays refused.
- **Live** on the sidebar and Data Hub status line still requires an explicit live analyzer read. The telemetry tab labels a failed analyzer read **Offline** and any other non-paper read **Live**.

## Upgrade notes

- An on-disk master cache written before schema 2 (no segment badge, or built from the old six-file set including `NSE_COM`) is ignored once and fetched again.
- Runs saved before `trades_json` / `equity_curve_json` keep their metrics. The equity chart and the tax CSV appear after the next backtest. The page explains a missing curve or a missing trade log in a caption.
- Python requirement remains `>=3.11`. No new dependency was added.

## Known notes

- The BSE overlay, reference-table verification, holiday expiry shift, and the other 10.0.0 caveats in [RELEASE_NOTES_v10.md](RELEASE_NOTES_v10.md) still apply.
- Data-backed tests skip unless `QUANTDESK_TEST_CSV` is set.
- Regression coverage for this release is `tests/test_master_contract_and_polish.py` and `tests/test_openalgo_gateway.py`. `python -m pytest tests/` on 2026-12-18 (Python 3.12.3, pandas 3.1.2) reported 304 passed, 67 skipped, 0 failed.

## Not in this branch

No git tag and no GitHub Release. No change was made to order routing.
