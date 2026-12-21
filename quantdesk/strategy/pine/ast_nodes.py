"""AST nodes for the supported Pine Script subset."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, List, Optional, Union


@dataclass
class Node:
    line: int = 0
    col: int = 0


@dataclass
class Script(Node):
    statements: List["Stmt"] = field(default_factory=list)
    version: Optional[int] = None


@dataclass
class Number(Node):
    value: float = 0.0


@dataclass
class String(Node):
    value: str = ""


@dataclass
class Bool(Node):
    value: bool = False


@dataclass
class Name(Node):
    id: str = ""


@dataclass
class NaLiteral(Node):
    pass


@dataclass
class UnaryOp(Node):
    op: str = ""
    operand: "Expr" = None  # type: ignore[assignment]


@dataclass
class BinOp(Node):
    op: str = ""
    left: "Expr" = None  # type: ignore[assignment]
    right: "Expr" = None  # type: ignore[assignment]


@dataclass
class Compare(Node):
    op: str = ""
    left: "Expr" = None  # type: ignore[assignment]
    right: "Expr" = None  # type: ignore[assignment]


@dataclass
class LogicalOp(Node):
    op: str = ""
    left: "Expr" = None  # type: ignore[assignment]
    right: "Expr" = None  # type: ignore[assignment]


@dataclass
class Ternary(Node):
    cond: "Expr" = None  # type: ignore[assignment]
    then_expr: "Expr" = None  # type: ignore[assignment]
    else_expr: "Expr" = None  # type: ignore[assignment]


@dataclass
class History(Node):
    series: "Expr" = None  # type: ignore[assignment]
    offset: "Expr" = None  # type: ignore[assignment]


@dataclass
class Call(Node):
    func: "Expr" = None  # type: ignore[assignment]
    args: List["Expr"] = field(default_factory=list)
    kwargs: dict = field(default_factory=dict)


@dataclass
class Attribute(Node):
    value: "Expr" = None  # type: ignore[assignment]
    attr: str = ""


@dataclass
class ListLiteral(Node):
    items: List["Expr"] = field(default_factory=list)


@dataclass
class IfExpr(Node):
    branches: List[tuple] = field(default_factory=list)  # (cond, body_stmts)
    else_body: List["Stmt"] = field(default_factory=list)


@dataclass
class Assign(Node):
    name: str = ""
    value: "Expr" = None  # type: ignore[assignment]
    declared_type: Optional[str] = None


@dataclass
class VarDecl(Node):
    name: str = ""
    value: "Expr" = None  # type: ignore[assignment]
    declared_type: Optional[str] = None


@dataclass
class Reassign(Node):
    name: str = ""
    value: "Expr" = None  # type: ignore[assignment]


@dataclass
class IfStmt(Node):
    branches: List[tuple] = field(default_factory=list)
    else_body: List["Stmt"] = field(default_factory=list)


@dataclass
class FuncDef(Node):
    name: str = ""
    params: List[str] = field(default_factory=list)
    body: List["Stmt"] = field(default_factory=list)
    expr_body: Optional["Expr"] = None


@dataclass
class ExprStmt(Node):
    expr: "Expr" = None  # type: ignore[assignment]


Expr = Union[
    Number, String, Bool, Name, NaLiteral, UnaryOp, BinOp, Compare, LogicalOp,
    Ternary, History, Call, Attribute, IfExpr, ListLiteral,
]
Stmt = Union[Assign, VarDecl, Reassign, IfStmt, FuncDef, ExprStmt]
