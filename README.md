# QuantDesk v10.4.0

QuantDesk is a local Python research terminal for Indian equities, indices, futures, and options. It downloads and stores market data, builds strategies without writing strategy code, backtests them with dated NSE and BSE charges, and can send the same strategy to [OpenAlgo](https://github.com/marketcalls/openalgo) for analyzer (paper) or live execution.

QuantDesk owns research, data, backtesting, optimization, and the Streamlit UI. OpenAlgo owns broker login and order routing. QuantDesk does not import the OpenAlgo package. It talks to a local OpenAlgo server over HTTP `POST /api/v1`.

**Start here if you just want to use the app:** [Windows desktop installer](docs/WINDOWS_DESKTOP.md) · [5-minute beginner setup](docs/QUICKSTART_BEGINNER.md)

**Also useful:** [end-to-end walkthrough](docs/WALKTHROUGH.md) · [Docker desktop and VPS](docs/DOCKER.md) · [v10.4.0 release notes](docs/RELEASE_NOTES_v10_4.md) · [changelog](CHANGELOG.md)

## Version on this branch

| What | Value in this tree |
|---|---|
| Docs target | v10.4.0 (this README, the walkthrough, and the release notes) |
| Last git tag | `v9.0` (this branch does not create the v10.4.0 tag) |
| Installed package | **`10.4.0`** in [`pyproject.toml`](pyproject.toml) and [`quantdesk/__init__.py`](quantdesk/__init__.py) |

`tests/test_live_bridge.py` asserts `__version__ == "10.4.0"`. `install.bat`, `run.bat`, and `run_with_openalgo.bat` print v10.4.0. A git tag and a GitHub Release are still a separate step. v10.3 notes stay in [docs/RELEASE_NOTES_v10_3.md](docs/RELEASE_NOTES_v10_3.md). v10.2 notes stay in [docs/RELEASE_NOTES_v10_2.md](docs/RELEASE_NOTES_v10_2.md). v10.1 notes stay in [docs/RELEASE_NOTES_v10_1.md](docs/RELEASE_NOTES_v10_1.md). v10 notes stay in [docs/RELEASE_NOTES_v10.md](docs/RELEASE_NOTES_v10.md).

## What changed in 10.4.0

Shipped from [#18](https://github.com/gauravrakhecha/historytester/pull/18). The 10.3.0 research terminal below is unchanged in charges, options premiums, the robustness panel, the Pine Script engine, the OpenAlgo gateway, the data lake, the portfolio backtester, and order routing.

- **Research Lab.** Market DNA profiler (Hurst, variance ratio, lag autocorrelation, volatility clustering, ATR compression, time-of-day edge, skew/kurtosis) with a cost-hurdle strategy recommender. Flash-trend, volatility-expansion, gap-and-go, and exhaustion detectors snapshot zero-lookahead pre-event vectors into DuckDB `pattern_runs` / `pattern_vectors` under gitignored `datalake/`. Analog search uses cosine or Euclidean similarity, with regime slices and stress tests. Promotion requires purged/embargoed walk-forward, Deflated Sharpe, and BH-FDR.
- **Underlying-Driven F&O Backtester.** Entries, SL, target, and trailing SL are evaluated on the underlying index in points, percent, or ATR, with optional dual-mode derivative hard stop or time exit. Fills use real expired option candles or real futures candles aligned to underlying timestamps. Missing contracts are skipped with a warning. Modelled / Black-Scholes premiums are rejected. The ledger records underlying and derivative prices plus India F&O lots and charges.
- **Sidebar.** Navigation now has 21 pages.

Details: [docs/RELEASE_NOTES_v10_4.md](docs/RELEASE_NOTES_v10_4.md) and [docs/WALKTHROUGH.md](docs/WALKTHROUGH.md).

## What changed in 10.3.0

Shipped from [#17](https://github.com/gauravrakhecha/historytester/pull/17). The 10.2.0 research terminal below is unchanged in charges, options premiums, the robustness panel, the Pine Script engine, the OpenAlgo gateway, and order routing.

- **Data Lake.** New sidebar page. Instruments are keyed by ISIN. Symbol aliases cover renames and dual NSE/BSE listings. Delisted names stay in the lake. Bars live in partitioned Parquet under gitignored `datalake/` and are queried through DuckDB. Ingest accepts QuantDesk Parquet/CSV, NSE/BSE Bhavcopy CSVs, and files already downloaded through the Upstox/OpenAlgo adapters. Corporate actions produce backward-adjusted OHLCV. Named universes support optional point-in-time dates.
- **Portfolio Backtester.** New sidebar page. Shared cash, max concurrent positions, equal-weight / fixed ₹ / ATR sizing, daily / weekly / monthly / signal rebalance, and sector caps. Ranking models, compiled Strategy Builder signals, and Pine scores are supported. Circuit-limit filters, volume-participation caps, min turnover, and the India charge model apply on fills. The page shows equity and drawdown, CAGR, Sharpe, Sortino, Calmar, win rate, turnover, exposure, monthly returns, attribution, and a trade-ledger CSV.
- **Sidebar.** Navigation now has 19 pages.

Details: [docs/RELEASE_NOTES_v10_3.md](docs/RELEASE_NOTES_v10_3.md) and [docs/WALKTHROUGH.md](docs/WALKTHROUGH.md).

## What changed in 10.2.0

Shipped from [#16](https://github.com/gauravrakhecha/historytester/pull/16). The 10.1.0 research terminal below is unchanged in charges, options premiums, the robustness panel, the OpenAlgo gateway, and order routing.

- **Pine Script Editor.** New sidebar page. Write or paste a Pine Script v5/v6-style indicator, validate it live with line-numbered errors, inspect detected inputs and plot series, preview sample outputs, and save, load, or delete local scripts. User scripts stay in gitignored `pine_scripts/`. Built-in examples are generic only: Dual EMA Cross, Generic Adaptive MA, RSI Momentum Oscillator, and Pivot Breakout.
- **Sandboxed engine.** Scripts run through a lexer, parser, and AST evaluator. QuantDesk never calls Python `eval()` or `exec()` on user script text. The supported subset includes `indicator()`, `input.*`, history, `var`/`:=`, `if`/`else`, `=>` helpers, `ta.*`, `math.*`, `plot`, and `plotshape`.
- **Strategy Builder and backtests.** Pro Mode can add a **Pine Script** indicator. Numeric inputs become UI controls and optimizer parameters. Plot and plotshape series become rule columns. `overlay=true` draws on the price chart; `overlay=false` uses a lower panel. The same indicator works in Plotter, Backtester, Optimizer, Chart Backtester, and preset save/load.

Details: [docs/RELEASE_NOTES_v10_2.md](docs/RELEASE_NOTES_v10_2.md) and [docs/WALKTHROUGH.md](docs/WALKTHROUGH.md).

## What changed in 10.1.0

Shipped from [#13](https://github.com/gauravrakhecha/historytester/pull/13) and [#14](https://github.com/gauravrakhecha/historytester/pull/14). The 10.0.0 research terminal below is unchanged in charges, options premiums, the robustness panel, and order routing.

- **Upstox master contract.** Upstox and OpenAlgo instrument lists load the public `complete.json.gz` file. Per-exchange files are used only when that file is unavailable. `NSE_COM` and rows without an instrument key or symbol are dropped, duplicates collapse on `instrument_key`, and every label carries a segment badge (`RELIANCE [NSE_EQ]`). The disk cache lasts 24 hours. **Master Data Downloader** and **Data Hub & OpenAlgo** show the valid count, last update, source, and a **Refresh Master Contract** button.
- **Options Chain (Upstox).** The underlying selector lists only names that have CE/PE contracts in the master, and opens on **NIFTY** (then BANKNIFTY, then SENSEX).
- **Local Data Converter.** The completion line reports how many unique output files were written and how many source files landed on the same output.
- **Backtest Results.** New runs store gross return separately from the charge-inclusive net return, plus `trades_json` and the equity curve (including options runs). Legacy rows that stored the already-net engine return as gross are reconciled on the page. Each run has its own equity chart and an **India Tax Breakdown (CSV)** download.
- **Live Monitor.** Once an API key is set, the telemetry caption beside the OpenAlgo endpoint shows the connected broker name and Paper, Live, or Offline. The badge is read-only. Paper, alert-only, and live confirmation are unchanged.
- **OpenAlgo historical-data gateway.** With OpenAlgo selected, Single, Master, and Bulk downloaders read the connected broker's intervals from `POST /api/v1/intervals` and search symbols with `POST /api/v1/search`. History uses that row's `symbol` and `openalgo_exchange`. The sidebar and Data Hub show `Connected` or `Offline`, the broker name, and `Live`, `Paper (Analyzer)`, or `Unknown`, plus **Open OpenAlgo Login** (`{host}/auth/login`) and **Check Connection**. The API key stays out of the status line. An empty search or an unreachable host keeps the cached master list. A missing interval list keeps the existing default interval controls. Native Upstox, Zerodha, and Dhan fetchers are unchanged, including Upstox expired-option candles. This path does not place, modify, or cancel orders, and it does not toggle analyzer mode.

Details: [docs/RELEASE_NOTES_v10_1.md](docs/RELEASE_NOTES_v10_1.md) and [docs/WALKTHROUGH.md](docs/WALKTHROUGH.md).

## What shipped in 10.0.0 (since tag v9.0)

The v9.0 terminal (builder, charts, data hub, live bridge) is still here. Since tag `v9.0`, `main` adds:

- Dated India charge schedules and broker presets edited in Settings, including **BSE Futures** and **BSE Options** for SENSEX and BANKEX.
- An editable pre-1 Oct 2024 BSE option exchange overlay. Those rows are OpenAlgo's figures and are **unverified** in this repository until you edit them.
- Dated lot size, expiry weekday, and strike step tables for NIFTY, BANKNIFTY, FINNIFTY, SENSEX, and BANKEX, plus a Settings instrument grid.
- **Execute on options**: index or futures signals filled on expired option premiums, with options walk-forward on the same anchored and rolling windows.
- A robustness panel on every grid and Optuna run, gated by Settings thresholds.
- One strategy definition shared by backtest, analyzer paper, and live, with a paper-versus-backtest report (slippage, latency, missed signals).
- One in-process OpenAlgo client, `OpenAlgoAdapter`, written against OpenAlgo **2.0.4.2**. Account-wide `POST /api/v1/closeposition` is refused.

Details and the audit caveats for 10.0.0 are in [docs/RELEASE_NOTES_v10.md](docs/RELEASE_NOTES_v10.md) and [docs/WALKTHROUGH.md](docs/WALKTHROUGH.md).

## Architecture

```mermaid
flowchart LR
    subgraph acquire [Data]
        U["Upstox OAuth and options API"]
        OA["OpenAlgo REST /api/v1"]
    end
    subgraph research [QuantDesk]
        ST["Parquet and SQLite"]
        SB["Strategy builder"]
        BT["Backtest, charges, optimizer, walk-forward"]
        UI["Streamlit UI"]
    end
    subgraph exec [OpenAlgo]
        AD["OpenAlgoAdapter"]
        PAPER["Analyzer paper"]
        LIVE["Live, only after confirmation"]
    end
    U --> ST
    OA --> ST
    ST --> SB --> BT --> UI
    SB --> AD
    AD --> PAPER
    AD --> LIVE
```

- UI modules live under `quantdesk/ui/`. Strategy, backtest, risk, costs, data, ML, and chart helpers do not import Streamlit.
- The shell is [`app_main.py`](app_main.py). It draws the sidebar and dispatches one `render(ctx)` page.
- Compiled strategies pass `validate_preset()` and `assert_safe_ast()` before `exec`. Custom formulas pass `assert_safe_formula()`.
- India charges from `quantdesk/costs/india.py` are applied inside the backtest, not only on a report after the fact.

## The 21 pages

The sidebar radio is the navigation. Labels below are the radio labels in `quantdesk/ui/components.py`. Broker pages stop with an authentication notice until Upstox or OpenAlgo is connected. The other pages run with no login.

| Radio label | Module | Needs login |
|---|---|---|
| Master Data Downloader | `quantdesk/ui/pages/master_downloader.py` | Yes |
| Single Instrument Data | `quantdesk/ui/pages/single_instrument.py` | Yes |
| Bulk Data Downloader | `quantdesk/ui/pages/bulk_downloader.py` | Yes |
| Options Chain (Upstox) | `quantdesk/ui/pages/options_chain.py` | Yes |
| Local Data Converter | `quantdesk/ui/pages/local_converter.py` | No |
| Download Logs | `quantdesk/ui/pages/download_logs.py` | No |
| Data Hub & OpenAlgo | `quantdesk/ui/pages/data_hub.py` | No (top-up needs a login) |
| Data Management | `quantdesk/ui/pages/data_management.py` | No |
| Data Lake | `quantdesk/ui/pages/data_lake.py` | No |
| Research Lab | `quantdesk/ui/pages/research_lab.py` | No |
| Settings | `quantdesk/ui/pages/settings.py` | No |
| Strategy Builder | `quantdesk/ui/pages/strategy_builder.py` | No |
| Pine Script Editor | `quantdesk/ui/pages/pine_editor.py` | No |
| Strategy & Indicator Plotter | `quantdesk/ui/pages/plotter.py` | No |
| Backtester | `quantdesk/ui/pages/backtester.py` | No |
| Portfolio Backtester | `quantdesk/ui/pages/portfolio_backtester.py` | No |
| Underlying F&O Backtester | `quantdesk/ui/pages/underlying_fo.py` | No |
| Chart Backtester (Terminal) | `quantdesk/ui/pages/chart_terminal.py` | No |
| Backtest Results | `quantdesk/ui/pages/results.py` | No |
| Live Monitor & Deploy | `quantdesk/ui/pages/live_deploy.py` | No (orders need OpenAlgo) |
| ML Pattern Finder | `quantdesk/ui/pages/ml_finder.py` | No |

On-page headings sometimes differ from the radio label (for example Data Management is titled "Backup & Recovery", and Download Logs is titled "Download History Log"). The walkthrough uses the radio label and the heading you will see.

## Prerequisites

- Python **3.11 or newer** (`requires-python` in `pyproject.toml`). The audit run used Python 3.12.3.
- A broker session only when you download from Upstox or OpenAlgo, or when you send paper or live orders.
- For paper or live orders: OpenAlgo Web or OpenAlgo Desktop listening on the host you type (the sidebar default is `http://127.0.0.1:5000`).
- Optional Windows helpers: `install.bat`, `run.bat`, `install_openalgo.bat`, `run_with_openalgo.bat`.

Runtime dependencies are in [`requirements.txt`](requirements.txt) and match the `[project].dependencies` list in `pyproject.toml`. Test extras are in [`requirements-dev.txt`](requirements-dev.txt) (`pytest`, `pytest-timeout`). Flask is optional: `pip install -e ".[openalgo]"`.

## Install and launch

```bash
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
streamlit run app_main.py
```

The app listens on port 8501 by Streamlit's default. Windows one-click scripts:

```bat
install.bat
run.bat
```

Beginner Docker setup (click icons, no commands): [docs/QUICKSTART_BEGINNER.md](docs/QUICKSTART_BEGINNER.md). Double-click `Install-QuantDesk.bat` on Windows or `Install-QuantDesk.command` on a Mac. Technical Docker notes: [docs/DOCKER.md](docs/DOCKER.md).

Headless entry point after an editable install:

```bash
pip install -e ".[openalgo]"
python -m quantdesk.live.signal_runner --help
```

The CLI default mode is `alert_only`. It does not send orders until you pass `--mode sandbox` or `--mode live` (live also needs `--live-confirmed`).

Put Upstox and OpenAlgo credentials in a gitignored `.env` at the repository root, or type them in the sidebar. Never commit `.env`. `quantdesk/config.py` loads that file only. It does not read a parent directory's `.env`. The default Parquet folder is `QUANTDESK_DATA_DIR` when set, otherwise `<repo>/data`.

## Settings without code changes

Settings is the place to change research defaults. Empty stored JSON means the built-in seeds.

| Section | What you can change |
|---|---|
| Backtesting defaults | Flat commission fraction, slippage fraction, margin, capital, plot and data folders, CSV/Parquet format |
| India transaction charges | Dated statutory schedules and broker presets for every segment, including BSE Futures and BSE Options |
| BSE option exchange history | Exchange-rate rows that replace only the BSE exchange charge between two dates |
| Trading rules | Session clocks, square-off, option defaults, optimizer and walk-forward defaults, Kelly warmup, quality and ML gates, paper/live limits, premium folder, extra holidays, robustness thresholds |
| Instrument reference | Lot, expiry weekday, strike step, tick, freeze, session, square-off, and charge segment per underlying. Add a symbol such as MIDCPNIFTY with **Add row** |
| Import / export | JSON of all four parts, CSV of the instrument table and of the rate grid |

**Export all settings JSON** omits API keys, tokens, passwords, and broker host URLs. Import ignores those keys and does not delete ones already stored. Covered by `tests/test_trading_rules_settings.py`.

What stays in code, on purpose, is listed in [docs/trading-rules-settings.md](docs/trading-rules-settings.md): the charge formula (what GST is applied to), the embedded seed tables, the published NSE holiday file (Settings can add holidays, not delete published ones), ATM rounding, and the rule that a weekday expiry is not moved when that day is a holiday.

The Backtester widgets use the same bounds Settings validates: Optuna trials 1–5000, walk-forward windows 2–24, and an out-of-sample fraction 0.05–0.9. A saved value inside those bounds renders on the page.

The instrument grid keeps two verification fields. **OpenAlgo status** is the flag from the OpenAlgo tables. **QuantDesk verified** is a checkbox you set. Saving the grid does not copy the OpenAlgo flag into QuantDesk's date-specific circular check.

## Indian charges and derivatives

Charge segments in `quantdesk/costs/india.py`:

`Equity Intraday`, `Equity Delivery`, `Futures`, `Options`, `BSE Futures`, `BSE Options`.

Two statutory schedules ship in the seed: `pre-2026-04-01` (effective from `1900-01-01`) and `2026-04-01`. From 2026-04-01, futures STT on the sell is 0.05% and options STT on the sell premium is 0.15%. NSE `Futures` and `Options` rows are unchanged by the BSE work.

`SENSEX` and `BANKEX` select `BSE Options`. `SENSEX Futures` and `BANKEX Futures` select `BSE Futures`. From 1 Oct 2024 the BSE index-option exchange charge on the statutory schedule is ₹3,250 per crore of premium (0.000325), from BSE notice 20240927-37. Index futures exchange charge on that row is nil. Brokerage presets are Zerodha and Upstox. Those brokerage figures were not re-read against a BSE-specific broker page.

Earlier BSE exchange slabs live in `bse_option_schedules` (Settings → BSE option exchange history). They are seeded from OpenAlgo Python SDK 2.4.1 and are **unverified** here. An empty list turns the overlay off. Dates before 2020-07-01 are not in the overlay, so they use the BSE exchange rate on the statutory schedule (₹3,250 per crore).

Lot size, expiry weekday, and strike step: `quantdesk.costs.reference`. QuantDesk marks a lookup `verified` only when `_verification` in that module names a circular this project read for that date. OpenAlgo's own status can be `verified` while QuantDesk's status is `unverified`. The seed has 43 lot rows, 32 expiry rows, and 8 strike rows. OpenAlgo marks every lot and expiry row verified, and 6 of 8 strike rows verified. That is OpenAlgo's flag, not QuantDesk's. Read [docs/bse-charges-and-reference.md](docs/bse-charges-and-reference.md) before treating a number as checked.

The reference rows are adapted from the MIT-licensed OpenAlgo Python SDK 2.4.1 tables. Copyright (c) 2024-2026 Rajandran R. The permission notice is in the `reference.py` module docstring. QuantDesk itself stays AGPL-3.0-or-later.

## Options backtests

Turn on **Execute on options** in the Strategy Builder or the Backtester. The compiled strategy supplies entry and exit times on the index or futures file. Fills are the open of an expired option contract (nearest weekly with `min_days` left, ATM/ITM/OTM, lot from the reference table, India charges including BSE). The position is flat at the square-off clock (default 15:15). Premiums are Parquet under `SYMBOL/YYYY-MM-DD/{strike}CE.parquet`.

**Sync expired premiums** runs only after that button click, and only with an Upstox session already open. The token is not written into the page error text.

Walk-forward on that path uses the same **Anchored** / **Rolling** control. The purge gap is the longer of the exit time stop and the square-off, so a trade does not cross an in-sample / out-of-sample split. The index optimizer is not used while Execute on options is on.

See [docs/options-premium-backtests.md](docs/options-premium-backtests.md).

## OpenAlgo paper and live

The OpenAlgo execution adapter is `OpenAlgoAdapter` in `quantdesk/execution/openalgo_adapter.py`, written against OpenAlgo **2.0.4.2** (REST `/api/v1`). `OpenAlgoClient` is a subclass kept for older callers. Every in-process OpenAlgo HTTP call goes through it.

- `POST /api/v1/closeposition` is refused. Symbol exits use `close_position(symbol=...)`.
- Analyzer status is read with the API key only. QuantDesk does not call `/api/v1/analyzer/toggle`.
- Paper cycles (`run_analyzer_paper`) send orders only when the account is **already** in analyzer mode.
- Live Monitor defaults to **Paper (Analyzer)** (`sandbox`). **Alert only** sends no order. **Live** stays disabled until you check `live_confirmed`.
- The standalone script exporter reads `OPENALGO_API_KEY` from the environment. It does not embed the key.
- The same `build_strategy_code` strategy is used for backtest, paper, and live (`quantdesk/strategy/shared.py`). **Compare paper fills with backtest** reports slippage, latency, and missed signals.

A failed analyzer probe is labeled **Unknown**, a failed ping **Error**, and an unreachable host **Unreachable**. **Live** is shown only when the analyzer read explicitly reports live mode. Paper orders still require analyzer mode to be confirmed.

The sidebar and Data Hub also draw a one-line status (`Connected · broker · Paper (Analyzer)`, or `Offline` / `Live` / `Unknown`) and a **Open OpenAlgo Login** link to `{host}/auth/login`. **Check Connection** reruns the probe and refreshes the interval cache. The API key is omitted from that line. Historical downloads through the same host are described under [What changed in 10.1.0](#what-changed-in-1010).

Do not point this app at a live broker account until you have read the [safety checklist](docs/WALKTHROUGH.md#live-safety-checklist).

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest tests/ -q
python tests/verify_app.py
```

`python -m pytest tests/` on 2026-12-24, Python 3.12.3, package 10.4.0: **378 passed, 67 skipped, 0 failed**. The 10.3.0 run on 2026-12-23 was **357 passed, 67 skipped, 0 failed**. Every skip is `sample CSV not present; set QUANTDESK_TEST_CSV`. The default path in `tests/conftest.py` is a maintainer Windows file that is not in the git tree. `tests/verify_app.py` rendered all 21 pages with no login and completed the scripted **Run Backtest** click after a local sample dataset was logged. That button is drawn only after a dataset exists and a strategy has been compiled.

`tests/test_downloader.py` is part of the suite and passed in this environment. Ignore it only if asyncio socketpair is blocked (some locked-down Windows hosts).

Some chart tests set `NUMBA_CACHE_DIR` because a dependency may write a Numba cache. QuantDesk itself does not import Numba. Set that variable if a restricted environment cannot write the default cache directory.

## Layout

```
app_main.py                 Streamlit shell
pyproject.toml              package metadata 10.4.0, package data, optional [openalgo], quantdesk-live
quantdesk/config.py         paths and defaults
quantdesk/core/             db, settings, logging, settings import/export
quantdesk/costs/            India charges, reference tables, instrument rows, trading rules
quantdesk/data/             loader, catalog, quality, holidays, option premiums, data lake
quantdesk/brokers/          Upstox, OpenAlgo, and legacy Zerodha/Dhan fetchers
quantdesk/strategy/         builder models, 32 indicator types, Pine engine, compiler, export
quantdesk/research/         Market DNA, event forensics, pattern store, analogs, guardrails
quantdesk/backtest/         engine, optimizer, walk-forward, options premiums, robustness, portfolio, underlying F&O
quantdesk/execution/        OpenAlgoAdapter and analyzer paper report
quantdesk/live/             risk guard and signal runner
quantdesk/ui/pages/         one module per page, plus settings_rules.py
tests/                      unit tests and Streamlit AppTest checks
docs/                       walkthrough, release notes, charge and options notes
```

The sidebar broker radio is **Upstox** or **OpenAlgo** only. Zerodha and Dhan candle fetchers remain in `quantdesk/brokers/` for the downloader registry. They are not a sidebar choice.

There are **32** entries in `INDICATOR_TYPES`. Twenty-seven are classic or normalized indicators. The custom blocks are Series Math, Rolling Stat, Bar Shift, Custom Formula, and Pine Script. The Pine Script Editor page writes, validates, and saves Pine v5/v6-style indicators that plug into Strategy Builder, Plotter, Backtester, Optimizer, and Chart Backtester. Five starter templates ship in `quantdesk/strategy/templates.py`: Golden Cross, RSI Oversold Bounce, Bollinger Breakout, Supertrend + Volume Surge, and Intraday MIS Pullback.

Charting uses vendored `openalgo-charts` **2.7.5** (Apache-2.0) under [`quantdesk/viz/assets/openalgo-charts/`](quantdesk/viz/assets/openalgo-charts/). The terminal replay controls are Start, Play/Pause, and Step, at 1x, 5x (the selected default), 15x, and 50x.

## License

QuantDesk is licensed under the GNU Affero General Public License v3.0 or later. The text is [`LICENSE`](LICENSE). `pyproject.toml` declares `AGPL-3.0-or-later`.

If you modify QuantDesk and distribute it, or run a modified version as a network service for other users, the AGPL requires you to offer the corresponding source under the same license. The project also describes a separate commercial licence for closed deployments. That offer is in [CONTRIBUTING.md](CONTRIBUTING.md) and is not a term of the AGPL text itself. Contact the maintainer named there.

Source files do not carry per-file license headers. The repository `LICENSE` file is the license.

Third-party notices:

- `openalgo-charts` 2.7.5, Apache-2.0, `LICENSE` and `NOTICE` kept in the vendored folder.
- Embedded index reference rows, MIT, OpenAlgo Python SDK 2.4.1, Copyright (c) 2024-2026 Rajandran R. Notice kept in `quantdesk/costs/reference.py`.

## More documents

- [docs/WALKTHROUGH.md](docs/WALKTHROUGH.md) — page-by-page use
- [docs/QUICKSTART_BEGINNER.md](docs/QUICKSTART_BEGINNER.md) — 5-minute setup for people who only use apps
- [docs/DOCKER.md](docs/DOCKER.md) — Docker image, published GHCR package, and VPS deploy with HTTPS and auth
- [docs/RELEASE_NOTES_v10_4.md](docs/RELEASE_NOTES_v10_4.md) — text for the v10.4.0 GitHub release
- [docs/RELEASE_NOTES_v10_3.md](docs/RELEASE_NOTES_v10_3.md) — text for the v10.3.0 GitHub release
- [docs/RELEASE_NOTES_v10_2.md](docs/RELEASE_NOTES_v10_2.md) — text for the v10.2.0 GitHub release
- [docs/RELEASE_NOTES_v10_1.md](docs/RELEASE_NOTES_v10_1.md) — text for the v10.1.0 GitHub release
- [docs/RELEASE_NOTES_v10.md](docs/RELEASE_NOTES_v10.md) — text for the v10.0.0 release
- [CHANGELOG.md](CHANGELOG.md) — history from earlier tags through 10.4.0
- [docs/bse-charges-and-reference.md](docs/bse-charges-and-reference.md)
- [docs/trading-rules-settings.md](docs/trading-rules-settings.md)
- [docs/options-premium-backtests.md](docs/options-premium-backtests.md)
- [ARCHITECTURE.md](ARCHITECTURE.md) · [STATUS.md](STATUS.md) · [CONTRIBUTING.md](CONTRIBUTING.md)

Nothing in this repository is financial advice. Backtests are simulations. Live orders are real money and stay off until you confirm them.
