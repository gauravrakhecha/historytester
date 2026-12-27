# Changelog

## Unreleased

- Optional extras `vectorbt`, `portfolio` (`PyPortfolioOpt`), and `quant` keep core installs lightweight. Fast multi-asset parameter sweeps and HRP / risk-parity / min-vol allocation use those libraries when present and otherwise fall back to NumPy/SciPy.
- Portfolio Backtester adds HRP, Risk Parity, and Min Volatility sizing (zero-lookahead lookback, sector/position caps) plus a Fast Multi-Asset Sweep tab that can load the winning template into the event-driven engine.

## [10.4.0] - 2026-12-24

Package version **10.4.0** (`pyproject.toml`, `quantdesk/__init__.py`, launcher banners). GitHub-release text: [docs/RELEASE_NOTES_v10_4.md](docs/RELEASE_NOTES_v10_4.md). How to use it: [docs/WALKTHROUGH.md](docs/WALKTHROUGH.md). This changelog entry does not create the git tag.

Covers [#18](https://github.com/gauravrakhecha/historytester/pull/18) (Research Lab Market DNA / Pattern Store and Underlying-Driven Index F&O Backtester).

- **Research Lab.** DNA metrics, cost-hurdle strategy families, configurable event detection, zero-lookahead pre-event vectors, DuckDB `pattern_runs` / `pattern_vectors` under gitignored `datalake/`, cosine/Euclidean analog scan, regime/scenario slices, stress tests, purged WFO, Deflated Sharpe, and BH-FDR.
- **Underlying-Driven F&O Backtester.** Index signals and SL/TGT/trail on underlying points, percent, or ATR, with optional dual-mode derivative hard stop or time exit. Execution uses real expired option candles or real futures candles aligned to underlying timestamps. Missing contracts are skipped with a warning. Modelled / synthetic premiums are rejected. Full India F&O lots, charges, and a dual underlying/derivative ledger.
- **Sidebar.** Navigation now has 21 pages.

`python -m pytest tests/` on 2026-12-24 (Python 3.12.3): **378 passed, 67 skipped, 0 failed**. `python tests/verify_app.py` rendered all 21 pages and ran the scripted Backtester click.

## [10.3.0] - 2026-12-23

Package version **10.3.0** (`pyproject.toml`, `quantdesk/__init__.py`, launcher banners). GitHub-release text: [docs/RELEASE_NOTES_v10_3.md](docs/RELEASE_NOTES_v10_3.md). How to use it: [docs/WALKTHROUGH.md](docs/WALKTHROUGH.md). This changelog entry does not create the git tag.

Covers [#17](https://github.com/gauravrakhecha/historytester/pull/17) (ISIN-keyed DuckDB + Parquet Data Lake and Multi-Symbol Portfolio Backtester).

- **ISIN-keyed data lake.** DuckDB catalog plus partitioned Parquet under gitignored `datalake/`. Instruments, symbol aliases, listing/delisting dates, corporate actions, and named universes live in the catalog. Incremental ingest accepts QuantDesk Parquet/CSV, NSE/BSE Bhavcopy CSVs, and files already downloaded through the Upstox/OpenAlgo adapters. Queries can return raw or backward-adjusted OHLCV. Delisted names stay in the lake.
- **Data Lake page.** Ingest/sync, coverage and session gaps, corporate actions with a raw-versus-adjusted preview, symbol aliases, universes with optional point-in-time dates, and DuckDB cross-sectional scans.
- **Portfolio Backtester.** Shared-capital universe runs with max positions, equal-weight / fixed-₹ / ATR sizing, daily/weekly/monthly/signal rebalance, sector caps, circuit-limit filters, volume-participation caps, and the existing India charge model. Ranking models, compiled Strategy Builder signals, and Pine scores are supported. The Streamlit page shows equity/drawdown, CAGR, Sharpe, Sortino, Calmar, win rate, turnover, exposure, monthly returns, attribution, and a trade-ledger CSV.
- **Sidebar.** Navigation now has 19 pages.

`python -m pytest tests/` on 2026-12-23 (Python 3.12.3): **357 passed, 67 skipped, 0 failed**. All 67 skips are a missing local sample CSV (`QUANTDESK_TEST_CSV`). `python tests/verify_app.py` rendered all 19 pages and ran the scripted Backtester click against a local sample dataset.

## [10.2.0] - 2026-12-21

Package version **10.2.0** (`pyproject.toml`, `quantdesk/__init__.py`, launcher banners). GitHub-release text: [docs/RELEASE_NOTES_v10_2.md](docs/RELEASE_NOTES_v10_2.md). How to use it: [docs/WALKTHROUGH.md](docs/WALKTHROUGH.md). This changelog entry does not create the git tag.

Covers [#16](https://github.com/gauravrakhecha/historytester/pull/16) (Pine Script-style Custom Indicator Engine and Editor).

- **Pine Script indicator engine.** QuantDesk can parse, validate, plot, backtest, and optimize a Pine Script v5/v6-style subset without Python. The engine is a lexer/parser/AST evaluator (no `eval`/`exec`) with `//@version=5/6`, `indicator()`, `input.*`, built-in series, history, `var`/`:=`, `if`/`else`, `=>` helpers, `ta.*`, `math.*`, `plot`, and `plotshape`. Visual-only calls such as `hline`, `bgcolor`, and `plotcandle` are ignored.
- **Pine Script Editor.** New sidebar page to write or paste a script, validate it live with line-numbered errors, inspect detected inputs and outputs, preview sample outputs, and save, load, or delete local scripts under gitignored `pine_scripts/`. Built-in examples are generic only: Dual EMA Cross, Generic Adaptive MA, RSI Momentum Oscillator, and Pivot Breakout.
- **Strategy pipeline.** A `Pine Script` indicator type stores the script, exposes numeric inputs as optimizable parameters, and registers plot/plotshape series as rule columns. `overlay=true` draws on the price chart; `overlay=false` uses a lower panel. The same indicator works in Strategy Builder, Plotter, Backtester, Optimizer, Chart Backtester, and preset save/load.
- **Safety.** Pine scripts never run through Python `eval` or `exec`. The parser rejects imports, `request.*`, dunder access, and other sandbox escapes. Script length, history depth, recursion, and bar count are capped.

`python -m pytest tests/` on 2026-12-21 (Python 3.12.3): **336 passed, 67 skipped, 0 failed**. All 67 skips are a missing local sample CSV (`QUANTDESK_TEST_CSV`). `python tests/verify_app.py` rendered all 17 pages and ran the scripted Backtester click against a local sample dataset.

## [10.1.0] - 2026-12-18

Package version **10.1.0** (`pyproject.toml`, `quantdesk/__init__.py`, launcher banners). GitHub-release text: [docs/RELEASE_NOTES_v10_1.md](docs/RELEASE_NOTES_v10_1.md). How to use it: [docs/WALKTHROUGH.md](docs/WALKTHROUGH.md). This changelog entry does not create the git tag.

Covers [#13](https://github.com/gauravrakhecha/historytester/pull/13) (OpenAlgo-style Upstox master contract and five end-to-end polish items) and [#14](https://github.com/gauravrakhecha/historytester/pull/14) (OpenAlgo multi-broker historical-data gateway).

- **Upstox master contract (`complete.json.gz`).** `quantdesk/data/master_list.py` downloads `https://assets.upstox.com/market-quote/instruments/exchange/complete.json.gz` for Upstox and OpenAlgo. Per-exchange files (`NSE`, `NSE_FO`, `BSE`, `MCX`, `NCD_FO`) are the fallback when that file is missing. `NSE_COM` and rows without an instrument key or symbol are dropped. Rows are deduplicated on `instrument_key`. Labels include a segment badge (`SYMBOL [segment] — name`) and an `openalgo_exchange` code. The cleaned frame is cached under `.master_cache/` for 24 hours (schema 2). **Master Data Downloader** and **Data Hub & OpenAlgo** show the valid count, last update, and source, and a **Refresh Master Contract** button that re-downloads the public file and clears the session cache.
- **Options Chain F&O filter.** The underlying selector keeps only names that have CE/PE (or `OPT…`) contracts. Index and equity rows match `underlying_key`. Commodity and currency rows match the symbol. The select box opens on `NIFTY`, then `BANKNIFTY`, then `SENSEX`.
- **Local Data Converter.** The completion message reports unique output files written and how many source files wrote the same path (for example a CSV and a Parquet copy of the same series).
- **Backtest Results.** New single-file and options runs store gross return (`return_pct` = net + charges / capital), `net_return_pct`, `trades_json`, and `equity_curve_json`. Legacy rows that saved the engine's already-net `Return [%]` as gross are rebuilt on the page when gross equals net and charges are non-zero. **Inspect a Specific Run** draws that run's equity chart and offers **India Tax Breakdown (CSV)** (per-trade STT, stamp, exchange, SEBI, brokerage, GST, gross vs net). Runs saved before the trade log, or runs with no trades, explain why the CSV is absent.
- **Live Monitor broker badge.** The endpoint caption is `OpenAlgo Endpoint · Broker · Mode` (Paper or Live from the analyzer read). Display only. Paper default, `live_confirmed`, and the refusal of account-wide `closeposition` are unchanged.
- **OpenAlgo intervals.** `POST /api/v1/intervals` maps broker codes onto QuantDesk labels that round-trip through `_normalize_interval`: `1m` → `1Minute`, `1h` and `60m` → `1Hour`, `D` → `1Day`, `W` → `1Week`, `M` → `1Month`, plus any other code the broker reports that the mapper can label. The cache key is host plus an API-key fingerprint (10 minutes). **Check Connection** on the sidebar and on Data Hub refreshes it. An unreachable host, an error, or an empty list leaves Single and Bulk on `1 Minute` / `Day` / `Custom (Minutes)`, and leaves Master on its minute-list and continuous-range controls.
- **OpenAlgo symbol search.** With OpenAlgo selected, Single, Master, and Bulk search `POST /api/v1/search` (exchanges `NSE`, `NFO`, `BSE`, `BFO`, `MCX`, `CDS`, `NSE_INDEX`, `BSE_INDEX`). The history request sends that row's `symbol` and `openalgo_exchange`. An empty query, an offline host, or no hits falls back to the cached master list. Bulk resolution requires an exact symbol match. Data Hub **Search** shows the same hits.
- **OpenAlgo login and status.** The sidebar and Data Hub show `Connected` or `Offline`, the broker name, and `Live`, `Paper (Analyzer)`, or `Unknown`, a **Open OpenAlgo Login** link to `{host}/auth/login`, and **Check Connection**. The API key is omitted from the status text and from logs.
- **Unchanged adapters and orders.** Native Upstox, Zerodha, and Dhan candle fetchers stay as they were, including Upstox expired-options historical candles. The gateway does not place, modify, or cancel orders, and it does not call `/api/v1/analyzer/toggle`.

`python -m pytest tests/` on 2026-12-18 (Python 3.12.3, pandas 3.1.2): **304 passed, 67 skipped, 0 failed**. All 67 skips are a missing local sample CSV (`QUANTDESK_TEST_CSV`).

## v10 — Settings-first charges, options premiums, robustness, and one OpenAlgo adapter (candidate, 2026-12-17)

Package version **10.0.0** (`pyproject.toml`, `quantdesk/__init__.py`, launcher banners). GitHub-release text: [docs/RELEASE_NOTES_v10.md](docs/RELEASE_NOTES_v10.md). How to use it: [docs/WALKTHROUGH.md](docs/WALKTHROUGH.md). This changelog entry does not create the git tag.

- **Version 10.0.0.** Backtester widgets match Settings bounds for Optuna trials (1–5000), walk-forward windows (2–24), and the out-of-sample fraction (0.05–0.9).
- **Verification fields stay separate.** Saving the instrument grid keeps OpenAlgo's flag in `openalgo_status`. QuantDesk `status` remains the date-specific circular check unless the **QuantDesk verified** checkbox is set.
- **Analyzer labels.** A failed probe is Unknown, a failed ping is Error, and an unreachable host is Unreachable. Live is shown only for an explicit live analyzer read. Paper orders still require analyzer mode.
- **Local paths.** The app reads `.env` from the repository only. The default data directory is `QUANTDESK_DATA_DIR` or `<repo>/data`.
- **Pandas 4 and wheels.** Data-frame updates no longer use `inplace=True`. Package data includes the NSE holiday file and the vendored chart bundle.

- **Settings-owned charges.** Dated India statutory schedules and Zerodha/Upstox presets are edited, imported, and exported from Settings. Segments are Equity Intraday, Equity Delivery, Futures, Options, BSE Futures, and BSE Options.
- **BSE SENSEX and BANKEX.** `BSE Futures` and `BSE Options` rows. From 1 Oct 2024 the seeded BSE index-option exchange charge is ₹3,250 per crore (BSE notice 20240927-37). NSE Futures and Options rows are unchanged. A separate `bse_option_schedules` overlay holds earlier BSE exchange slabs. Those overlay figures come from OpenAlgo Python SDK 2.4.1 and are **unverified** in this repository.
- **Instrument reference.** Dated lot size, expiry weekday, and strike step for NIFTY, BANKNIFTY, FINNIFTY, SENSEX, and BANKEX, editable as instrument rows (add another underlying without a code change). QuantDesk `status` is `verified` only for lookups whose circular this project read. OpenAlgo's status is stored separately and is often `verified` when QuantDesk's is not.
- **Trading rules in Settings.** Session clocks, square-off, option defaults, optimizer and walk-forward defaults, quality and ML gates, paper/live limits, extra holidays, premium folder, and robustness thresholds. JSON export strips API keys, tokens, passwords, and broker host URLs.
- **Execute on options.** Signals stay on the index or futures. Fills use expired option premiums, dated lots, and India charges including BSE. Walk-forward reuses the Backtester's anchored and rolling windows. The purge is the longer of the time stop and the square-off clock.
- **Robustness panel.** Every grid and Optuna run records CSCV probability of backtest overfitting, deflated Sharpe, profit without the top 1/3/5 trades, slippage stress at 0, 1, and 2 points per side, in-sample versus out-of-sample on the grid, and a parameter-plateau score. Pass/fail uses the Settings thresholds.
- **One OpenAlgo adapter.** In-process REST calls go through `OpenAlgoAdapter` (OpenAlgo 2.0.4.2, `/api/v1`). Account-wide `/api/v1/closeposition` is refused. Analyzer paper never toggles the account into live. Live Monitor defaults to paper. Live orders need an explicit confirmation. One strategy definition drives backtest, paper, and live. The paper report compares slippage, latency, and missed signals.
- **Download continuity.** Failed chunks stay visible, top-up keeps corporate actions, holidays, and DP consistent with the original download, and a 2-day lookback guard refreshes the recent tail. That guard is the default of `compute_incremental_range`. The Data Hub button does not expose it.

Audit of this tree on 2026-12-17 (Python 3.12.3, pandas 3.1.2): `python -m pytest tests/` reported **257 passed, 67 skipped, 0 failed**. All 67 skips are a missing local sample CSV (`QUANTDESK_TEST_CSV`). `python tests/verify_app.py` rendered all 16 pages. The scripted Run Backtest click did not run because no download was logged.

## v9.0 — No-Code Builder v2, OpenAlgo Charts Terminal, Unified Data Hub & Live Bridge (2026-11-26)

Major architectural release transforming QuantDesk into a complete offline-capable prop-desk research & OpenAlgo execution workstation:

- **Offline OpenAlgo Charts v2.7.5 & Chart Backtester Terminal:** Vendored `openalgo-charts` standalone JS bundle locally (zero CDN calls, `Asia/Kolkata` timezone) with a new `📊 Chart Backtester (Terminal)` workspace featuring client-side Bar-by-Bar Replay + P&L HUD, linked Equity/Drawdown panes, Entry/Exit/SL/TP `PriceLine`s, and a clickable Trade Blotter.
- **No-Code Strategy Builder v2:** Added Simple (Guided) vs Pro (All Controls) modes, 5 1-click Starter Templates, live Plain-English strategy translation, sanity warnings, Quick Test Preview, 4 custom blocks (`Series Math`, `Rolling Stat`, `Bar Shift`, and AST-safe `Custom Formula`), parenthesized condition groups, `NOT`, lookback timing, and intraday entry time windows.
- **OpenAlgo Ecosystem Integration & `📡 Data Hub & OpenAlgo`:** Unified sidebar broker selection (`Upstox` | `OpenAlgo` for 38+ brokers), strict Marshmallow REST v1 data adapter (`/api/v1/history`, `/search`, `/ping`, `/analyzer`), Data Coverage Catalog with provisional-bar-safe incremental top-up, bulk ZIP export, and loose-coupled OpenAlgo Web/Desktop/sidecar status monitoring.
- **Live Operations Monitor, Risk Guard & Bot Exporter (`🚦 Live Monitor & Deploy`):** Account telemetry (`/funds`, `/positionbook`, `/orderbook`, `/tradebook`), pre-trade kill switches (`daily_loss_limit`, `max_trades_per_day`, `max_open_positions`, duplicate-bar cooldown, explicit `live_confirmed`), isolated `signal_runner` (`alert_only` -> `sandbox` -> `live`), standalone OpenAlgo Python script generator, headless Flask blueprint, and `pyproject.toml` (`9.0.0`) packaging.
- **Hardening & Upstox Auth Fix:** HTF EMA causality (`shift(1)`), strict preset & AST validation, `Save to .env` & new-tab Upstox OAuth handling preventing `UDAPI1013`, portable data paths, and expanded automated test coverage (218 tests + 16-page `AppTest`).
- **Licensing (`AGPL-3.0`):** Upgraded license from `GPL-3.0` to **GNU Affero GPL v3.0 (`AGPL-3.0`)** with commercial dual-licensing notice and added [CONTRIBUTING.md](CONTRIBUTING.md).

## v8.2 — Repo restructure: one app at the root (2026-07-12)

Housekeeping, no behaviour change. The repository previously held **two** apps — the original
single-file `upstox_app.py` at the root and the maintained app in a `modular history/` subfolder —
which made it easy to run the wrong one.

- The maintained app (`quantdesk/`, `app_main.py`, `tests/`, `run.bat`, `install.bat`, …) is now at
  the **repository root**. Just `install.bat` then `run.bat`.
- The legacy monolith `upstox_app.py` (and its old launchers / User Guide PDF) has been **removed**
  from the working tree. It remains in git history at tag `v8.1` and earlier if ever needed.
- Root `README.md` / `.gitignore` / docs updated for the flat layout; file history preserved across
  the move (`git mv`).

## v8.1 — Backlog Clear: trade analytics, tax export, HTF bias & intraday square-off (2026-07-12)

Clears the QuantDesk deferred backlog. Full test suite green + AppTest (all 13 pages, a UI backtest,
and the builder/settings/optimizer flows). New `tests/test_backlog_v81.py`.

**Analytics & reporting**
- **Trade-level analytics** on the Backtester: per-trade **MAE / MFE / R-multiple** plus a
  **Kelly / payoff / expectancy** summary computed from the run's own trades.
- **India tax-format CSV** export — per-trade STT / stamp / exchange / SEBI / brokerage / GST with
  gross vs net P&L, for your tax records.
- **Batch runs** now persist `dataset_hash / segment / net_return / equity_curve`, so folder-batch
  results appear in the leaderboard and are reproducible like single runs.

**No-code strategy capabilities**
- **Higher-timeframe trend bias** — take longs only above (and shorts only below) a higher-timeframe
  EMA, computed by resampling the instrument's own data.
- **Intraday square-off (MIS)** — flatten any open position at each session's last bar (no overnight
  carry); for minute data.

**Reliability & housekeeping**
- **Consistent timestamps** — all loaded data is normalised to one tz convention (tz-naive IST), so
  mixed `+05:30` / naive CSVs no longer clash.
- **Per-run error reports** — a failed backtest/download drops a diagnosable JSON (traceback +
  context) under `.workflow/errors/`.
- **Strategy Builder** — deleting a rule/zone row no longer shifts the remaining rows' values
  (stable per-row widget keys).
- **Options Chain** — changing the underlying/expiry after a fetch clears the stale contracts so you
  can't save the wrong chain.
- **Results** — delete now defaults to the run you're viewing and asks for confirmation.
- **Portable tests** — set `QUANTDESK_TEST_CSV` (and `QUANTDESK_TEST_DIR`); data-backed tests skip
  cleanly when the file isn't present. No more hardcoded machine paths.

Architecture note: multi-asset portfolio, options legs/Greeks, benchmark (alpha/beta/IR), trade
replay, futures-continuous contracts and survivorship are intentionally **not** built into
backtesting.py here — they live in the companion MBS engine (VectorBT + NautilusTrader); a strategy
"graduates" to MBS for that validation. See `modular history/progress.json → deferred_roadmap`.

## v8.0 — Data Integrity: no more silent download gaps + calendar-aware quality gate (2026-07-11)

Closes a data-trust blind spot surfaced by an audit of the download → data path. **117 passing tests**
(was 112). This release is about one promise: **you can trust that a saved dataset contains what its name
says it contains.**

- **Silent chunk loss — FIXED (the headline).** Historical data is fetched in chunks (30 days for
  1-minute, a year otherwise). Previously, a chunk that failed every retry was swallowed as an empty
  frame — indistinguishable from a genuinely empty range — so a rate-limit or dropped connection left a
  **silent hole** in the saved file while the UI reported success and named the file for the *requested*
  range. Now `brokers/downloader.py` raises `ChunkDownloadError` (carrying the exact date range), logs a
  WARNING, and returns a `DownloadResult(df, failed_ranges, complete)`. All three downloader pages
  (Single / Bulk / Master) **warn loudly** on any failure and name the saved file + `downloads_log` row
  by the **actual retrieved range**, not the requested one; the Bulk page adds an "Incomplete" count.
- **Smarter retries.** Back-off is now exponential with full jitter (was a fixed 0.5/1.0/1.5 s) and
  honours a broker's HTTP 429 `Retry-After` signal, so a transient rate-limit is far more likely to
  recover within the retry budget instead of dropping the chunk.
- **Calendar-aware data-quality gate.** `data/quality.py` now checks your data against the **NSE trading
  calendar** (weekends + holidays excluded, via a bundled `nse_holidays.csv`) and flags **missing trading
  days**. A contiguous multi-week hole lowers the quality score and raises *"N missing trading day(s) —
  possible incomplete download"*; scattered single days barely move it. This catches holes left by *past*
  downloads, not just future ones.
- **Real finding from verification:** the bundled RELIANCE 15-minute fixture has genuine, recurring
  ~1-month **Feb–March holes** every year (2023–2026; 92 missing trading days) that the old gate scored
  95+ and the new gate scores 66.6. Older multi-year datasets likely have similar holes — re-download to
  fill them. New tests: `tests/test_downloader.py` (failed-chunk surfacing, Retry-After) and
  `test_quality_flags_missing_chunk`; `test_quality_clean_data` was corrected (its old "≥95 on the real
  file" assertion had merely encoded the old gate's blindness to missing days).
- **Packaging fix (important):** the repo's `.gitignore` had a bare `data/` rule that also matched the
  **source** package `modular history/quantdesk/data/`, so every release up to v7.8 shipped **without the
  data layer** (loader / quality / resample / corporate-actions) — a fresh clone could not run. The rule
  is now anchored (`/data/` + `modular history/data/`), and the full `quantdesk/data/` package is restored
  to the repository.

## v7.8 — Risk management complete: breakeven stops, partial exits, adaptive Kelly sizing (2026-07-09)

Finishes the risk-management chapter of the post-audit "Trustworthy Core" milestone (Task 3 pt.3 — the
last deferred items). **112 passing tests**, AppTest (all 13 pages + a UI backtest), and real-data +
synthetic drives. All three controls are opt-in and default-OFF — existing strategies are byte-identical
(the parity test now locks this).

- **Breakeven stop** (`breakeven_trigger_pct`) — once an open trade moves the trigger % in your favour,
  its stop is ratcheted up to the entry price (never loosened; guarded so the new stop always sits on the
  safe side of the current close). A winning trade can no longer turn into a loss. Works alongside the
  Static-% and ATR stop modes.
- **Partial exit / scale-out** (`partial_exit_pct` + `partial_trigger_pct`) — banks a chosen fraction of
  the position at a first target (`Position.close(portion=...)`, once per trade) and lets the remainder
  run with its SL/TP intact. Composes with the breakeven stop (bank half, move the rest to breakeven).
  Real drive: split 55 → 60 trade records and cut max drawdown −7.82% → −7.60%.
- **Adaptive Kelly sizing** — two new Position-Sizing modes, **"Half-Kelly (Adaptive)"** and **"Full
  Kelly (Adaptive)"**, that estimate win-rate × payoff from the strategy's *own* closed trades as the
  backtest runs and deploy that Kelly fraction of equity. Engages only after `KELLY_MIN_TRADES` (20)
  trades have closed (fixed-₹ warm-up before that); a non-positive measured edge sizes at minimum — Kelly
  only sizes UP once a real edge is observed. Synthetic drive: Half-Kelly compounded a positive-edge
  strategy to **+42.7%** while Full-Kelly's variance left the *same* edge at **−0.5%** — exactly the
  aggression the UI caption warns about (Half-Kelly is the recommended default).
- Wired through `config.py`, `models.RiskManagement`, `strategy/codegen.py`, the compiler namespace
  (`breakeven_stop` / `kelly_fraction` / `half_kelly_fraction` — pure, unit-tested helpers), the Strategy
  Builder UI ("Advanced trade management" row + new sizing options), and `validation.py`, with full
  preset round-trip.

*(Task 3 is now COMPLETE — no risk items remain deferred. The "Trustworthy Core" milestone, audit
4.8 → ~6.0, is fully shipped. Next: v8, the Autonomous Data Agent — see
`modular history/ROADMAP_v8_data_agent.md`. Session handoff: `modular history/RESUME_CONTEXT.md`.)*

## v7.7 — Risk management: ATR (volatility) stops + time stops (2026-07-08)

Extends the v7.6 risk module with two more professional exit controls. **108 passing tests**, AppTest,
real-data drive. Existing strategies are byte-identical (the new modes only emit when selected).

- **ATR Stop Loss (Volatility)** — a new exit mode where the stop sits `mult × ATR` from entry (wider in
  volatile markets, tighter in calm ones). It also drives **ATR-based risk-% sizing** (`atr_risk_qty`) when
  paired with "Risk % of Equity" sizing, so the position size adapts to volatility.
- **Time stop** (`max_bars_in_trade`) — closes any trade still open after N bars.
- Wired through `models.RiskManagement`, `strategy/codegen.py`, the compiler namespace (the `atr_stop`
  helper), the Strategy Builder UI, and `validation.py`, with preset round-trip. Real drive: the time stop
  capped max holding from 150 → 20 bars; the ATR stop lifted an EMA-crossover's return 1.8% → 5.4%.

*(Completes the post-audit "Trustworthy Core" milestone, 4.8→~6.0. Still deferred to a later pt.3: breakeven
stops, partial exits/scale-out, Kelly-informed sizing. A full session handoff is in
`modular history/RESUME_CONTEXT.md`.)*

## v7.6 — Trustworthy Core, part 2: professional risk management (2026-07-08)

Completes the post-audit "Trustworthy Core" milestone by lifting the app's lowest-scored dimension —
risk management — out of fixed-₹/lot-only sizing. **105 passing tests**, AppTest, and a real-data drive.

- **`quantdesk/risk/{sizing,stops}.py`** (new) — pure, unit-tested primitives: `risk_pct_qty`
  (`qty = equity*risk% / stop_distance`), `atr_risk_qty`, `percent_equity_qty`, `fixed_value_qty`,
  `kelly`/`half_kelly`, and `static_sl_tp` / `atr_stop` / `breakeven_stop` / `trailing_stop`. They're
  injected into the compiler namespace so the no-code codegen calls the **tested** functions instead of
  inlining string math.
- **"Risk % of Equity per Trade" sizing** — a new Position-Sizing mode that sizes each trade so a
  stop-out loses a fixed % of equity (using the Static-% stop distance), capped to affordable size.
- **Max-drawdown circuit-breaker** — flattens any position and blocks new entries once equity falls a
  configurable % below its running peak. In a real drive it capped drawdown from −11.8% to exactly −10.0%.
- Wired through `models.RiskManagement`, `codegen.py`, the Strategy Builder UI, and `validation.py`
  (round-trips through presets). Existing strategies are byte-identical (parity preserved).

*(Deferred to a later release: wiring ATR/breakeven/time stops into codegen — the pure helpers exist —
plus partial exits/scale-out and Kelly-informed sizing.)*

## v7.5 — Trustworthy Core, part 1: security + charge-accurate backtests (2026-07-08)

A multi-agent quant-desk audit scored the app **4.8/10** and flagged two things as *wrong or
dangerous*. v7.5 fixes both (the "Trustworthy Core" milestone; the risk-management module lands next).
**95 passing tests**, AppTest, and real-data drives.

**Security — closes a real RCE.** The Strategy Builder's JSON preset upload fed an arbitrary file
straight into `session_state` → codegen → `compiler.exec()` with no validation, and codegen
interpolated user-controlled fields verbatim into the source string. Two independent layers now guard it:
- **`strategy/validation.py`** (new) — `assert_safe_ast` runs in the compiler right before `exec()`
  (rejects imports outside a tiny allowlist, dangerous builtins, and any dunder attribute/string,
  blocking `().__class__.__bases__`-style sandbox escapes). Because every run funnels through
  `compile_strategy`, this protects programmatic callers too, not just the upload path.
- **`validate_preset`** — schema/type-validation at the upload/load door: every rule/zone column
  reference must resolve to a real OHLCV/indicator column, thresholds must be numeric, and every
  type/operator/action/mode must be a known registry value.

**Charge-accurate backtests — the audit's #1 correctness finding.** The exact India charge model was a
post-trade *display* pass; it never entered the simulated equity curve, so Return/Sharpe/DSR/walk-forward/
Monte-Carlo and the optimizer objective all ran on an approximate flat commission. Now
`costs/india.make_fee_model(segment)` supplies a per-leg commission **callable** that backtesting.py
applies **inside** the simulation (`engine`, `wfo`, and the Backtester UI thread the segment + slippage
through; the Gross-vs-Net panel becomes a per-trade reconciliation). The impact is large: an EMA-crossover
that looked like **20.8% return / 0.79 Sharpe / 95% PSR** gross is revealed as **0.7% / 0.03 / 55%** after
~₹20k of real charges — the difference between "significant edge" and "destroyed by costs".

Also bundles the planning docs `modular history/ROADMAP_v7.1_trustworthy_core.md` and
`ROADMAP_v8_data_agent.md` (the upcoming autonomous data agent).

## v7.0.1 — Startup/navigation performance (2026-06-28)

Patch release. Opening the **Strategy & Indicator Plotter** or **Backtester** for the first time in a
session froze for ~6s because heavy libraries were imported at module top and therefore loaded during
the page switch: `backtesting` (+ `bokeh`, ~2.3s) and `pandas_ta` (~1.8s) via `strategy/compiler.py`,
and `quantstats` (+ matplotlib, ~4.9s) via `viz/charts.py`. All three are now **lazy-loaded** — they
import on first compile/run/tearsheet (under the existing spinners), not on navigation.

- `strategy/compiler.py`: `backtesting` + `pandas_ta` imported inside `_namespace()`.
- `viz/charts.py`: `quantstats` loaded on demand via `_qs_module()` / `quantstats_available()`.
- `backtest/engine.py` + `ui/pages/plotter.py`: `backtesting` imported at point of use.

Result: page-module import **6.08s → 0.91s**; no behavior change. 67 tests green; AppTest + real-data
drives verified.

## v7.0 — Feature Maturity (2026-06-28)

The v7 "Feature Maturity" milestone (see `modular history/ROADMAP_v7.md`), driven by a multi-agent
maturity audit: the Optimizer was *amateur* and the ML Pattern Finder *toy-ish* (it trained on **raw
absolute features** that don't generalize across instruments, with no out-of-sample test). v7 fixes
all three layers. **Phases A + B + C** complete; **67 passing tests**, parity unaffected.

**Phase A — normalized cross-asset feature library** (new no-code indicator types, so the builder, ML
finder and plotter all gain signals that mean the same thing on RELIANCE, NIFTY or any instrument):
- **Ratio to SMA** (`x / SMA(x,n)` — pick Volume for "volume vs its average"), **Distance from MA (ATR)**,
  **MA Slope (ATR)**, **Z-Score**, **Percentile Rank**, **Return (n-bar)** — each rendered in its own panel.
  Implemented via the registry (placement/guides + types/specs/vectorised helpers + codegen + compiler).
  Covered by `tests/test_features.py`.

**Phase B — ML rigor** (`ml/patterns.py` + `ui/pages/ml_finder.py`): the pattern finder now
- **defaults to the normalized features** and **z-scores any raw/absolute feature per-instrument**
  before bulk aggregation (each trade frame is tagged with its `Source`);
- mines rules on a **time-ordered holdout (70/30)** or **walk-forward k-fold** and scores them
  **out-of-sample**;
- promotes a rule only if it clears a **sample-size floor**, survives a one-sided binomial test vs the
  OOS baseline under **Benjamini–Hochberg FDR**, and keeps a **Wilson lower-bound** edge over baseline —
  everything weaker is shown as an "exploratory candidate" with the reason it failed. `tests/test_ml_rigor.py`.

**Phase C — optimizer validation** (`backtest/metrics.py`, `optimizer.py`, new `backtest/wfo.py`,
`viz/charts.py`, `ui/pages/backtester.py`):
- **Probabilistic & Deflated Sharpe** (Bailey/López de Prado) — DSR deflates the winner's Sharpe for the
  number of configurations tried; Optuna gains a "Probabilistic Sharpe (PSR)" objective;
- **Parameter-stability surface** — the grid `return_heatmap` (previously discarded) is surfaced as a
  1-D/2-D heatmap so you can see whether an optimum is a robust plateau or a fragile spike;
- **Walk-forward analysis** — anchored/rolling: re-optimise per in-sample window, trade frozen params on
  the next unseen window, stitch the OOS equity, and report **Walk-Forward Efficiency**;
- **Monte-Carlo bootstrap** — resample the trade sequence for P5/P50/P95 final-equity & worst-drawdown
  bands with a fan chart. `tests/test_optimizer_validation.py`.

(Supersedes the `v7.0-alpha` pre-release, which shipped Phase A only.)

## v6.1 — Chart Redesign (2026-06-27)

The Plotly backtest chart was "messy" because a type-blind loop dumped **every** indicator —
including oscillators (RSI/ADX/Stochastic/MACD on 0–100 / ~0 scales) — onto the single price
axis. A multi-agent debate concluded: **keep Plotly, fix the design** (Streamlit's `st.bokeh_chart`
is a no-op here, and a pivot would carry the same flaw at far higher cost). Fixes:

- **Overlay vs panel routing** — price-scale indicators (SMA/EMA/WMA/ALMA/VWAP/Bollinger/
  Supertrend/Keltner/Donchian/PSAR) stay overlaid on the candles; own-scale oscillators each get
  their **own stacked sub-panel** with guide lines (RSI 30/70, Stoch 20/80, ADX 25, MACD zero).
  Driven by a single `config.INDICATOR_PLACEMENT` + `models.classify_columns`.
- **Readable & fast** — range-scaled signal markers (not fixed-%), WebGL (`Scattergl`) traces,
  candle downsampling beyond 8,000 bars, intraday range-breaks (collapse overnight/weekend gaps),
  `hovermode='x'` + horizontal legend.
- **Optional "Pro chart"** — a checkbox embeds backtesting.py's **native Bokeh** plot (price +
  indicators + equity + drawdown + trades, auto-downsampled) via the proven `file_html` embed —
  the one genuine Bokeh win, captured without pivoting the owned Plotly charts.

41 passing tests (3 new chart-layout tests + the native-Bokeh render); verified live in-browser.

## v6.0 — Audit Hardening, Speed & Multi-Format Saving (2026-06-27)

Built on v5. A user-reported slowness prompted a **multi-agent audit** that found (and this
release fixes) several real bugs, plus performance work and CSV/Parquet saving. **37 passing
tests** (parity still byte-exact).

### Performance — tab switching / search lag
- Instrument **master list** is now a shared `cache_resource` singleton + cached in session_state
  (no 53 MB deep-copy or "Loading…" flash per rerun), the asset-class classifier is **vectorised**
  (3.0s → 0.3s), and the list is cached **on disk for 24h** (startup ~10s → ~0.8s).
- The instrument **selector** no longer re-scans all ~141k rows on every keystroke (per-class
  slices precomputed once) — search keystroke ~90ms → ~33ms.
- `PRAGMA journal_mode=WAL` set once (not per DB connection); resample vectorised (~40× faster).

### Bug fixes (from the audit)
- **ML Pattern Finder** crashed on every run (read `Return [%]` instead of the per-trade
  `ReturnPct`) — fixed; outputs now labelled in-sample/exploratory.
- **Short trailing stops never ratcheted** (signed position size) and the **"Tighten Trailing
  Stop" zone did nothing** — both fixed; also fixed a latent crash (`position.entry_price`).
- **Charges panel double-counted** the engine commission and mislabeled gross — now reconstructs
  true commission-free gross so statutory charges are the only cost layer.
- **Optuna** fed floats into integer params (silent failed trials, fake "best") — now uses
  `suggest_int` for integer ranges and errors if no valid configuration is found.
- **Presets** silently dropped position sizing (size type / per-trade ₹ / lot) — now round-tripped.
- Year-wise **drawdown** reported ~0% (min vs max), volume-less charts, and a mtime-based dataset
  hash — all fixed; data-quality gate now enforced inside the engine.

### Corporate-actions download crash
- Downloading an equity with a split/bonus crashed on pandas ≥ 3 (`int64` Volume × float
  multiplier). Fixed by widening OHLCV to float before adjustment. Added the previously-missing
  corporate-actions test suite.

### CSV + Parquet saving
- New **Download Save Format** setting (Parquet / CSV / **Both**, default Both) and an optional
  **separate CSV folder**. Every download page now exposes **both** a Parquet and a CSV folder
  input, and states exactly what is saved where.

---

## v5.0 — Honest Numbers (2026-06-26)

Built on the v4 modular package (`modular history/`). This release makes every reported number
**trustworthy** — validated out-of-sample, charged with real India statutory costs, and gated on
data quality — plus institutional reporting via QuantStats. Driven by a multi-agent specialist +
quant review (`modular history/ROADMAP_v5.md`).

### Honest results
- **Out-of-sample validation (#1):** the optimizer now tunes on the in-sample first 70% and
  reports the **honest out-of-sample** result on the held-out tail, with an In-Sample vs
  Out-of-Sample comparison + degradation % and an explicit overfitting warning.
- **Data-quality gate (#3):** `quality.validate()` is now enforced before every backtest (single
  + batch worker) — blocks broken data (high<low, dup timestamps), warns on marginal, stored per run.

### ₹-accurate costs
- **Real India charge engine (#2):** a Decimal post-trade pass itemising STT / stamp / exchange /
  SEBI / brokerage / 18% GST per leg by segment (Equity Intraday / Delivery / Futures), shown as a
  Gross-vs-Net P&L panel with a per-charge breakdown.

### Reporting depth
- **QuantStats (#4):** institutional HTML tearsheet + VaR/CVaR/Kelly/volatility risk block behind
  an Advanced expander (intraday equity resampled to daily to avoid inflated Sharpe/CAGR).
- **Surfaced buried metrics (#5):** Profit Factor, Expectancy, SQN, Buy & Hold — already computed
  by backtesting.py but previously hidden — now in tiles, the batch table and the DB.
- **Results leaderboard (#6):** compare runs side-by-side with overlaid equity curves and
  plain-language 🟢🟡🔴 health verdicts (replaces the raw JSON dump). Equity curves are persisted.

### Correctness fixes
- **Trailing stop (#7):** now triggers **intrabar** (Low/High) instead of on Close — and fixes a
  latent v3 crash (`position.entry_price` does not exist in backtesting.py, so trailing stops were
  broken in the original).
- **Resampling:** carries Dividend/Rights cashflows into higher timeframes (#8) and anchors bins
  per trading session so no bar bridges the overnight gap (#10).
- **Reproducibility hashes (#9):** dataset / config / strategy / code hashes stored on every run.
- **Batch** relabeled as *independent single-asset runs* (not a combined portfolio).

### Verified
- pytest 18/18 (parity still byte-exact); Streamlit AppTest renders all 13 pages and runs a
  backtest through the UI (21 metrics); deep flows (plotter/builder/settings/optimizer-IS-OOS) green.

---

## v4.0 — Modular Edition (2026-06-25)

A full architectural refactor of the single-file `upstox_app.py` into a modular, faster, tested
package under `modular history/`. **No feature removed; behaviour preserved** (numeric parity
verified). The original v3 app is retained at the repo root for reference.

### Architecture
- Split the 3,207-line monolith into 52 focused modules: `config`, `core/` (db, settings,
  logging, cache), `data/`, `brokers/`, `strategy/`, `backtest/`, `ml/`, `viz/`, `ui/` (+ one
  `render(ctx)` module per page). Thin `app_main.py` entry. See `modular history/ARCHITECTURE.md`.
- Backend modules never import Streamlit, so they run inside multiprocessing workers and tests.
- Single database layer and a single cached settings accessor (replacing ~20 inline connections
  and ~6 ad-hoc settings reads).

### Performance ("superfast")
- Vectorised the slow per-bar indicators — ALMA, Linear-Regression Slope, R-Squared — replacing
  per-window `rolling().apply()`. Proven **numerically identical** to the originals
  (`tests/test_parity.py`).
- Bytecode-cached strategy compilation (no re-parsing each run / optimiser trial).
- Cached settings, instrument master list, and data-file loads.
- Vectorised trade-log enrichment (removed per-row Python loops).

### Fixes
- Multi-output indicators (Supertrend, Stochastic, Keltner, Donchian) are now selectable on the
  Plotter and ML pages (the monolith only exposed MACD & Bollinger there).
- Recovery scan now parses both `{symbol}_{tf}_{from}_{to}` and `..._from_to_to` filename formats.
- Optimizer "Equity Final" maximise metric mapped to the correct backtesting.py key.
- Stats table no longer emits an Arrow/Timedelta serialization warning.
- Cache layer no longer pulls Streamlit into worker/test processes.

### Enhancements (nothing removed)
- Local tools (Backtester, Strategy Builder, Settings, Converter, Logs, Results, ML) now work
  **without** a broker login; only live downloaders / options chain require authentication.
- Structured rotating logs; a non-blocking data-quality report.
- File-by-file build & verification index (`modular history/modular.json`).

### Verified
- `pytest` unit suite + parity harness green.
- Streamlit AppTest renders all 13 pages and runs a backtest through the UI.
- Live broker paths verified end-to-end (master list, daily/1-min downloads with corporate
  actions, options expiries → contracts → historical candles).

---

## v3.3 — Metrics & Plotter Update (2026-06-21)
- Fixed 90% drawdown bug by switching default position sizing to Fixed Value.
- Added year-wise CAGR & drawdown details.
- Added explicit Start/End date and Initial Capital metrics to the single backtest.
- Renamed Signal Inspector to "Strategy & Indicator Plotter".

## v3.2 / v3.1 / v3.0 — The Realism Update
- True-realism execution: corporate-action accrual (T-1 holdings, no phantom cash), slippage /
  spread penalty, fixed position sizing, bankruptcy guard.
- Deep analytics: trade inspector, year-wise breakdown, annualised CAGR & starting capital.
- Persistent batch backtesting to SQLite.
- Async download engine, Upstox corporate-actions sanitisation, 130+ pandas-ta indicators,
  no-code optimizer, advanced range zones, regime filters, isolated `uv` Python 3.12 env.

## v1.0 (2026-05-07)
- Initial release: multi-broker historical data downloader.
