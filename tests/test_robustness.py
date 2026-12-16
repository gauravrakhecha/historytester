"""Robustness panel: CSCV PBO, grid deflated Sharpe, ex-top trades, slippage, IS/OOS, plateau."""
from __future__ import annotations

import io

import numpy as np
import pandas as pd
import pytest

from quantdesk.backtest import metrics
from quantdesk.backtest import robustness


def _ohlc(close: np.ndarray, index) -> pd.DataFrame:
    close = np.asarray(close, dtype="float64")
    return pd.DataFrame(
        {
            "Open": close,
            "High": close + 0.4,
            "Low": close - 0.4,
            "Close": close,
            "Volume": 1_000,
        },
        index=index,
    )


# ---------------------------------------------------------------- CSCV / PBO
def test_pbo_is_zero_when_one_configuration_always_wins():
    # Two constant series: A dominates every block, so the IS winner is never below the OOS median.
    matrix = np.column_stack([np.ones(16), -np.ones(16)])
    out = robustness.probability_of_backtest_overfitting(matrix, n_splits=4)
    assert out["reason"] is None
    assert out["value"] == pytest.approx(0.0)
    assert out["n_configurations"] == 2
    assert out["n_combinations"] == 6  # C(4, 2)


def test_pbo_is_one_when_the_in_sample_winner_fails_out_of_sample():
    # Each half is won by a different configuration, and that winner is the worst on the other half.
    good_then_bad = np.array([1.0] * 8 + [-1.0] * 8)
    bad_then_good = -good_then_bad
    matrix = np.column_stack([good_then_bad, bad_then_good])
    out = robustness.probability_of_backtest_overfitting(matrix, n_splits=2)
    assert out["reason"] is None
    assert out["value"] == pytest.approx(1.0)
    assert 0.0 <= out["value"] <= 1.0


def test_pbo_one_configuration_or_too_few_periods_states_a_reason():
    one = robustness.probability_of_backtest_overfitting(np.ones((16, 1)))
    assert one["value"] is None
    assert "two configurations" in one["reason"]
    short = robustness.probability_of_backtest_overfitting(np.ones((3, 4)))
    assert short["value"] is None
    assert "periods" in short["reason"]
    assert "0.0" not in short["reason"]


def test_plateau_formula_is_documented_on_the_module():
    doc = robustness.__doc__ or ""
    assert "0.10" in doc
    assert "adjacent" in doc
    assert "m(x*)" in doc or "m(x\\*)" in doc
    assert "orthogonal" in doc
    assert robustness.PLATEAU_FORMULA.startswith("plateau_score")


# ---------------------------------------------------------------- deflated Sharpe
def test_deflated_sharpe_uses_configuration_count_not_just_finite_sharpes():
    trial_sharpes = [0.0, 0.05, 0.10]
    out = robustness.deflated_sharpe_report(
        sr=0.08, n=400, skew=0.0, kurtosis=3.0,
        trial_sharpes=trial_sharpes, n_configurations=9,
    )
    expected = metrics.deflated_sharpe_ratio(
        0.08, 400, n_trials=9,
        trials_sr_std=float(pd.Series(trial_sharpes).std(ddof=1)),
        trials_sr_mean=float(pd.Series(trial_sharpes).mean()),
    )
    smaller_n = metrics.deflated_sharpe_ratio(
        0.08, 400, n_trials=3,
        trials_sr_std=float(pd.Series(trial_sharpes).std(ddof=1)),
        trials_sr_mean=float(pd.Series(trial_sharpes).mean()),
    )
    assert out["reason"] is None
    assert out["n_trials"] == 9
    assert out["value"] == pytest.approx(expected)
    assert out["value"] != pytest.approx(smaller_n)
    assert 0.0 <= out["value"] <= 1.0


def test_deflated_sharpe_too_few_configurations_states_a_reason():
    out = robustness.deflated_sharpe_report(
        sr=0.2, n=100, trial_sharpes=[0.2], n_configurations=1,
    )
    assert out["value"] is None
    assert "two evaluated configurations" in out["reason"]


