"""The one strategy definition for research, analyzer paper, and live.

Paper and live do not grow a second strategy language. Both call
:func:`shared_strategy_code`, which is the builder preset validated and then
compiled through :func:`quantdesk.strategy.codegen.build_strategy_code` — the
same source the backtester runs.
"""
from __future__ import annotations

from typing import Any

from quantdesk.strategy.codegen import build_strategy_code
from quantdesk.strategy.models import StrategyConfig
from quantdesk.strategy.validation import validate_preset


def load_shared_strategy(cfg: StrategyConfig | dict[str, Any]) -> StrategyConfig:
    """Validate a builder preset and return the strategy research already runs."""
    raw = cfg.to_dict() if isinstance(cfg, StrategyConfig) else cfg
    return StrategyConfig.from_dict(validate_preset(raw))


def shared_strategy_code(cfg: StrategyConfig | dict[str, Any]) -> str:
    """Return the ``VisualStrategy`` source for ``cfg``.

    This is the only strategy definition paper and live are allowed to execute.
    """
    return build_strategy_code(load_shared_strategy(cfg))
