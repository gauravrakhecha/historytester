"""Recursive-descent parser for the supported Pine Script subset."""
from __future__ import annotations

from typing import List, Optional

from quantdesk.strategy.pine import ast_nodes as ast
from quantdesk.strategy.pine.errors import PineSyntaxError
from quantdesk.strategy.pine.lexer import Token, tokenize

MAX_PARSE_DEPTH = 80
MAX_STATEMENTS = 800


class Parser:
    def __init__(self, tokens: List[Token]):
        self.tokens = tokens
        self.i = 0
        self.depth = 0
        self.stmt_count = 0

    def peek(self, k: int = 0) -> Token:
        j = min(self.i + k, len(self.tokens) - 1)
        return self.tokens[j]

    def at(self, *kinds: str) -> bool:
        return self.peek().kind in kinds

    def advance(self) -> Token:
        tok = self.peek()
        if tok.kind != "EOF":
            self.i += 1
        return tok

    def expect(self, kind: str, msg: Optional[str] = None) -> Token:
        tok = self.peek()
        if tok.kind != kind:
            raise PineSyntaxError(msg or f"Expected {kind}, got {tok.kind}.", tok.line, tok.col)
        return self.advance()

    def skip_newlines(self) -> None:
        while self.at("NEWLINE"):
            self.advance()

    def parse(self) -> ast.Script:
        version = None
        stmts: List[ast.Stmt] = []
        self.skip_newlines()
        while self.at("VERSION"):
            raw = str(self.advance().value)
            try:
                version = int(float(raw))
            except ValueError as e:
                raise PineSyntaxError(f"Invalid //@version value {raw!r}.", self.peek().line, self.peek().col) from e
            if version not in (5, 6):
                raise PineSyntaxError(f"Only Pine versions 5 and 6 are supported, got {version}.", self.peek().line)
            self.skip_newlines()
        while not self.at("EOF"):
            self.skip_newlines()
            if self.at("EOF"):
                break
            if self.at("DEDENT"):
                tok = self.peek()
                raise PineSyntaxError("Unexpected dedent.", tok.line, tok.col)
            stmts.append(self.parse_stmt())
            self.skip_newlines()
        return ast.Script(statements=stmts, version=version, line=1, col=1)

    def parse_stmt(self) -> ast.Stmt:
        self.stmt_count += 1
        if self.stmt_count > MAX_STATEMENTS:
            tok = self.peek()
            raise PineSyntaxError("Script has too many statements.", tok.line, tok.col)
        tok = self.peek()
        if self.at("VAR"):
            return self.parse_var()
        if self.at("TYPE") and self.peek(1).kind == "IDENT":
            return self.parse_typed_assign()
        if self.at("IDENT") and self.peek(1).kind == "COLON_EQ":
            return self.parse_reassign()
        if self.at("IDENT") and self.peek(1).kind == "EQ_ASSIGN":
            return self.parse_assign()
        if self.at("IDENT") and self.peek(1).kind == "LPAREN" and self._looks_like_func_def():
            return self.parse_func_def()
        if self.at("IF"):
            return self.parse_if_stmt()
        expr = self.parse_expr()
        return ast.ExprStmt(expr=expr, line=tok.line, col=tok.col)

    def _looks_like_func_def(self) -> bool:
        # IDENT ( ... ) =>
        j = self.i + 1
        if j >= len(self.tokens) or self.tokens[j].kind != "LPAREN":
            return False
        depth = 0
        while j < len(self.tokens):
            k = self.tokens[j].kind
            if k == "LPAREN":
                depth += 1
            elif k == "RPAREN":
                depth -= 1
                if depth == 0:
                    return self._is_arrow(j + 1)
            elif k == "EOF":
                return False
            j += 1
        return False

    def _is_arrow(self, idx: int) -> bool:
        # We lex '=' and '>' separately, so '=>' is EQ_ASSIGN + GT
        if idx + 1 >= len(self.tokens):
            return False
        return self.tokens[idx].kind == "EQ_ASSIGN" and self.tokens[idx + 1].kind == "GT"

    def parse_var(self) -> ast.VarDecl:
        tok = self.expect("VAR")
        declared = None
        if self.at("TYPE"):
            declared = str(self.advance().value)
        name_tok = self.expect("IDENT", "Expected variable name after var.")
        self.expect("EQ_ASSIGN", "Expected '=' in var declaration.")
        value = self.parse_expr_or_if()
        return ast.VarDecl(name=str(name_tok.value), value=value, declared_type=declared, line=tok.line, col=tok.col)

    def parse_typed_assign(self) -> ast.Assign:
        type_tok = self.expect("TYPE")
        name_tok = self.expect("IDENT")
        self.expect("EQ_ASSIGN")
        value = self.parse_expr_or_if()
        return ast.Assign(
            name=str(name_tok.value), value=value, declared_type=str(type_tok.value),
            line=type_tok.line, col=type_tok.col,
        )

    def parse_assign(self) -> ast.Assign:
        name_tok = self.expect("IDENT")
        self.expect("EQ_ASSIGN")
        value = self.parse_expr_or_if()
        return ast.Assign(name=str(name_tok.value), value=value, line=name_tok.line, col=name_tok.col)

    def parse_reassign(self) -> ast.Reassign:
        name_tok = self.expect("IDENT")
        self.expect("COLON_EQ")
        value = self.parse_expr_or_if()
        return ast.Reassign(name=str(name_tok.value), value=value, line=name_tok.line, col=name_tok.col)

    def parse_func_def(self) -> ast.FuncDef:
        name_tok = self.expect("IDENT")
        self.expect("LPAREN")
        params: List[str] = []
        if not self.at("RPAREN"):
            while True:
                if self.at("TYPE"):
                    self.advance()
                p = self.expect("IDENT", "Expected parameter name.")
                params.append(str(p.value))
                if self.at("COMMA"):
                    self.advance()
                    continue
                break
        self.expect("RPAREN")
        if not self._is_arrow(self.i):
            tok = self.peek()
            raise PineSyntaxError("Expected '=>' in function definition.", tok.line, tok.col)
        self.advance()
        self.advance()
        if self.at("NEWLINE"):
            body = self.parse_block()
            return ast.FuncDef(name=str(name_tok.value), params=params, body=body, line=name_tok.line, col=name_tok.col)
        expr = self.parse_expr_or_if()
        return ast.FuncDef(
            name=str(name_tok.value), params=params, expr_body=expr, line=name_tok.line, col=name_tok.col,
        )

    def parse_if_stmt(self) -> ast.IfStmt:
        tok = self.expect("IF")
        branches = []
        cond = self.parse_expr()
        body = self.parse_block()
        branches.append((cond, body))
        else_body: List[ast.Stmt] = []
        self.skip_newlines()
        while self.at("ELSE"):
            self.advance()
            if self.at("IF"):
                self.advance()
                c = self.parse_expr()
                b = self.parse_block()
                branches.append((c, b))
                self.skip_newlines()
                continue
            else_body = self.parse_block()
            break
        return ast.IfStmt(branches=branches, else_body=else_body, line=tok.line, col=tok.col)

    def parse_block(self) -> List[ast.Stmt]:
        self.skip_newlines()
        if not self.at("INDENT"):
            # Allow a single statement on the next indented line only.
            tok = self.peek()
            raise PineSyntaxError("Expected an indented block.", tok.line, tok.col)
        self.advance()
        stmts: List[ast.Stmt] = []
        self.skip_newlines()
        while not self.at("DEDENT") and not self.at("EOF"):
            stmts.append(self.parse_stmt())
            self.skip_newlines()
        if self.at("DEDENT"):
            self.advance()
        if not stmts:
            tok = self.peek()
            raise PineSyntaxError("Empty indented block.", tok.line, tok.col)
        return stmts

    def parse_expr_or_if(self) -> ast.Expr:
        if self.at("IF"):
            return self.parse_if_expr()
        return self.parse_expr()

    def parse_if_expr(self) -> ast.IfExpr:
        tok = self.expect("IF")
        branches = []
        cond = self.parse_expr()
        body = self.parse_block()
        branches.append((cond, body))
        else_body: List[ast.Stmt] = []
        self.skip_newlines()
        while self.at("ELSE"):
            self.advance()
            if self.at("IF"):
                self.advance()
                c = self.parse_expr()
                b = self.parse_block()
                branches.append((c, b))
                self.skip_newlines()
                continue
            else_body = self.parse_block()
            break
        return ast.IfExpr(branches=branches, else_body=else_body, line=tok.line, col=tok.col)

    def parse_expr(self) -> ast.Expr:
        self.depth += 1
        if self.depth > MAX_PARSE_DEPTH:
            tok = self.peek()
            raise PineSyntaxError("Expression nesting is too deep.", tok.line, tok.col)
        try:
            return self.parse_ternary()
        finally:
            self.depth -= 1

    def parse_ternary(self) -> ast.Expr:
        cond = self.parse_or()
        if self.at("QUESTION"):
            tok = self.advance()
            then_e = self.parse_expr()
            self.expect("COLON", "Expected ':' in ternary expression.")
            else_e = self.parse_expr()
            return ast.Ternary(cond=cond, then_expr=then_e, else_expr=else_e, line=tok.line, col=tok.col)
        return cond

    def parse_or(self) -> ast.Expr:
        left = self.parse_and()
        while self.at("OR"):
            tok = self.advance()
            right = self.parse_and()
            left = ast.LogicalOp(op="or", left=left, right=right, line=tok.line, col=tok.col)
        return left

    def parse_and(self) -> ast.Expr:
        left = self.parse_not()
        while self.at("AND"):
            tok = self.advance()
            right = self.parse_not()
            left = ast.LogicalOp(op="and", left=left, right=right, line=tok.line, col=tok.col)
        return left

    def parse_not(self) -> ast.Expr:
        if self.at("NOT"):
            tok = self.advance()
            return ast.UnaryOp(op="not", operand=self.parse_not(), line=tok.line, col=tok.col)
        return self.parse_compare()

    def parse_compare(self) -> ast.Expr:
        left = self.parse_add()
        if self.at("EQ", "NE", "LT", "LE", "GT", "GE"):
            tok = self.advance()
            right = self.parse_add()
            return ast.Compare(op=str(tok.value), left=left, right=right, line=tok.line, col=tok.col)
        return left

    def parse_add(self) -> ast.Expr:
        left = self.parse_mul()
        while self.at("PLUS", "MINUS"):
            tok = self.advance()
            right = self.parse_mul()
            left = ast.BinOp(op=str(tok.value), left=left, right=right, line=tok.line, col=tok.col)
        return left

    def parse_mul(self) -> ast.Expr:
        left = self.parse_unary()
        while self.at("STAR", "SLASH", "PERCENT"):
            tok = self.advance()
            right = self.parse_unary()
            left = ast.BinOp(op=str(tok.value), left=left, right=right, line=tok.line, col=tok.col)
        return left

    def parse_unary(self) -> ast.Expr:
        if self.at("PLUS", "MINUS"):
            tok = self.advance()
            return ast.UnaryOp(op=str(tok.value), operand=self.parse_unary(), line=tok.line, col=tok.col)
        return self.parse_postfix()

    def parse_postfix(self) -> ast.Expr:
        node = self.parse_primary()
        while True:
            if self.at("DOT"):
                tok = self.advance()
                if self.at("IDENT", "TYPE"):
                    attr = self.advance()
                else:
                    raise PineSyntaxError("Expected attribute name after '.'", self.peek().line, self.peek().col)
                node = ast.Attribute(value=node, attr=str(attr.value), line=tok.line, col=tok.col)
                continue
            if self.at("LPAREN"):
                tok = self.advance()
                args, kwargs = self.parse_arglist()
                self.expect("RPAREN")
                node = ast.Call(func=node, args=args, kwargs=kwargs, line=tok.line, col=tok.col)
                continue
            if self.at("LBRACKET"):
                tok = self.advance()
                off = self.parse_expr()
                self.expect("RBRACKET")
                node = ast.History(series=node, offset=off, line=tok.line, col=tok.col)
                continue
            break
        return node

    def parse_arglist(self):
        args = []
        kwargs = {}
        self.skip_newlines()
        if self.at("RPAREN"):
            return args, kwargs
        while True:
            self.skip_newlines()
            if self.at("IDENT", "TYPE") and self.peek(1).kind == "EQ_ASSIGN":
                key = str(self.advance().value)
                self.advance()
                kwargs[key] = self.parse_expr()
            else:
                if kwargs:
                    tok = self.peek()
                    raise PineSyntaxError("Positional argument after keyword argument.", tok.line, tok.col)
                args.append(self.parse_expr())
            self.skip_newlines()
            if self.at("COMMA"):
                self.advance()
                self.skip_newlines()
                if self.at("RPAREN"):
                    break
                continue
            break
        return args, kwargs

    def parse_primary(self) -> ast.Expr:
        tok = self.peek()
        if self.at("NUMBER"):
            self.advance()
            return ast.Number(value=float(tok.value), line=tok.line, col=tok.col)
        if self.at("STRING"):
            self.advance()
            return ast.String(value=str(tok.value), line=tok.line, col=tok.col)
        if self.at("TRUE"):
            self.advance()
            return ast.Bool(value=True, line=tok.line, col=tok.col)
        if self.at("FALSE"):
            self.advance()
            return ast.Bool(value=False, line=tok.line, col=tok.col)
        if self.at("NA"):
            self.advance()
            # na(x) is a call; bare na is a literal. Call handled by postfix.
            return ast.NaLiteral(line=tok.line, col=tok.col)
        if self.at("IDENT") or self.at("TYPE"):
            self.advance()
            return ast.Name(id=str(tok.value), line=tok.line, col=tok.col)
        if self.at("LPAREN"):
            self.advance()
            expr = self.parse_expr()
            self.expect("RPAREN")
            return expr
        if self.at("IF"):
            return self.parse_if_expr()
        if self.at("LBRACKET"):
            return self.parse_list()
        raise PineSyntaxError(f"Unexpected token {tok.kind}.", tok.line, tok.col)

    def parse_list(self) -> ast.ListLiteral:
        tok = self.expect("LBRACKET")
        items = []
        self.skip_newlines()
        if not self.at("RBRACKET"):
            while True:
                items.append(self.parse_expr())
                self.skip_newlines()
                if self.at("COMMA"):
                    self.advance()
                    self.skip_newlines()
                    if self.at("RBRACKET"):
                        break
                    continue
                break
        self.expect("RBRACKET")
        return ast.ListLiteral(items=items, line=tok.line, col=tok.col)


def parse_script(source: str) -> ast.Script:
    return Parser(tokenize(source)).parse()