# ---------------------------------------------------------------- ex top trades
def test_ex_top_trades_drops_the_largest_pnl():
    pnl = pd.Series([5.0, 4.0, 3.0, 2.0, 1.0, -1.0, -2.0, -3.0])
    out = robustness.exclude_top_trades(pnl)
    assert out["reason"] is None
    assert out["baseline_net"] == pytest.approx(9.0)
    assert out["by_n"]["1"]["net_profit"] == pytest.approx(4.0)          # 9 - 5
    assert out["by_n"]["1"]["profit_factor"] == pytest.approx(10.0 / 6.0)
    assert out["by_n"]["3"]["net_profit"] == pytest.approx(-3.0)          # drop 5, 4, 3
    assert out["by_n"]["3"]["profit_factor"] == pytest.approx(0.5)        # wins 3 / losses 6
    assert out["by_n"]["5"]["net_profit"] == pytest.approx(-6.0)          # only the losers remain
    assert out["by_n"]["5"]["profit_factor"] == pytest.approx(0.0)


def test_ex_top_trades_too_few_states_a_reason():
    out = robustness.exclude_top_trades(pd.Series([5.0, 1.0, -1.0, -2.0]))
    assert out["by_n"]["1"]["net_profit"] == pytest.approx(-2.0)
    assert out["by_n"]["5"]["net_profit"] is None
    assert out["by_n"]["5"]["profit_factor"] is None
    assert "top 5" in out["by_n"]["5"]["reason"]
    assert "4" in out["by_n"]["5"]["reason"]
    empty = robustness.exclude_top_trades([])
    assert empty["baseline_net"] is None
    assert "closed trade" in empty["reason"]


# ---------------------------------------------------------------- slippage units
def test_slippage_stress_uses_backtester_spread_units():
    from backtesting import Backtest, Strategy

    class OneShot(Strategy):
        def init(self):
            pass

        def next(self):
            if len(self.data) == 2 and not self.position:
                self.buy(size=10)
            elif len(self.data) == 10 and self.position:
                self.position.close()

    idx = pd.bdate_range("2024-01-02", periods=30)
    df = _ohlc(np.full(len(idx), 100.0), idx)

    def run(spread):
        return Backtest(df, OneShot, cash=100_000, commission=0.0, spread=spread, finalize_trades=True).run()

    out = robustness.slippage_stress(run, reference_price=100.0)
    assert out["reason"] is None
    rows = out["rows"]
    assert [r["points_per_side"] for r in rows] == [0, 1, 2]
    assert rows[0]["spread"] == pytest.approx(0.0)
    assert rows[1]["spread"] == pytest.approx(0.01)   # 1 point / median close of 100
    assert rows[2]["spread"] == pytest.approx(0.02)
    # The library applies spread as a fraction of price on the entry. One point moves that fill by 1.
    manual = run(0.01)
    assert float(manual["_trades"]["EntryPrice"].iloc[0]) == pytest.approx(101.0)
    assert rows[0]["net_profit"] == pytest.approx(0.0)
    assert rows[1]["net_profit"] == pytest.approx(-10.0)  # 1 point * 10 shares
    assert rows[2]["net_profit"] == pytest.approx(-20.0)
    assert rows[2]["net_profit"] < rows[1]["net_profit"] < rows[0]["net_profit"]
    # No positive price -> a reason, not a zero spread pretending to be "1 point".
    missing = robustness.slippage_stress(run, reference_price=None)
    assert missing["rows"] == []
    assert "positive price" in missing["reason"]


# ---------------------------------------------------------------- plateau
def _grid(values, a_name="fast", b_name="slow"):
    a = [5, 10, 15]
    b = [10, 20, 30]
    idx = pd.MultiIndex.from_product([a, b], names=[a_name, b_name])
    return pd.Series(values, index=idx)


