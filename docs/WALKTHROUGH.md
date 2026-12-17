# QuantDesk walkthrough

A page-by-page guide to the Streamlit app on `main`. Radio labels match `NAV` in `quantdesk/ui/components.py`. Headings in quotes are the titles the page draws, which are sometimes longer than the radio label.

This guide matches the code. It does not invent results. Where a number is a seed default, it is the default in `quantdesk/costs/trading_rules.py`, `quantdesk/costs/india.py`, or `quantdesk/config.py`.

The docs call this feature set v10. The installed package version is still **9.0.0**. See [RELEASE_NOTES_v10.md](RELEASE_NOTES_v10.md).

Related notes:

- [bse-charges-and-reference.md](bse-charges-and-reference.md)
- [trading-rules-settings.md](trading-rules-settings.md)
- [options-premium-backtests.md](options-premium-backtests.md)

## 1. Install and launch

Requirements: Python 3.11 or newer, and the packages in `requirements.txt`.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
streamlit run app_main.py
```

On Windows, `install.bat` then `run.bat` does the same with `uv` and prints a v9.0 banner. That banner follows the package version, not this document's title.

Open the URL Streamlit prints (port 8501 unless you change it). You should see a sidebar titled **Broker Setup** and a **Navigation** radio with 16 entries. No broker login is required for research pages.

Optional: copy nothing secret into git. `.gitignore` ignores `.env`, `*.db`, `/data/`, `strategies/`, `plots/`, and `.venv/`. Create `.env` only on your machine:

```
UPSTOX_API_KEY=
UPSTOX_API_SECRET=
UPSTOX_REDIRECT_URI=http://localhost:8501
OPENALGO_HOST_URL=http://127.0.0.1:5000
OPENALGO_API_KEY=
```

`quantdesk/config.py` loads `../.env` first, then the repository `.env` with override. If the parent folder has an unrelated `.env`, those variables enter the process. Keep broker secrets in this repository's `.env`.

Tests:

```bash
pip install -r requirements-dev.txt
python -m pytest tests/ -q
python tests/verify_app.py
```

On 2026-12-17 that pytest command reported 257 passed, 67 skipped, 0 failed. The skips are data-backed tests. Point `QUANTDESK_TEST_CSV` at a RELIANCE-style OHLCV CSV if you want them to run. The fallback path in `tests/conftest.py` is not shipped in git.

`verify_app.py` renders every page. With an empty download log it cannot click **Run Backtest**, because that button is created only after a file is selected.

## 2. How the app is laid out

The sidebar broker radio has two choices: **Upstox** and **OpenAlgo**. Zerodha and Dhan fetchers exist in `quantdesk/brokers/` but are not in this radio.

| Radio label | What you do there | Login |
|---|---|---|
| Master Data Downloader | Universe download and timeframe split | Required |
| Single Instrument Data | One symbol, one range | Required |
| Bulk Data Downloader | A basket of symbols | Required |
| Options Chain (Upstox) | Upstox expired or active contracts | Required |
| Local Data Converter | CSV and Parquet already on disk | No |
| Download Logs | Rows in `downloads_log` | No |
| Data Hub & OpenAlgo | Catalog, top-up, ZIP, OpenAlgo status | Top-up needs a login |
| Data Management | ZIP backup and catalog rebuild | No |
| Settings | Charges, instruments, rules, import/export | No |
| Strategy Builder | No-code rules and **Execute on options** | No |
| Strategy & Indicator Plotter | Signals on a chart before a backtest | No |
| Backtester | Single file, batch, optimizer, options, walk-forward | No |
| Chart Backtester (Terminal) | Replay terminal | No |
| Backtest Results | Saved runs | No |
| Live Monitor & Deploy | Paper, alert-only, or confirmed live | Orders need OpenAlgo |
| ML Pattern Finder | XGBoost importance and out-of-sample rules | No |

Broker pages, when you are logged out, show: "Step 1: Authenticate with {broker} in the sidebar to use this page." and stop. That is the expected gate, not a broken page.

## 3. Settings

Open **Settings**. The heading is **Settings & Configuration**.

Do this before the first backtest if the defaults are not what you want. Engines read the saved values on the next run. You do not edit Python to change a lot size, a statutory rate, a square-off clock, or a robustness threshold.

### 3.1 Backtesting defaults

The form stores:

| Field | Seed |
|---|---|
| Brokerage Commission (fraction per trade) | `0.0003` |
| Slippage / Spread Penalty (fraction per trade) | `0.0002` |
| Margin | `1.0` |
| Initial Capital (₹) | `100000` |
| Plot Save Directory | `./plots` under the repo, via `quantdesk.config.PLOTS_DIR` |
| Parquet Data Directory | `QUANTDESK_DATA_DIR`, or `D:\simpleton\historydownloader\data` if that folder exists, otherwise `<repo>/data` |
| Download Save Format | `Both` (Parquet and CSV) |
| CSV Data Directory | blank means CSV sits next to the Parquet |

Click **Save Settings**. Invalid numbers are rejected. The page creates the plot and data directories when the paths are valid.

The commission fraction and the slippage fraction are the legacy generic mode. A run that selects an India segment uses the charge schedule instead of the commission fraction. The page caption says so.

**Restore backtest default numbers and paths** writes `DEFAULTS` from `quantdesk/config.py` back into the settings table. Reload the page to see them.

### 3.2 India transaction charges

Schedules are chosen by the trade date. The seed has:

| Id | Effective from | Effective to |
|---|---|---|
| `pre-2026-04-01` | 1900-01-01 | open |
| `2026-04-01` | 2026-04-01 | open |

Each schedule has a row per segment: Equity Intraday, Equity Delivery, Futures, Options, BSE Futures, BSE Options. Columns are STT buy, STT sell, exercise STT, stamp (buy), exchange including IPFT, SEBI, GST, DP rupees per scrip, and an optional exchange-slabs JSON cell.

From 2026-04-01 the seed uses futures sell STT 0.05% and options sell STT 0.15% of premium. NSE exchange totals in the seed include IPFT. Do not add IPFT again.

**BSE Futures** prices SENSEX and BANKEX futures (exchange charge nil on the statutory schedule). **BSE Options** prices SENSEX and BANKEX options. From 1 Oct 2024 the seeded exchange charge is 0.000325 (₹3,250 per crore of premium), from BSE notice 20240927-37. STT, stamp, SEBI, and GST on those rows copy the NSE futures or options row of the same schedule. Brokerage uses the same Zerodha or Upstox preset as NSE futures or options. That brokerage was not re-checked on a BSE-only broker page.

**Add schedule** copies the schedule you are viewing and needs a new effective date. **Remove selected schedule** stays disabled when only one schedule remains.

**Broker presets** start as Zerodha and Upstox. You can add a broker name. Kinds are `zero`, `flat`, and `cap_pct`. A blank broker DP means the schedule DP is used on equity-delivery sells.

**Save charges**, **Reset to defaults**, **Export JSON**, **Export rates CSV**, and **Apply imported JSON** act on this section only.

### 3.3 BSE option exchange history

The grid under the schedule editor is `bse_option_schedules`. A row replaces only the BSE Futures and BSE Options exchange charge between its dates. NSE rows stay on the statutory schedule.

The seed rows are:

| Id | From | To | Futures exch | Options exch |
|---|---|---|---|---|
| `bse-opt-2020-07-01` | 2020-07-01 | 2022-05-01 | 0 | 0 |
| `bse-opt-2022-05-02` | 2022-05-02 | 2023-10-31 | 0 | 0.00005 |
| `bse-opt-2023-11-01` | 2023-11-01 | 2024-05-12 | 0 | 0.00005, plus nearest-expiry SENSEX slabs |
| `bse-opt-2024-05-13` | 2024-05-13 | 2024-09-30 | 0 | 0.000495 |

These figures were taken from OpenAlgo Python SDK 2.4.1. They were **not** re-read from the BSE notices for this repository. Treat them as unverified. Edit or delete them. From 2024-10-01 the overlay has ended, and the statutory schedule's ₹3,250 rate applies. Dates before 2020-07-01 are not in the overlay, so they also use that statutory BSE rate.

Slabs are a JSON list of `{"upto","rate"}`. Leave `upto` blank on the last slab. A trade uses the flat options rate unless the caller passes monthly turnover and `nearest_expiry=True`. The Backtester form does not ask for monthly turnover.

### 3.4 Trading rules

The heading is **Trading rules**. Seeds:

| Field | Seed |
|---|---|
| Session open / close | 09:15 / 15:30 |
| Square-off / flat | 15:15 |
| Daily bar close | 15:30 |
| Closing auction end | 15:40 |
| Min days to expiry | 1 |
| Default strike | ATM |
| Strike steps in the form | 3 |
| Expiry series | weekly |
| Option slippage (points) | 0 |
| Option max positions | 1 |
| Option time stop (bars) | 15 |
| Optimiser trials | 50 |
| Walk-forward trials | 30 |
| Walk-forward windows | 4 |
| Walk-forward OOS fraction | 0.4 |
| Kelly warmup trades | 20 |
| Equity deployed | 0.99 |
| Quality warn / block | 80 / 40 |
| ML sample floor / holdout / FDR alpha | 30 / 0.3 / 0.10 |
| Live daily loss ₹ | 5000 |
| Live max trades / positions | 10 / 3 |
| Live cooldown seconds | 60 |
| Premium data folder | blank |
| Extra holidays | empty list |

Robustness thresholds: min OOS retention 0.5, max drawdown 25%, min trades 30, min Sharpe 0.5, plateau score 0.6.

**Extra holidays** is a comma-separated list of `YYYY-MM-DD`. They are added to the bundled NSE holiday file. They do not remove a holiday that file already lists.

**Save trading rules** validates the document. `quality_block` cannot be higher than `quality_warn`. **Restore trading-rule defaults** puts the seeds back.

The Backtester widgets do not accept the full validated range. Optuna's trial box is 10–1000, walk-forward windows are 2–12, and the out-of-sample slider is 0.2–0.6. The defaults above are inside those widgets. If you save a trial count of 2000 or 20 windows, the control can fail when the Backtester draws it. Stay inside the widget range or leave the seeds.

Walk-forward **trials** (30) are what `quantdesk/backtest/wfo.py` uses when the caller does not pass a count. The Backtester's index walk-forward passes the Optuna trial box instead, which starts from optimiser trials (50). Options walk-forward does not use that trial count. It re-scores exit specs.

### 3.5 Instrument reference

The heading is **Instrument reference**. The caption includes the OpenAlgo MIT attribution.

One row per underlying, exchange, and segment (Futures or Options), with effective-from and effective-to. Lot rows can also set expiry-from and expiry-to, because two expiries on one trade date can have different lots. Blank cells do not set that field. An instrument square-off overrides the global clock for that underlying.

The seed underlyings are NIFTY, BANKNIFTY, FINNIFTY, SENSEX, and BANKEX. Loading the defaults builds 166 rows (lots, expiries, and strikes, each expanded to Futures and Options).

**Show** filters by underlying. **Add row** inserts a MIDCPNIFTY options example dated 2024-01-01 with lot 50, Monday expiries, strike step 25, tick 0.05, session 09:15–15:30, square-off 15:15, charge segment Options, and Verified unchecked. Change those cells before you rely on them. They are a form starter, not an exchange circular.

**Save instrument rows** replaces the embedded seed for later lookups. **Restore instrument defaults** loads the seed again. **Export instrument CSV** / **Apply instrument CSV** round-trip the table.

The **Verified** checkbox on a seed row is OpenAlgo's status (`verified` on all 43 lot rows, all 32 expiry rows, and 6 of 8 strike rows). QuantDesk's own check is stricter and is date-specific until you save. After a save, `reference_source` reports the checkbox. Saving the grid without editing Verified promotes OpenAlgo's flag to QuantDesk's status. If you want the date-specific check to remain, do not save the instrument grid.

Lookups this project marked verified, while the grid is unsaved, are the ones named in [bse-charges-and-reference.md](bse-charges-and-reference.md) (NSE/FAOP/61415, NSE/FAOP/68589, NSE/FAOP/68685, BSE notice 20250623-59, for the dates listed there). Everything else is unverified here, including SENSEX lot changes, FINNIFTY strike steps, and SENSEX/BANKEX strike step 100. A holiday does not move the expiry weekday.

### 3.6 Import and export everything

**Export all settings JSON** writes backtest defaults, charges, instrument rows, and trading rules. API keys, tokens, passwords, and broker host URLs are left out. **Apply settings JSON** ignores those keys if a file contains them and does not delete credentials already stored. The test that locks this is `test_import_export_skips_secrets`.

Charge JSON and instrument CSV exports are separate and also do not contain broker secrets.

## 4. Download and manage data

### Master Data Downloader

Radio: **Master Data Downloader**. Heading: **Master Data Downloader & Converter**.

Log in first. The page loads the broker master list once per session. Pick an asset class and symbols, set the date range and timeframes, and click **Download Master & Extract Timeframes**. Files go to the Parquet folder from Settings (and CSV if the format includes CSV). A failed chunk is reported. The saved name uses the range that actually came back, not only the range you asked for.

### Single Instrument Data

Heading: **Single Instrument Async Download ({broker})**.

Search the master list, set dates, and click **Fetch Fast**. A download button appears for the file that was written.

### Bulk Data Downloader

Heading: **Bulk Data Downloader**.

Build a symbol list, optionally **Save Template**, and click **Start Bulk Async Download**. Incomplete symbols are counted separately from successes.

### Options Chain (Upstox)

Heading: **Options Chain Historical Data**. This page is Upstox-only in the sense that it calls Upstox expiry and contract helpers with the sidebar access token. OpenAlgo history for underlyings is the Data Hub and the other downloaders, not this chain page.

Search an underlying (the placeholder says `NIFTY, RELIANCE`), choose an expiry, click **Fetch Option Chain**, then **Download & Extract Timeframes**. Changing the underlying or expiry clears the previous chain so you do not save the wrong contracts. A ZIP button is **Download Generated ZIP**.

This page stores option chain history for research files. **Execute on options** in the Backtester reads a different layout: expired premium Parquet. Use **Sync expired premiums** there for that layout.

### Local Data Converter

Heading: **Local Offline Data Converter**.

Point it at CSV or Parquet you already have. Timestamps may be `+05:30` or naive IST. The loader normalizes them to tz-naive IST. Click **Start Offline Batch Conversion**. No broker call is made.

### Download Logs

Heading: **Download History Log**.

Lists `downloads_log`. **Refresh Logs** re-reads the database. The Backtester's dataset dropdown is this log. If it is empty, Single File mode says "No downloaded data found. Please download data first." and does not show **Run Backtest**.

### Data Hub & OpenAlgo

Heading: **Data Hub & OpenAlgo**. The page itself opens without a login.

**Refresh Catalog** rebuilds coverage (symbol, interval, dates, size). Select rows, then:

- **Top-Up Selected to Today** needs Upstox or OpenAlgo already authenticated. It rewinds 2 days from the file's last bar so a bar fetched before the close can be replaced (`keep="last"`). The 2 days are `lookback_guard_days` on `compute_incremental_range`. The button does not ask you for another number.
- **Export Selected as ZIP** downloads the selected files that exist on disk.

The OpenAlgo area shows reachability, ping latency, connected broker, a Paper/Live label, and sidecar status. **Refresh Status** reruns the probe. **Search** calls `/api/v1/search`. Sidecar buttons (**Start Sidecar**, **Stop Sidecar**, **Tail Sidecar Logs**) apply only if you installed the optional sidecar with `install_openalgo.bat`. OpenAlgo Desktop on `127.0.0.1:5000` does not need the sidecar.

If ping succeeds and `analyzer_active` is false, the Paper/Live metric says **Live**, including when the analyzer read failed and the mode is unknown. Do not treat that label as proof the account is live. Paper orders still check analyzer mode before anything is sent.

### Data Management

Heading: **Backup & Recovery**. The radio still says **Data Management**.

**Create Full Backup** zips the database and the local data folder, then offers a download. **Start Recovery Scan** rebuilds the database index from files on disk (`quantdesk/data/recovery.py`).

## 5. Build a strategy

Open **Strategy Builder**. Heading: **No-Code Strategy Builder**.

The mode radio is **Simple (Guided)** or **Pro (All Controls)**.

Simple mode shows five templates. Click one:

- Golden Cross
- RSI Oversold Bounce
- Bollinger Breakout
- Supertrend + Volume Surge
- Intraday MIS Pullback

The page writes a plain-English summary and can warn about beginner traps. **Quick Test Strategy (Preview)** compiles without a full backtest. **Compile & Save Strategy** stores the strategy for the Plotter, Backtester, Chart Terminal, and Live Monitor. The session key is `custom_strategy_code`.

Pro mode adds the rest of the 31 indicator types, grouped rules, `NOT`, lookback timing, and an intraday entry window. The four custom blocks are Series Math, Rolling Stat, Bar Shift, and Custom Formula. Formulas are expression-only. The compiler rejects imports, dunder access, and unsafe builtins (`tests/test_security.py`).

You can also **Load Strategy**, **Import Uploaded Strategy**, **Save Strategy Permanently**, and delete a saved strategy. Uploaded JSON is schema-checked before it is compiled.

Risk controls on the builder include static percent stops, ATR stops, trailing stops, breakeven, partial exits, a time stop, risk-percent sizing, half-Kelly and full Kelly, and a max-drawdown circuit breaker. Kelly uses the warmup count from Settings (seed 20) and only increases size after a positive measured edge. Half-Kelly is the less aggressive of the two.

**Execute on options** on this page saves the same fields the Backtester uses. It does not download premiums and does not run a backtest. Fields:

- Index (the seed names, or a symbol you added in Settings)
- Minimum days to expiry
- Strike (`ATM`, `ITM1` …, `OTM1` …). The number of steps listed follows **Strike steps in the form**
- Slippage in points per side
- Time stop in bars (0 turns the time stop off; square-off still flattens)
- Target %, Stop %, Trail %
- Signal exit
- Max open positions
- Premium parquet folder
- Compare an exit grid on the same premiums

`+1` buys the call. `-1` buys the put. ITM is below spot for a call and above spot for a put. ATM rounds a half-step up.

## 6. Plot the signals

Open **Strategy & Indicator Plotter**. Heading is the same.

Pick a file from the download log, then **Generate Signal Sheet**. The chart engine can be the offline OpenAlgo chart or Plotly. Use this page to see that indicators and rules fire where you expect before you trust a backtest metric.

If no strategy is compiled, go back to the builder. If no file is logged, download or convert data first.

## 7. Backtest

Open **Backtester**. Heading: **Backtester & Optimizer**.

**Backtest Mode** is **Single File** or **Folder Batch Mode**.

### 7.1 Spot, futures, or a cash file

Single File needs a non-empty download log and a compiled strategy. Choose the dataset. Under **Runtime Overrides**:

- **Charges segment** lists the six India segments. The default index is Equity Intraday.
- **Brokerage preset** lists saved broker presets. Zerodha is first.

**Enable Grid Search Optimizer** is off by default. Turn it on to choose **Optuna (AI Bayesian Search - Recommended)** or **Grid Search (Exhaustive)**. Tick parameters, set start / end / step, and pick **Maximize Metric**. Optuna's trial box defaults to the Settings optimiser trials (50) and only accepts 10–1000.

**Chart Engine** is **OpenAlgo Interactive (Default)** or **Plotly**.

Click **Run Backtest**. The quality gate warns below the Settings warn score (seed 80) and blocks below the block score (seed 40). A successful India-segment run applies STT, stamp, exchange, SEBI, brokerage, and GST inside the simulation and stores the run, including charges and reproducibility hashes. The success text is "Backtest saved to database (with charges, quality, repro hashes & equity curve)."

The results area can show performance metrics, year-wise performance, and a trade log with indicator snapshots. Downloads on that log are **Trade Log (CSV)** and **India Tax Format (CSV)**. The expander **Advanced — QuantStats tearsheet & risk analytics** offers **Download tearsheet (HTML)**. The expander **Monte-Carlo robustness (bootstrap of trade order)** draws a fan chart when the trade log has per-trade returns. The slider **Simulations** runs from 200 to 5000 and starts at 1000.

Folder Batch Mode asks for a folder (default is the Parquet directory), a charge segment or **Flat commission (legacy)**, and **Run Batch Backtest**. Each file is an independent single-asset run that uses the full capital. The AVERAGE row is a mean across runs, not a combined portfolio. **Export Batch Results to CSV** downloads the table. Failed files are listed in an expander.

### 7.2 Execute on options

On the single-file page, turn on **Execute on options**. The compiled rules stay the signal. Fills, lots, and charges come from the option. The index optimizer is not applied. Walk-forward below still runs, on premiums.

Set the premium folder. If it is empty and you are logged into Upstox, open **Sync Upstox expired premiums into this folder**, enter the underlying instrument key (the help text gives `NSE_INDEX|Nifty 50` and `BSE_INDEX|SENSEX`), and click **Sync expired premiums**. Nothing is requested before that click. Errors do not include the access token.

Click **Run Backtest**. Paths are built once per premium file. **Compare an exit grid** scores several exits on those paths. The result heading is **Options premium result**. A saved run is named with " (options)" and the success text is "Options backtest saved to the database."

SENSEX and BANKEX use BSE Options charges. NIFTY, BANKNIFTY, and FINNIFTY use the NSE Options row. Quantity is `lot_size` for that expiry. Slippage is points on the premium, not the index spread fraction from Settings.

Exit order on one bar: a gap through the stop or target, then the signal at the open, then an intrabar stop or trail, then an intrabar target, then the time stop at the close. A bar timestamped at the square-off or later is not traded.

### 7.3 Walk-forward

The section **Walk-Forward Analysis** appears when Execute on options is on, or when the optimizer is on and at least one parameter is ticked. Otherwise the page says to tick a parameter.

Controls: **Windows** (default 4, widget 2–12), **OOS fraction (total)** (slider 0.2–0.6, seed 0.4), **Window type** **Anchored** or **Rolling**.

Click **Run Walk-Forward (slower)**.

Index mode re-optimizes each in-sample window and trades the frozen parameters out of sample. Metrics: **Walk-Forward Efficiency** (median of out-of-sample return divided by in-sample return), **Combined OOS Return**, and **Windows**.

Options mode re-picks an exit on each in-sample premium slice and trades that exit on the next slice. The purge is the longer of the exit time stop and the square-off from Settings (global 15:15 unless an instrument row sets another clock). The result caption still prints the words "session flat at 15:15". Trust the purge bar count in that caption, and the Settings clock, if you changed the clock.

### 7.4 Robustness panel

After a grid or Optuna run the Backtester draws **Robustness panel**. It does not choose the parameters. It reports:

- Combinatorially symmetric cross-validation probability of backtest overfitting
- Deflated Sharpe (for a grid, the trial count is the number of configurations evaluated)
- Net profit and profit factor without the largest 1, 3, and 5 trades
- Slippage stress at 0, 1, and 2 price points per side, applied as backtesting.py `spread` on the entry (`k / median(Close)`)
- In-sample versus out-of-sample for every grid point on the split the engine already held out. Optuna has no grid, so the panel says so instead of inventing pairs
- Plateau score: share of orthogonal neighbours whose objective stays within 10% of the chosen point. The 10% band is code (`PLATEAU_TOLERANCE`), not a Settings field. The score is withheld when fewer than two axes vary

Pass and fail use Settings → robustness thresholds. A missing metric is not counted as a failure and is not replaced with a stand-in number.

## 8. Chart terminal

Open **Chart Backtester (Terminal)**. Heading is the same.

Pick a dataset and the compiled strategy or a starter template. You can change periods, thresholds, stops, direction, and the India cost segment for this run without overwriting the builder preset. Click **Run on Chart**.

The page embeds an offline terminal (`quantdesk/viz/openalgo_terminal.py`) with:

- **Start**, **Play** / **Pause**, **Step**
- Speed **1x**, **5x** (selected by default), **15x**, **50x**
- A bar scrubber
- **Prev Trade** and a trade selector that jumps to Entry, Exit, SL, and TP price lines
- A linked equity and drawdown pane

The chart bundle is local. It does not call a CDN.

## 9. Results and the ML page

### Backtest Results

Heading: **Backtest Results Database**.

Compare saved single and batch runs. Equity curves show when the run stored one. **Delete Run** needs the confirmation checkbox. Delete defaults to the run you are viewing.

### ML Pattern Finder

Heading: **Machine Learning Pattern Finder**.

Select datasets and click **Mine Strategy for AI Patterns**. Importance is exploratory. A rule is promoted only when the held-out sample meets the Settings floor (seed 30), survives Benjamini-Hochberg FDR at the Settings alpha (seed 0.10), and its Wilson lower bound still beats the baseline. Weaker rules stay candidates. **Save Validated Patterns to Database** stores the ones that passed.

## 10. OpenAlgo paper, then live

Open **Live Monitor & Deploy**. The page renders without a login. Orders do nothing useful until OpenAlgo answers.

### Connect

In the sidebar choose **OpenAlgo**, set **OpenAlgo Host URL** (default `http://127.0.0.1:5000`) and **OpenAlgo API Key**, and click **Connect OpenAlgo**. The app calls ping and analyzer. **Remember OpenAlgo Host & API Key** writes them into the local SQLite settings table. That database is gitignored. JSON export does not include them.

