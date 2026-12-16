"""
quantdesk.live.openalgo_client — compatibility facade over the OpenAlgo adapter.

HTTP lives in :class:`quantdesk.execution.openalgo_adapter.OpenAlgoAdapter`
(OpenAlgo 2.0.4.2, REST ``/api/v1``). This class remains so the live UI and
existing callers can keep constructing ``OpenAlgoClient``.
"""
from __future__ import annotations

from quantdesk.execution.openalgo_adapter import (
    OpenAlgoAdapter,
    OpenAlgoAdapterError,
    _position_qty,
    _position_rows,
)

OpenAlgoClientError = OpenAlgoAdapterError


class OpenAlgoClient(OpenAlgoAdapter):
    """Same REST client as :class:`OpenAlgoAdapter`. Prefer the adapter for new code."""


__all__ = [
    "OpenAlgoClient",
    "OpenAlgoClientError",
    "_position_qty",
    "_position_rows",
]
