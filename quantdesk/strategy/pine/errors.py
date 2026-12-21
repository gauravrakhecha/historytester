"""Line-numbered errors for the Pine Script subset engine."""
from __future__ import annotations


class PineError(ValueError):
    """Base error for Pine parse, validation, or evaluation failures."""

    def __init__(self, message: str, line: int = 0, col: int = 0):
        self.line = int(line or 0)
        self.col = int(col or 0)
        loc = f"line {self.line}" if self.line else "script"
        if self.col:
            loc += f", col {self.col}"
        super().__init__(f"{loc}: {message}")
        self.message = message


class PineSyntaxError(PineError):
    """Raised when a script cannot be tokenized or parsed."""


class PineRuntimeError(PineError):
    """Raised when a parsed script fails during evaluation."""
