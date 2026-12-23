"""ISIN canonicalization for the QuantDesk data lake.

Indian equities are keyed by ISIN so a ticker rename (ZOMATO -> ETERNAL) or a
dual NSE/BSE listing still maps to one canonical security. Tickers are aliases,
never the primary key.
"""
from __future__ import annotations

import re
from typing import Optional

# ISO 6166: 2-letter country + 9 alphanumeric NSIN + 1 check digit.
_ISIN_RE = re.compile(r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$")
_PLACEHOLDER_PREFIX = "LOCAL:"


def normalize_isin(value) -> str:
    """Strip and uppercase an ISIN-like token. Empty input returns ``""``."""
    if value is None:
        return ""
    text = str(value).strip().upper()
    if text in ("", "NAN", "NONE", "NULL", "NAT"):
        return ""
    return text.replace(" ", "")


def is_valid_isin(value) -> bool:
    """True when ``value`` is a 12-character ISO 6166 ISIN."""
    return bool(_ISIN_RE.match(normalize_isin(value)))


def is_placeholder_isin(value) -> bool:
    """True for lake-local placeholders used when a file has no ISIN."""
    return normalize_isin(value).startswith(_PLACEHOLDER_PREFIX)


def placeholder_isin(symbol: str, exchange: str = "NSE") -> str:
    """Stable stand-in key when a source file has a ticker but no ISIN.

    The lake still stores the row under this key so ingestion never silently
    drops bars. Callers should later attach the real ISIN via the instrument
    master; until then the placeholder is unique per exchange+symbol.
    """
    sym = str(symbol or "").strip().upper().replace(" ", "_")
    exch = str(exchange or "NSE").strip().upper() or "NSE"
    if not sym:
        raise ValueError("Cannot build a placeholder ISIN without a symbol.")
    return f"{_PLACEHOLDER_PREFIX}{exch}:{sym}"


def canonical_isin(
    value=None,
    *,
    symbol: Optional[str] = None,
    exchange: str = "NSE",
    allow_placeholder: bool = True,
) -> str:
    """Return a canonical instrument key.

    Preference order: a valid ISIN, a previously issued placeholder, then a new
    placeholder derived from ``symbol`` when ``allow_placeholder`` is true.
    """
    token = normalize_isin(value)
    if is_valid_isin(token) or is_placeholder_isin(token):
        return token
    if allow_placeholder and symbol:
        return placeholder_isin(symbol, exchange)
    raise ValueError(f"Not a valid ISIN: {value!r}")


def isin_check_digit_ok(value) -> bool:
    """Validate the ISIN Luhn check digit. Placeholders skip the check."""
    token = normalize_isin(value)
    if is_placeholder_isin(token):
        return True
    if not is_valid_isin(token):
        return False
    digits = []
    for ch in token:
        if ch.isdigit():
            digits.append(ch)
        else:
            digits.append(str(ord(ch) - 55))  # A=10 ... Z=35
    blob = "".join(digits)
    total = 0
    reverse = blob[::-1]
    for i, ch in enumerate(reverse):
        n = int(ch)
        if i % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0