Prefer analyzer (paper) mode inside OpenAlgo's own UI before you continue. QuantDesk will not switch the account for you.

### Paper cycle

The deployment control **Paper or live** defaults to the first entry, Paper (Analyzer). The other entries are **Alert only — no orders** and **Live**.

Set symbol (the box starts as `RELIANCE`), exchange, interval, quantity, and product. Daily loss, max positions, and max trades start from Settings (5000, 3, and 10).

Compile a strategy first. Then click **Run 1-Cycle Signal & Risk Check**. In paper mode this calls `run_analyzer_paper`. If the account is not already in analyzer mode, no order is sent and the page explains why. If it is in analyzer mode, the order goes to OpenAlgo's paper book through the adapter. Symbol exits do not call account-wide closeposition.

**Alert only** evaluates the signal and sends no order.

**Compare paper fills with backtest** needs a paper cycle first. It runs the same strategy on the same bars and reports, per trade, adverse slippage in points and basis points, latency in seconds from the signal bar to the paper fill, and missed signals (a backtest trade with no paper fill).

**Export Standalone OpenAlgo Script (.py)** writes a script that reads `OPENALGO_API_KEY` from the environment. The preview is in an expander. The file does not contain your key.

### Live safety checklist

Use this list before **Live**. The audit did not place, modify, or cancel any order, and this guide does not ask you to.

