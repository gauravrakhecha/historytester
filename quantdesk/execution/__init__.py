"""QuantDesk execution adapters.

OpenAlgo is the broker, paper-trading, and live-order venue. Research, data,
backtests, and the optimiser stay in QuantDesk. Every OpenAlgo HTTP call goes
through :class:`quantdesk.execution.openalgo_adapter.OpenAlgoAdapter`.
"""

from quantdesk.execution.openalgo_adapter import (
    OPENALGO_API_VERSION,
    OPENALGO_REST_PREFIX,
    OpenAlgoAdapter,
    OpenAlgoAdapterError,
)
from quantdesk.execution.paper import compare_paper_and_backtest, run_analyzer_paper

__all__ = [
    "OPENALGO_API_VERSION",
    "OPENALGO_REST_PREFIX",
    "OpenAlgoAdapter",
    "OpenAlgoAdapterError",
    "compare_paper_and_backtest",
    "run_analyzer_paper",
]
