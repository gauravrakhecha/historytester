"""Tokenizer for the supported Pine Script subset."""
from __future__ import annotations

from dataclasses import dataclass
from typing import List

from quantdesk.strategy.pine.errors import PineSyntaxError

KEYWORDS = {
    "and", "or", "not", "if", "else", "var", "true", "false", "na",
    "int", "float", "bool", "string", "color",
}

# Rejected Pine / Python constructs that would escape the indicator sandbox.
DENIED_KEYWORDS = {
    "import", "export", "for", "while", "switch", "type", "method",
    "strategy", "library", "request",
}

TWO_CHAR = {
    "==": "EQ",
    "!=": "NE",
    "<=": "LE",
    ">=": "GE",
    ":=": "COLON_EQ",
}

ONE_CHAR = {
    "+": "PLUS",
    "-": "MINUS",
    "*": "STAR",
    "/": "SLASH",
    "%": "PERCENT",
    "<": "LT",
    ">": "GT",
    "=": "EQ_ASSIGN",
    "?": "QUESTION",
    ":": "COLON",
    "(": "LPAREN",
    ")": "RPAREN",
    "[": "LBRACKET",
    "]": "RBRACKET",
    ",": "COMMA",
    ".": "DOT",
}

MAX_SCRIPT_CHARS = 50_000
MAX_TOKENS = 20_000


@dataclass
class Token:
    kind: str
    value: object
    line: int
    col: int


def tokenize(source: str) -> List[Token]:
    """Convert Pine source into tokens, including INDENT/DEDENT/NEWLINE."""
    if not isinstance(source, str):
        raise PineSyntaxError("Script must be a string.")
    if len(source) > MAX_SCRIPT_CHARS:
        raise PineSyntaxError(f"Script exceeds max length of {MAX_SCRIPT_CHARS} characters.")

    tokens: List[Token] = []
    indent_stack = [0]
    lines = source.splitlines()
    paren_depth = 0
    i_line = 0

    def emit(kind: str, value: object, line: int, col: int) -> None:
        tokens.append(Token(kind, value, line, col))
        if len(tokens) > MAX_TOKENS:
            raise PineSyntaxError("Script has too many tokens.", line, col)

    while i_line < len(lines):
        raw = lines[i_line]
        lineno = i_line + 1
        i_line += 1

        # Expand tabs to 4 spaces so indentation is stable.
        expanded = raw.replace("\t", "    ")
        stripped = expanded.lstrip(" ")
        if not stripped or stripped.startswith("//"):
            # Version pragma is a comment we still want to record.
            if stripped.startswith("//@version="):
                emit("VERSION", stripped[len("//@version="):].strip(), lineno, 1)
            continue

        indent = len(expanded) - len(stripped)
        if paren_depth == 0:
            if indent > indent_stack[-1]:
                indent_stack.append(indent)
                emit("INDENT", indent, lineno, 1)
            else:
                while indent < indent_stack[-1]:
                    indent_stack.pop()
                    emit("DEDENT", indent, lineno, 1)
                if indent != indent_stack[-1]:
                    raise PineSyntaxError("Unindent does not match any outer indentation level.", lineno, 1)

        i = indent
        n = len(expanded)
        while i < n:
            ch = expanded[i]
            col = i + 1
            if ch == " ":
                i += 1
                continue
            if ch == "/" and i + 1 < n and expanded[i + 1] == "/":
                break
            if ch in ("'", '"'):
                quote = ch
                i += 1
                buf = []
                while i < n and expanded[i] != quote:
                    if expanded[i] == "\\" and i + 1 < n:
                        buf.append(expanded[i + 1])
                        i += 2
                        continue
                    buf.append(expanded[i])
                    i += 1
                if i >= n or expanded[i] != quote:
                    raise PineSyntaxError("Unterminated string literal.", lineno, col)
                i += 1
                emit("STRING", "".join(buf), lineno, col)
                continue
            if ch.isdigit() or (ch == "." and i + 1 < n and expanded[i + 1].isdigit()):
                start = i
                saw_dot = ch == "."
                i += 1
                while i < n and (expanded[i].isdigit() or (expanded[i] == "." and not saw_dot)):
                    if expanded[i] == ".":
                        saw_dot = True
                    i += 1
                text = expanded[start:i]
                try:
                    num = float(text)
                except ValueError as e:
                    raise PineSyntaxError(f"Invalid number {text!r}.", lineno, col) from e
                emit("NUMBER", num, lineno, col)
                continue
            if ch.isalpha() or ch == "_":
                start = i
                i += 1
                while i < n and (expanded[i].isalnum() or expanded[i] == "_"):
                    i += 1
                ident = expanded[start:i]
                if ident in DENIED_KEYWORDS:
                    raise PineSyntaxError(f"Unsupported or unsafe keyword {ident!r}.", lineno, col)
                if ident.startswith("__"):
                    raise PineSyntaxError(f"Disallowed identifier {ident!r}.", lineno, col)
                if ident in KEYWORDS:
                    emit(ident.upper() if ident not in ("int", "float", "bool", "string", "color") else "TYPE", ident, lineno, col)
                else:
                    emit("IDENT", ident, lineno, col)
                continue
            two = expanded[i:i + 2]
            if two in TWO_CHAR:
                emit(TWO_CHAR[two], two, lineno, col)
                i += 2
                continue
            if ch in ONE_CHAR:
                kind = ONE_CHAR[ch]
                emit(kind, ch, lineno, col)
                if kind == "LPAREN":
                    paren_depth += 1
                elif kind == "RPAREN":
                    paren_depth = max(0, paren_depth - 1)
                elif kind == "LBRACKET":
                    paren_depth += 1
                elif kind == "RBRACKET":
                    paren_depth = max(0, paren_depth - 1)
                i += 1
                continue
            raise PineSyntaxError(f"Unexpected character {ch!r}.", lineno, col)

        if paren_depth == 0:
            emit("NEWLINE", None, lineno, n + 1)

    while len(indent_stack) > 1:
        indent_stack.pop()
        emit("DEDENT", 0, len(lines) + 1, 1)
    emit("EOF", None, len(lines) + 1, 1)
    return tokens