def test_plateau_score_is_one_on_a_plateau_and_zero_on_a_spike():
    # Centre 1.05, every orthogonal neighbour 1.00: |1.00-1.05| = 0.05 <= 0.10*1.05.
    plateau = _grid([1.0, 1.0, 1.0, 1.0, 1.05, 1.0, 1.0, 1.0, 0.5])
    out = robustness.plateau_score(plateau, {"fast": 10, "slow": 20})
    assert out["reason"] is None
    assert out["adjacent_neighbours"] == 4
    assert out["close_neighbours"] == 4
    assert out["value"] == pytest.approx(1.0)

    spike = _grid([1.0, 1.0, 1.0, 1.0, 10.0, 1.0, 1.0, 1.0, 1.0])
    spiked = robustness.plateau_score(spike, {"fast": 10, "slow": 20})
    assert spiked["reason"] is None
    assert spiked["close_neighbours"] == 0
    assert spiked["value"] == pytest.approx(0.0)


def test_plateau_one_axis_states_a_reason():
    line = pd.Series([1.0, 2.0, 3.0], index=pd.Index([5, 10, 15], name="period"))
    out = robustness.plateau_score(line, {"period": 15})
    assert out["value"] is None
    assert "1 varying axis" in out["reason"]
    assert "0.00" not in out["reason"]


# ---------------------------------------------------------------- synthetic optimiser runs
def _pulse_strategy():
    from backtesting import Strategy

    class Pulse(Strategy):
        hold = 10
        rest = 5

        def init(self):
            pass

        def next(self):
            cycle = max(int(self.hold) + int(self.rest), 1)
            phase = (len(self.data) - 1) % cycle
            if phase < int(self.hold):
                if not self.position:
                    self.buy()
            elif self.position:
                self.position.close()

    return Pulse


def _trending_frame(n=160, seed=7):
    idx = pd.bdate_range("2024-01-02", periods=n)
    rng = np.random.default_rng(seed)
    close = 80 + np.cumsum(rng.normal(0.15, 0.4, n))
    return _ohlc(close, idx)


def test_grid_run_reports_deflated_sharpe_and_is_oos_per_point():
    from backtesting import Backtest
    from quantdesk.backtest import optimizer as opt

    df = _trending_frame()
    oos = df.iloc[int(len(df) * 0.7):].copy()
    bt = Backtest(df.iloc[: int(len(df) * 0.7)].copy(), _pulse_strategy(), cash=100_000, commission=0.0, finalize_trades=True)
    stats, best, meta = opt.optimize(
        bt, "Grid Search (Exhaustive)",
        {"hold": [3, 8], "rest": [1, 4]},
        "Return [%]",
        oos_df=oos,
    )
    assert meta["engine"] == "grid"
    assert meta["n_trials"] == 4
    # Winner is still the in-sample objective maximum. Robustness does not re-rank the grid.
    finite = meta["heatmap"].dropna()
    winner = finite.idxmax()
    assert (int(best["hold"]), int(best["rest"])) == (int(winner[0]), int(winner[1]))

    dsr = meta["robustness"]["deflated_sharpe"]
    assert dsr["reason"] is None, dsr
    assert dsr["n_trials"] == 4
    assert dsr["value"] is not None and 0.0 <= dsr["value"] <= 1.0

    iso = meta["robustness"]["is_oos"]
    assert iso["reason"] is None
    assert iso["metric"] == "Return [%]"
    assert len(iso["rows"]) == 4
    for row in iso["rows"]:
        assert isinstance(row["in_sample"], float)
        assert isinstance(row["out_of_sample"], float)

    pbo = meta["robustness"]["pbo"]
    assert pbo["value"] is None or 0.0 <= pbo["value"] <= 1.0
    if pbo["value"] is None:
        assert pbo["reason"]

    ex = meta["robustness"]["ex_top_trades"]
    assert ex["num_trades"] > 5, stats["# Trades"]
    assert ex["by_n"]["1"]["net_profit"] is not None
    assert ex["by_n"]["3"]["net_profit"] is not None
    assert ex["by_n"]["5"]["net_profit"] is not None
    # Dropping the single best trade changes net by exactly that trade.
    top = float(stats["_trades"]["PnL"].max())
    assert ex["by_n"]["1"]["net_profit"] == pytest.approx(ex["baseline_net"] - top)

    slip = meta["robustness"]["slippage_stress"]
    assert slip["reason"] is None
    assert [r["points_per_side"] for r in slip["rows"]] == [0, 1, 2]
    price = float(df["Close"].iloc[: int(len(df) * 0.7)].median())
    assert slip["rows"][1]["spread"] == pytest.approx(1.0 / price)
    assert slip["rows"][2]["spread"] == pytest.approx(2.0 / price)

    plateau = meta["robustness"]["plateau"]
    assert plateau["reason"] is None
    assert 0.0 <= plateau["value"] <= 1.0