1. The strategy has a backtest you have read, including charges and the robustness panel if you optimized it.
2. A paper cycle has run while OpenAlgo was already in analyzer mode, and you have looked at the paper-versus-backtest report.
3. Daily max loss, max trades, and max positions are the Settings values you intend. The seed loss limit is ₹5000.
4. You selected **Live** on purpose. The checkbox **I confirm LIVE real-money order routing (`live_confirmed`)** starts unchecked. **Start Background Runner** stays disabled until it is checked.
5. You accept that a background runner is a separate process. **Stop Background Runner** stops the PID QuantDesk recorded. It does not cancel orders that the broker already accepted.
6. You are not using the Data Hub "Live" label as the confirmation. That label can be wrong when the analyzer probe fails. The paper path re-checks analyzer mode.

The CLI equivalent of alert-only, which is the CLI default, is:

```bash
python -m quantdesk.live.signal_runner --preset strategies/my_strat.json --symbol RELIANCE --exchange NSE --interval 15m --mode alert_only --once
```

`--mode live` without `--live-confirmed` is blocked by the risk guard.

## 11. Troubleshooting

| What you see | What it means |
|---|---|
| "Step 1: Authenticate…" | That page is one of the four broker downloaders or the options chain, and the sidebar is logged out. |
| "No downloaded data found…" | Download Logs is empty. Download, convert, or recover a catalog before Single File backtests. |
| "No strategy compiled yet…" | Compile in the Strategy Builder. The session holds `custom_strategy_code`. |
| "Set a premium parquet folder that exists…" | Execute on options walk-forward has no premium directory. Sync or point at Parquet already laid out as `SYMBOL/YYYY-MM-DD/{strike}CE.parquet`. |
| "The strategy produced no trades…" | Options walk-forward has signals to map and found none on this file. |
| Quality gate blocks the run | The file scores under Settings **Quality block** (seed 40), often because trading days are missing versus `nse_holidays.csv`. |
| Paper cycle does not send an order | The account is not in analyzer mode, or the risk guard blocked it (loss limit, trade count, position count, or duplicate bar). |
| Sidebar says `d:\historytester` | The caption in `quantdesk/ui/components.py` is a hardcoded Windows path. The real `.env` location is the repository root, from `save_local_dotenv`. |
| Pandas `Pandas4Warning` on `inplace=True` | Emitted by pandas 3.1 from a few QuantDesk data-frame updates. The suite still passes. They will need a rewrite before pandas 4 removes `inplace`. |
| `missing ScriptRunContext` | Streamlit's message when `verify_app.py` runs outside `streamlit run`. It is not a page failure. |

