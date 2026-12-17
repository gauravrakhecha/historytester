# QuantDesk v10 release notes

Candidate notes for a GitHub release of the `main` branch after tag `v9.0`. They describe code that is in the tree. They are not a tag and not a published GitHub Release.

**Do not tag v10 yet.** `pyproject.toml` and `quantdesk/__init__.py` still say `9.0.0`. `tests/test_live_bridge.py` asserts that string. `install.bat`, `run.bat`, and `run_with_openalgo.bat` still print v9.0. Bump those, then tag.

User guide: [WALKTHROUGH.md](WALKTHROUGH.md). Full history: [../CHANGELOG.md](../CHANGELOG.md).

## Summary

v10 makes Indian charges, derivative reference data, and research limits editable in Settings, fills option backtests on expired premiums, scores optimizer runs with a robustness panel, and sends paper and live orders through one OpenAlgo adapter that will not flatten the whole account.

## Added

- Settings editors for dated charge schedules, broker presets, BSE option exchange history, instrument rows, and trading rules, with per-section restore and JSON/CSV import and export.
- Charge segments `BSE Futures` and `BSE Options` for SENSEX and BANKEX. NSE `Futures` and `Options` stay on their own rows.
- Seeded statutory schedules `pre-2026-04-01` and `2026-04-01` (futures sell STT 0.05% and options sell STT 0.15% from 2026-04-01).
- Pre-1 Oct 2024 BSE exchange overlay (`bse_option_schedules`). It changes only the BSE exchange charge. NSE round-trip totals locked in `tests/test_charges_in_equity.py` and `tests/test_bse_charges_reference.py` stay the same, including options ₹65.1072062 and futures ₹932.852911 on 2026-04-01. A SENSEX/BANKEX option round trip of 75 units, premium 120 to 150, Zerodha, is ₹66.50977 on 2025-06-02.
- `quantdesk.costs.reference`: `lot_size`, `expiry_weekday`, `strike_step`, and `reference_source` for NIFTY, BANKNIFTY, FINNIFTY, SENSEX, and BANKEX.
- **Execute on options** on the Strategy Builder and the Backtester, including an exit grid, Upstox expired-premium sync on click, and options walk-forward (anchored or rolling) with a purge gap.
- Robustness panel on every grid and Optuna run (`quantdesk/backtest/robustness.py`), judged against Settings thresholds.
- `OpenAlgoAdapter` for OpenAlgo 2.0.4.2 `/api/v1`. `OpenAlgoClient` subclasses it.
- Shared strategy module (`quantdesk/strategy/shared.py`) and paper-versus-backtest report (slippage in points and bps, latency in seconds, missed signals).

## Improved

- India charges, live-runner limits, optimizer sizing, and download resume were corrected on the way into this branch (commit `7157add` and the commits merged after tag `v9.0`).
- Incremental top-up keeps corporate actions, the holiday set, and DP handling consistent with the file being extended.
- JSON settings export drops secrets and broker hosts. Import of those keys is ignored and does not clear stored credentials (`tests/test_trading_rules_settings.py::test_import_export_skips_secrets`).

## Safety

- No order is sent by opening a page. Live Monitor's default mode is Paper (Analyzer). The CLI default is `alert_only`.
- Paper orders require the OpenAlgo account to already be in analyzer mode. QuantDesk does not call `/api/v1/analyzer/toggle`.
- Live orders require the Live mode and the `live_confirmed` checkbox (CLI: `--live-confirmed`).
- `POST /api/v1/closeposition` is refused inside the adapter.

## Upgrade notes

- Saved `india_charges_json` from before the BSE segments keeps NSE edits. Missing BSE rows are filled from the seed on load. A document with no `bse_option_schedules` key receives the overlay on load. Saving an empty list turns the overlay off.
- Until you save the instrument grid, lot and expiry lookups use the date-specific check in `reference.py`. After you save, status follows the Verified checkbox. That checkbox is seeded from OpenAlgo's status, which is broader than QuantDesk's check. Read [bse-charges-and-reference.md](bse-charges-and-reference.md) before saving the grid.
- Extra holidays are added on top of `quantdesk/data/nse_holidays.csv`. They do not delete a published holiday.
- Python requirement remains `>=3.11`. Dependencies are unchanged in name from v9.0 (`requirements.txt` matches `pyproject.toml`). Flask stays an optional extra.

## Known notes from the 2026-12-17 audit

- Tests: **257 passed, 67 skipped, 0 failed** on Python 3.12.3. Skips need `QUANTDESK_TEST_CSV`. The default path is a local Windows file, not a file in git.
- All 16 Streamlit pages rendered under default settings with no broker login. Broker pages showed the authentication gate. Run Backtest is absent until a download exists and a strategy is compiled.
- The BSE overlay and most reference rows were not re-read against the original circulars. `reference_source(...)["status"]` is the QuantDesk check. `openalgo_status` is the other project's flag.
- Dates before 2020-07-01 are outside the BSE overlay, so SENSEX and BANKEX options use the statutory schedule's ₹3,250 per crore rate.
- A weekday expiry is not shifted when that weekday is a trading holiday.
- Data Hub top-up always rewinds 2 days. There is no Settings field for that guard.
- Settings allows optimizer trials 1–5000, walk-forward windows 2–24, and an out-of-sample fraction 0.05–0.9. The Backtester widgets are narrower (Optuna trials 10–1000, windows 2–12, out-of-sample slider 0.2–0.6). Defaults (50, 4, 0.4) sit inside both. A saved value outside the widget can fail when that control is drawn.
- If the analyzer probe fails, the sidebar and Data Hub can show **Live** because they treat `analyzer_active == false` as live. Paper orders are still blocked unless analyzer mode is confirmed.
- The options walk-forward result caption says "session flat at 15:15" even when Settings square-off is different. The purge uses the Settings clock.
- `quantdesk/config.py` still falls back to `D:\simpleton\historydownloader\data` when that folder exists, and it loads `../.env`. The Upstox sidebar caption mentions `d:\historytester`.
- Pandas 3.1 emits `Pandas4Warning` on in-place `DataFrame` updates in `quantdesk/brokers/downloader.py`, `quantdesk/data/master_list.py`, `quantdesk/data/loader.py`, and `quantdesk/backtest/worker.py`.
- `pyproject.toml` does not declare package data and there is no `MANIFEST.in`. A wheel built for PyPI should be checked so `quantdesk/data/nse_holidays.csv` and the vendored chart bundle are included. Running from a git checkout includes them.

## Not in this release

No version-string bump, no git tag, and no GitHub Release are part of the documentation pull request. No change was made to order routing.
