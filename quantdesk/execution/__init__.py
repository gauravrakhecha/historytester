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

__all__ = [
    "OPENALGO_API_VERSION",
    "OPENALGO_REST_PREFIX",
    "OpenAlgoAdapter",
    "OpenAlgoAdapterError",
]