## 12. FAQ

**Do research pages call the broker?** No. Builder, plotter, backtester, chart terminal, results, settings, converter, logs, data management, ML, and the live page's first paint do not. Downloads, top-up, options-chain fetch, premium sync, and order buttons do, and only after you click them.

**Can I change futures and options rules without editing code?** Yes, in Settings: instrument rows (lot, expiry weekday, strike step, tick, freeze, session, square-off, charge segment, new underlyings) and trading rules (strike default, min days, slippage points, position cap, time stop). The charge formula itself stays in `india.py` so a typo cannot drop GST.

**Which charge row does a SENSEX option use?** `BSE Options`, plus the BSE overlay when the trade date falls inside an overlay row.

**Are the reference lots verified?** Only the lookups [bse-charges-and-reference.md](bse-charges-and-reference.md) lists as checked against a circular, and only while you have not saved the instrument grid. After a save, the Verified checkbox wins, and that checkbox starts as OpenAlgo's flag.

**Does walk-forward on options re-optimize the indicator periods?** No. It re-scores option exit specs. Indicator optimization is the index optimizer, and that optimizer is skipped while Execute on options is on.

**Where are secrets stored if I click Remember?** In the local SQLite settings database (`quantdesk_data.db` unless `MODULAR_DB_FILE` is set) and, for Upstox **Save to .env**, in the gitignored `.env`. They are not in the JSON export.