def test_optuna_run_has_the_panel_and_states_why_grid_metrics_are_absent():
    from backtesting import Backtest
    from quantdesk.backtest import optimizer as opt

    df = _trending_frame(120, seed=3)
    bt = Backtest(df, _pulse_strategy(), cash=100_000, commission=0.0, finalize_trades=True)
    _stats, _best, meta = opt.optimize(
        bt, "Optuna (AI Bayesian Search - Recommended)",
        {"hold": [5, 15, 30], "rest": [1, 10, 25]},
        "Return [%]",
        n_trials=4,
    )
    rob = meta["robustness"]
    assert rob["deflated_sharpe"]["n_trials"] == 4
    assert rob["deflated_sharpe"]["value"] is not None
    assert 0.0 <= rob["deflated_sharpe"]["value"] <= 1.0
    assert rob["plateau"]["value"] is None
    assert "grid" in rob["plateau"]["reason"].lower()
    assert rob["is_oos"]["rows"] == []
    assert rob["is_oos"]["reason"]
    assert "grid" in rob["is_oos"]["reason"].lower()
    assert rob["pbo"]["value"] is None or 0.0 <= rob["pbo"]["value"] <= 1.0
    assert len(rob["slippage_stress"]["rows"]) == 3


def test_engine_reuses_the_existing_split_for_every_grid_point():
    from quantdesk.backtest import engine
    from quantdesk.strategy.codegen import build_strategy_code
    from quantdesk.strategy.models import StrategyConfig

    cfg = StrategyConfig(
        indicators=[
            {"name": "EMA_f", "type": "EMA", "source": "Close", "params": {"period": 8}},
            {"name": "EMA_s", "type": "EMA", "source": "Close", "params": {"period": 21}},
        ],
        buy_rules=[{"logic": "IF", "var1": "EMA_f", "operator": "Crosses Above", "var2": "EMA_s", "is_num": False}],
        sell_rules=[{"logic": "IF", "var1": "EMA_f", "operator": "Crosses Below", "var2": "EMA_s", "is_num": False}],
    )
    idx = pd.bdate_range("2024-01-02", periods=180)
    df = _ohlc(100 + np.cumsum(np.random.default_rng(4).normal(0.05, 0.8, len(idx))), idx)
    df.index.name = "Timestamp"
    _stats, info = engine.run_single(
        df, build_strategy_code(cfg), 100_000, 0.0, 1.0,
        optimize_mode="Grid Search (Exhaustive)",
        opt_kwargs={"EMA_f_period": range(6, 13, 6), "EMA_s_period": range(18, 31, 12)},
        maximize="Return [%]",
    )
    assert info["no_oos"] is False
    assert info["oos_fraction"] == 0.3
    assert info["split_index"] == int(len(df) * (1.0 - 0.3))
    iso = info["opt_meta"]["robustness"]["is_oos"]
    assert iso["reason"] is None
    assert len(iso["rows"]) == 4  # 2 x 2, one pair per grid point
    for row in iso["rows"]:
        assert "in_sample" in row and "out_of_sample" in row
    assert info["opt_meta"]["robustness"]["deflated_sharpe"]["n_trials"] == 4


