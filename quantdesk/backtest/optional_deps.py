"""Optional quantitative libraries.

Core QuantDesk installs stay lightweight. ``vectorbt`` and ``PyPortfolioOpt``
are extras (``pip install quantdesk[quant]``). Callers probe these helpers and
fall back to pure NumPy/SciPy implementations when a library is missing.
"""
from __future__ import annotations

from functools import lru_cache
from typing import Any, Optional


@lru_cache(maxsize=1)
def vectorbt_module() -> Optional[Any]:
    try:
        import vectorbt as vbt  # type: ignore
        return vbt
    except Exception:  # noqa: BLE001 — missing extra or import-time failure
        return None


@lru_cache(maxsize=1)
def pypfopt_modules() -> Optional[dict]:
    try:
        from pypfopt import EfficientFrontier, HRPOpt, expected_returns, risk_models  # type: ignore
        return {
            "EfficientFrontier": EfficientFrontier,
            "HRPOpt": HRPOpt,
            "expected_returns": expected_returns,
            "risk_models": risk_models,
        }
    except Exception:  # noqa: BLE001
        return None


def has_vectorbt() -> bool:
    return vectorbt_module() is not None


def has_pypfopt() -> bool:
    return pypfopt_modules() is not None


def reset_optional_dep_cache() -> None:
    """Test helper: drop cached import probes after monkeypatching."""
    vectorbt_module.cache_clear()
    pypfopt_modules.cache_clear()