## Known limitations

These were checked against the code and the 2026-12-17 test run.

1. Package metadata is 9.0.0. This document describes the post-`v9.0` tree. It is not a git tag.
2. BSE exchange history before 1 Oct 2024 is an unverified OpenAlgo overlay. Confirmed BSE notice work in this repo for the statutory row is notice 20240927-37 (₹3,250 per crore from 2024-10-01, index futures nil). SENSEX 50 options and stock options at ₹500 per crore in that notice are not a separate segment.
3. QuantDesk `verified` is not OpenAlgo `verified`. Saving the instrument grid copies OpenAlgo's flag into the checkbox.
4. Expiry weekdays are not adjusted for trading holidays.
5. The charge formula, plateau tolerance (10%), slippage-stress points (0, 1, 2), and the ex-top trade counts (1, 3, 5) are code, not Settings fields. The pass/fail thresholds around them are Settings fields.
6. Top-up lookback is fixed at 2 days in the Data Hub call.
7. Settings validation is wider than three Backtester widgets (trials, windows, out-of-sample fraction).
8. A failed analyzer probe can be labeled Live in the sidebar and on the Data Hub. Order placement still requires a real analyzer confirmation for paper, or `live_confirmed` for live.
9. The options walk-forward result caption hardcodes the words "15:15".
10. Default data and test paths mention `D:\simpleton\historydownloader`. They are ignored when that folder is absent. The sidebar caption mentions `d:\historytester` even on other machines.
11. Sixty-seven tests skip without `QUANTDESK_TEST_CSV`. They are not failures. They also mean a clean clone does not exercise the real-data parity tests.
12. There is no `MANIFEST.in` and `pyproject.toml` does not list package data. A git checkout includes `nse_holidays.csv` and the chart bundle. A wheel should be inspected before a PyPI upload.
13. Source files have no per-file license header. The license is the repository `LICENSE` (AGPL-3.0-or-later). Reference-table MIT text stays in `quantdesk/costs/reference.py`. Chart Apache-2.0 text stays in `quantdesk/viz/assets/openalgo-charts/`.
14. Equity intraday square-off in the builder flattens on the last bar of the loaded session. The 15:15 clock is the options rule.
15. Batch results are not a portfolio. There is no multi-leg options book and no survivorship-free universe builder in this package.
