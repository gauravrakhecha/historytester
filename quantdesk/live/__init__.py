"""
quantdesk.live — OpenAlgo live execution, pre-trade risk guard, and signal runner.

Zero dependency on the ``openalgo`` Python SDK. HTTP goes through
:class:`quantdesk.execution.openalgo_adapter.OpenAlgoAdapter` (OpenAlgo 2.0.4.2,
REST ``/api/v1``). :class:`OpenAlgoClient` is that adapter under the historical name.
"""
from __future__ import annotations

from quantdesk.execution.openalgo_adapter import OPENALGO_API_VERSION, OpenAlgoAdapter
from quantdesk.live.openalgo_client import OpenAlgoClient, OpenAlgoClientError
from quantdesk.live.risk_guard import (
    LiveRiskConfig,
    LiveRiskState,
    RiskDecision,
    evaluate_pretrade_risk,
)
from quantdesk.live.signal_runner import (
    LiveDeploymentSpec,
    evaluate_strategy_on_bars,
    format_alert_payload,
    read_live_events,
    step_once,
)

__all__ = [
    "LiveDeploymentSpec",
    "LiveRiskConfig",
    "LiveRiskState",
    "OPENALGO_API_VERSION",
    "OpenAlgoAdapter",
    "OpenAlgoClient",
    "OpenAlgoClientError",
    "RiskDecision",
    "evaluate_pretrade_risk",
    "evaluate_strategy_on_bars",
    "format_alert_payload",
    "read_live_events",
    "step_once",
]