def test_export_fields_extend_the_existing_stats_json():
    report = {
        "pbo": {"value": 0.25, "reason": None},
        "deflated_sharpe": {"value": 0.4, "reason": None},
        "plateau": {"value": None, "reason": "This grid has 1 varying axis."},
        "ex_top_trades": {
            "reason": None,
            "by_n": {
                "1": {"net_profit": 8.0, "profit_factor": 1.2, "reason": None},
                "3": {"net_profit": 2.0, "profit_factor": None, "reason": "Profit factor is undefined: no losing trades remain."},
                "5": {"net_profit": None, "profit_factor": None, "reason": "Need more than 5 closed trades to exclude the top 5 by PnL. This run has 4."},
            },
        },
        "slippage_stress": {"reason": None, "rows": [{"points_per_side": 0, "spread": 0.0, "net_profit": 1.0}]},
        "is_oos": {"reason": None, "metric": "Return [%]", "rows": [{"params": {"a": 1}, "in_sample": 1.0, "out_of_sample": 0.5}]},
    }
    fields = robustness.export_fields(report)
    assert fields["PBO (CSCV)"] == pytest.approx(0.25)
    assert fields["Plateau score"] == "This grid has 1 varying axis."
    assert fields["Profit factor ex top 5"].startswith("Need more than 5")
    assert "0" != fields["Profit factor ex top 5"]
    stats = pd.Series({"Return [%]": 12.3456, "Sharpe Ratio": 1.2345, "Start": "2024-01-01", "End": "2024-06-01"})
    for key, value in fields.items():
        stats[key] = value
    clean = metrics.clean_stats_series(stats, 100_000, None)
    assert clean["Return [%]"] == pytest.approx(12.346)
    assert "PBO (CSCV)" in clean.index
    assert "Deflated Sharpe" in clean.index
    raw = clean.to_json()
    restored = pd.read_json(io.StringIO(raw), typ="series")
    assert "Return [%]" in restored.index
    assert "PBO (CSCV)" in restored.index
    assert "IS/OOS by grid point" in restored.index


def test_robustness_panel_is_visible_on_optimiser_results():
    from streamlit.testing.v1 import AppTest

    app = """
import streamlit as st
from quantdesk.ui.pages.backtester import _render_robustness
_render_robustness(st.session_state["info"])
"""
    info = {
        "opt_meta": {
            "robustness": {
                "pbo": {"value": 0.25, "reason": None, "n_configurations": 4},
                "deflated_sharpe": {
                    "value": 0.42, "n_trials": 4, "reason": None,
                    "detail": "Selected per-period Sharpe versus 4 configurations.",
                },
                "plateau": {
                    "value": None,
                    "formula": "plateau_score = close adjacent neighbours / adjacent neighbours",
                    "reason": "Plateau score needs adjacent neighbours on at least two varying parameter axes. This grid has 1 varying axis.",
                },
                "ex_top_trades": {
                    "baseline_net": 10.0,
                    "baseline_profit_factor": 1.5,
                    "reason": None,
                    "by_n": {
                        "1": {"net_profit": 8.0, "profit_factor": 1.2, "reason": None},
                        "3": {"net_profit": 2.0, "profit_factor": 0.9, "reason": None},
                        "5": {
                            "net_profit": None, "profit_factor": None,
                            "reason": "Need more than 5 closed trades to exclude the top 5 by PnL. This run has 4.",
                        },
                    },
                },
                "slippage_stress": {
                    "reason": None,
                    "reference_price": 100.0,
                    "unit": "spread = points / median Close, the fractional spread the backtester already applies",
                    "rows": [
                        {"points_per_side": 0, "spread": 0.0, "net_profit": 10.0, "profit_factor": 1.5, "return_pct": 1.0, "num_trades": 4, "reason": None},
                        {"points_per_side": 1, "spread": 0.01, "net_profit": 8.0, "profit_factor": 1.2, "return_pct": 0.8, "num_trades": 4, "reason": None},
                        {"points_per_side": 2, "spread": 0.02, "net_profit": 6.0, "profit_factor": 1.1, "return_pct": 0.6, "num_trades": 4, "reason": None},
                    ],
                },
                "is_oos": {
                    "metric": "Return [%]",
                    "reason": None,
                    "rows": [
                        {"params": {"hold": 5, "rest": 1}, "in_sample": 1.0, "out_of_sample": 0.4, "reason": None},
                        {"params": {"hold": 30, "rest": 1}, "in_sample": 0.2, "out_of_sample": -0.1, "reason": None},
                    ],
                },
            }
        }
    }
    at = AppTest.from_string(app, default_timeout=60)
    at.session_state["info"] = info
    at.run()
    assert not at.exception
    text = []
    for group in (at.markdown, at.info, at.caption, at.metric):
        for el in group:
            text.append(str(getattr(el, "value", "")))
            text.append(str(getattr(el, "label", "")))
    frames = [el.value for el in at.dataframe]
    assert frames
    flat = " ".join(str(frame) for frame in frames)
    blob = "\n".join(text) + "\n" + flat
    assert "Robustness panel" in blob
    assert "Settings thresholds" in blob
    assert "min_oos_retention" in flat
    assert "PBO (CSCV)" in blob
    assert "1 varying axis" in blob
    assert "Need more than 5 closed trades" in blob
    assert "Out-of-sample" in flat or "0.4" in flat


