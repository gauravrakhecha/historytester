"""Grid search must not pickle, and half-Kelly sizing must not floor a positive size to 0."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from quantdesk.backtest import optimizer as opt
from quantdesk.risk import sizing


def test_half_kelly_qty_keeps_precision_and_does_not_round_to_zero():
    # 100000 * 0.01 * 0.99 / 9.9 == 100 exactly. Float floor-division yields 99.
    assert sizing.kelly_qty(100_000, 0.01, 9.9, lot_size=1) == 100
    # 49.5 / 80 < 1 share. The old int(//) path produced 0 before the lot floor;
    # a positive fraction must still deploy one lot.
    assert sizing.kelly_qty(1_000, 0.05, 80, lot_size=1) == 1
    assert sizing.kelly_qty(1_000, 0.0, 80, lot_size=5) == 5

    half = sizing.half_kelly_fraction(0.50005, 1.0)
    assert half > 0
    # Four-decimal rounding is what used to wipe this edge.
    assert round(half, 4) == 0.0
    from quantdesk.backtest.metrics import _round_kelly
    assert _round_kelly(half) == pytest.approx(half)
    assert _round_kelly(half) > 0

    from quantdesk.strategy.codegen import build_strategy_code
    from quantdesk.strategy.models import RiskManagement, StrategyConfig

    code = build_strategy_code(StrategyConfig(
        indicators=[{"name": "EMA_f", "type": "EMA", "source": "Close", "params": {"period": 5}},
                    {"name": "EMA_s", "type": "EMA", "source": "Close", "params": {"period": 15}}],
        buy_rules=[{"logic": "IF", "var1": "EMA_f", "operator": "Crosses Above", "var2": "EMA_s", "is_num": False}],
        sell_rules=[{"logic": "IF", "var1": "EMA_f", "operator": "Crosses Below", "var2": "EMA_s", "is_num": False}],
        pos_size_type="Half-Kelly (Adaptive)",
        risk_management=RiskManagement(strat_dir="Long Only"),
    ))
    assert "kelly_qty(" in code
    assert "int((self.equity * _f * 0.99) //" not in code


def test_grid_optimize_runs_without_a_process_pool(monkeypatch):
    import backtesting
    from backtesting import Backtest, Strategy
    from backtesting.lib import crossover

    def _boom(*_a, **_k):
        raise AssertionError("Backtest.optimize process pool must not be used")

    monkeypatch.setattr(backtesting, "Pool", _boom, raising=False)

    class _LocalSma(Strategy):
        n1 = 10
        n2 = 20

        def init(self):
            close = self.data.Close
            self.a = self.I(lambda x, n: pd.Series(x).rolling(int(n)).mean(), close, self.n1)
            self.b = self.I(lambda x, n: pd.Series(x).rolling(int(n)).mean(), close, self.n2)

        def next(self):
            if crossover(self.a, self.b):
                self.buy()
            elif crossover(self.b, self.a):
                self.position.close()

    idx = pd.date_range("2024-01-01", periods=180, freq="B")
    close = 100 + np.cumsum(np.random.default_rng(1).normal(0.05, 0.8, len(idx)))
    df = pd.DataFrame(
        {"Open": close, "High": close + 0.5, "Low": close - 0.5, "Close": close, "Volume": 1000},
        index=idx,
    )
    # Nested fee + class defined in this test are not picklable by multiprocessing.
    bt = Backtest(df, _LocalSma, cash=100_000, commission=lambda size, price: abs(size) * price * 0.0001)
    _stats, best, meta = opt.optimize(
        bt, "Grid Search (Exhaustive)",
        {"n1": range(5, 12, 5), "n2": range(15, 26, 5)},
        "Return [%]",
    )
    assert meta["engine"] == "grid"
    assert isinstance(meta["heatmap"], pd.Series)
    assert len(meta["heatmap"]) == 6
    assert list(meta["heatmap"].index.names) == ["n1", "n2"]
    assert "n1" in best and "n2" in best