def test_gates_follow_saved_robustness_thresholds(tmp_path, monkeypatch):
    from tests.test_trading_rules_settings import _isolate
    from quantdesk.backtest import robustness
    from quantdesk.costs.trading_rules import load_trading_rules, save_trading_rules

    _isolate(tmp_path, monkeypatch)
    cfg = load_trading_rules()
    cfg["robustness"]["min_trades"] = "2"
    cfg["robustness"]["plateau_score"] = "0.2"
    cfg["robustness"]["min_sharpe"] = "0.4"
    cfg["robustness"]["max_drawdown_pct"] = "15"
    cfg["robustness"]["min_oos_retention"] = "0.5"
    assert save_trading_rules(cfg) == []
    report = {
        "plateau": {"value": 0.5, "reason": None},
        "ex_top_trades": {"num_trades": 3},
        "deflated_sharpe": {"sr": 0.8},
        "is_oos": {"rows": [{"in_sample": 1.0, "out_of_sample": 0.6}], "reason": None},
    }
    stats = pd.Series({"# Trades": 3, "Sharpe Ratio": 0.8, "Max. Drawdown [%]": -10.0})
    gates = robustness.judge(report, stats)
    by_name = {check["name"]: check for check in gates["checks"]}
    assert gates["thresholds"]["min_trades"] == 2
    assert by_name["min_trades"]["passed"] is True
    assert by_name["plateau_score"]["passed"] is True
    assert by_name["min_sharpe"]["passed"] is True
    assert by_name["max_drawdown_pct"]["passed"] is True
    assert by_name["min_oos_retention"]["actual"] == pytest.approx(0.6)
    assert by_name["min_oos_retention"]["passed"] is True

    cfg["robustness"]["min_trades"] = "10"
    cfg["robustness"]["plateau_score"] = "0.9"
    assert save_trading_rules(cfg) == []
    tightened = {check["name"]: check for check in robustness.judge(report, stats)["checks"]}
    assert tightened["min_trades"]["passed"] is False
    assert tightened["plateau_score"]["passed"] is False


def test_walk_forward_omitted_windows_read_trading_rules(tmp_path, monkeypatch):
    from tests.test_trading_rules_settings import _isolate
    from quantdesk.backtest.wfo import _windows_from_settings
    from quantdesk.costs.trading_rules import load_trading_rules, save_trading_rules

    _isolate(tmp_path, monkeypatch)
    cfg = load_trading_rules()
    cfg["wfo_n_windows"] = "3"
    cfg["wfo_oos_frac"] = "0.5"
    assert save_trading_rules(cfg) == []
    assert _windows_from_settings(None, None) == (3, 0.5)
    assert _windows_from_settings(6, None) == (6, 0.5)
    assert _windows_from_settings(None, 0.25) == (3, 0.25)
