"""A small Excel formula evaluator.

The workbook stores every formula together with its result, so file previews
(Quick Look, phone viewers) show numbers without recalculating. This module
computes those results. It covers what excel.py generates: numbers, strings,
cell and range references, + - * / ^ & and comparisons, and the functions in
FUNCTIONS. Empty cells behave as in Excel: 0 in arithmetic, "" in text,
skipped by COUNT and AVERAGE.
"""
from __future__ import annotations

import math
import re
from collections.abc import Callable
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from xlsxwriter.utility import xl_cell_to_rowcol


class XLError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


_TOKEN = re.compile(r"""
    \s*(?:
      (?P<num>\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)
    | "(?P<str>(?:[^"]|"")*)"
    | (?P<ref>(?:'(?:[^']|'')+'!|[A-Za-z_][\w.]*!)?\$?[A-Z]{1,3}\$?\d+(?::\$?[A-Z]{1,3}\$?\d+)?)(?![\w(])
    | (?P<func>[A-Z][A-Z0-9.]*)\s*\(
    | (?P<bool>TRUE|FALSE)\b
    | (?P<op><>|<=|>=|[-+*/^&=<>(),])
    )""", re.VERBOSE)


def _tokenize(text: str) -> list[tuple[str, str]]:
    tokens, pos = [], 0
    text = text.rstrip()
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if not m or m.end() == pos:
            raise ValueError(f"cannot parse formula at {text[pos:]!r}")
        kind = m.lastgroup
        tokens.append((kind, m.group(kind)))
        pos = m.end()
    return tokens


# AST nodes are tuples: ("num", v) ("str", s) ("bool", b) ("ref", sheet, a1, b1|None)
# ("call", name, args) ("neg", x) ("bin", op, a, b)
_PRECEDENCE = {"=": 1, "<>": 1, "<": 1, ">": 1, "<=": 1, ">=": 1, "&": 2,
               "+": 3, "-": 3, "*": 4, "/": 4, "^": 5}


class _Parser:
    def __init__(self, tokens):
        self.t, self.i = tokens, 0

    def peek(self):
        return self.t[self.i] if self.i < len(self.t) else (None, None)

    def take(self, value=None):
        tok = self.peek()
        if value is not None and tok[1] != value:
            raise ValueError(f"expected {value!r}, got {tok[1]!r}")
        self.i += 1
        return tok

    def expr(self, min_prec=1):
        left = self.unary()
        while True:
            kind, op = self.peek()
            if kind != "op" or op not in _PRECEDENCE or _PRECEDENCE[op] < min_prec:
                return left
            self.take()
            # ^ is left-associative in Excel, like the others
            right = self.expr(_PRECEDENCE[op] + 1)
            left = ("bin", op, left, right)

    def unary(self):
        kind, value = self.peek()
        if kind == "op" and value in "+-":
            self.take()
            node = self.unary()
            return ("neg", node) if value == "-" else node
        return self.atom()

    def atom(self):
        kind, value = self.take()
        if kind == "num":
            return ("num", float(value))
        if kind == "str":
            return ("str", value.replace('""', '"'))
        if kind == "bool":
            return ("bool", value == "TRUE")
        if kind == "ref":
            sheet, _, cells = value.rpartition("!")
            sheet = sheet.strip("'").replace("''", "'") or None
            first, _, last = cells.replace("$", "").partition(":")
            return ("ref", sheet, first, last or None)
        if kind == "func":
            args = []
            if self.peek()[1] != ")":
                args.append(self.expr())
                while self.peek()[1] == ",":
                    self.take()
                    args.append(self.expr())
            self.take(")")
            return ("call", value, args)
        if value == "(":
            node = self.expr()
            self.take(")")
            return node
        raise ValueError(f"unexpected token {value!r}")


def parse(formula: str):
    parser = _Parser(_tokenize(formula.lstrip("=")))
    node = parser.expr()
    if parser.i != len(parser.t):
        raise ValueError(f"trailing tokens in {formula!r}")
    return node


def _num(v) -> float:
    if isinstance(v, XLError):
        raise v
    if v is None:
        return 0.0
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, date):
        return float((v - date(1899, 12, 30)).days)
    try:
        return float(v)
    except (TypeError, ValueError):
        raise XLError("#VALUE!") from None


def _text(v) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, float):
        return str(int(v)) if v.is_integer() else f"{v:.15g}"  # Excel shows 15 digits
    if isinstance(v, date):
        return str(int(_num(v)))
    return str(v)


def _is_number(v) -> bool:
    return isinstance(v, (int, float, date)) and not isinstance(v, bool)


def _compare(op, a, b) -> bool:
    if a is None:
        a = "" if isinstance(b, str) else 0.0
    if b is None:
        b = "" if isinstance(a, str) else 0.0
    if isinstance(a, str) and isinstance(b, str):
        a, b = a.lower(), b.lower()
    elif isinstance(a, str) or isinstance(b, str):  # text sorts after numbers
        a, b = (1, 0) if isinstance(a, str) else (0, 1)
    else:
        a, b = _num(a), _num(b)
    return {"=": a == b, "<>": a != b, "<": a < b, ">": a > b,
            "<=": a <= b, ">=": a >= b}[op]


def _flatten(args):
    for a in args:
        if isinstance(a, list):
            yield from a
        else:
            yield a


def _numbers(args):
    """Numbers among the arguments; text and blanks inside references are skipped."""
    out = []
    for a in args:
        if isinstance(a, list):
            for v in a:
                if isinstance(v, XLError):
                    raise v
                if _is_number(v):
                    out.append(_num(v))
        else:
            out.append(_num(a))
    return out


def _half_up(x: float, digits: int) -> float:
    """Excel rounds halves away from zero, on the decimal it displays."""
    return float(Decimal(f"{x:.15g}").quantize(Decimal(1).scaleb(-digits), ROUND_HALF_UP))


def _text_fn(value, fmt):
    fmt = _text(fmt)
    if isinstance(value, date) and fmt.lower() in ("yyyy-mm-dd", "yyyy-mm-dd;@"):
        return value.isoformat()
    if fmt.lower() == "yyyy-mm-dd":
        return (date(1899, 12, 30) + timedelta(days=int(_num(value)))).isoformat()
    decimals = len(fmt.split(".")[1]) if "." in fmt else 0
    n = _half_up(_num(value), decimals)
    return f"{n:,.{decimals}f}" if "," in fmt else f"{n:.{decimals}f}"


def _average(*args):
    xs = _numbers(args)
    if not xs:
        raise XLError("#DIV/0!")
    return sum(xs) / len(xs)


def _round(x, digits=0.0):
    return _half_up(_num(x), int(_num(digits)))


def _count(*args):
    """Counts numbers; text, blanks and errors inside references are skipped."""
    return float(sum(1 for v in _flatten(args) if _is_number(v)))


def _n(v):
    return _num(v) if _is_number(v) or isinstance(v, bool) else 0.0


# reference arguments of these are read as ranges, so blanks and text are skipped
_RANGE_FUNCTIONS = {"SUM", "PRODUCT", "AVERAGE", "MAX", "MIN", "COUNT"}

FUNCTIONS: dict[str, Callable] = {
    "SUM": lambda *a: sum(_numbers(a)),
    "PRODUCT": lambda *a: math.prod(xs) if (xs := _numbers(a)) else 0.0,
    "AVERAGE": _average,
    "MAX": lambda *a: max(_numbers(a), default=0.0),
    "MIN": lambda *a: min(_numbers(a), default=0.0),
    "COUNT": _count,
    "ABS": lambda x: abs(_num(x)),
    "ROUND": _round,
    "N": _n,
    "EXACT": lambda a, b: _text(a) == _text(b),
    "TEXT": _text_fn,
    "MID": lambda t, start, n: _text(t)[int(_num(start)) - 1:int(_num(start)) - 1 + int(_num(n))],
    "AND": lambda *a: all(_num(v) != 0 for v in _flatten(a) if v is not None),
    "OR": lambda *a: any(_num(v) != 0 for v in _flatten(a) if v is not None),
}


class Evaluator:
    """Evaluates formulas against `get(sheet, row, col)`, which returns a cell's
    value (formulas already resolved by the caller, e.g. recursively)."""

    def __init__(self, get: Callable[[str, int, int], object]) -> None:
        self.get = get

    def evaluate(self, formula: str, sheet: str):
        try:
            value = self._eval(parse(formula), sheet)
            if isinstance(value, list):
                raise XLError("#VALUE!")
            return 0.0 if value is None else value  # =A1 of an empty cell shows 0
        except XLError as err:
            return err

    def _eval(self, node, sheet):
        kind = node[0]
        if kind in ("num", "str", "bool"):
            return node[1]
        if kind == "ref":
            _, ref_sheet, first, last = node
            if last is not None:
                return self._range(node, sheet)
            row, col = xl_cell_to_rowcol(first)
            value = self.get(ref_sheet or sheet, row + 1, col + 1)
            if isinstance(value, XLError):
                raise value
            return value
        if kind == "neg":
            return -_num(self._scalar(node[1], sheet))
        if kind == "bin":
            _, op, a, b = node
            x, y = self._scalar(a, sheet), self._scalar(b, sheet)
            if op == "&":
                return _text(x) + _text(y)
            if op in ("=", "<>", "<", ">", "<=", ">="):
                return _compare(op, x, y)
            x, y = _num(x), _num(y)
            if op == "+":
                return x + y
            if op == "-":
                return x - y
            if op == "*":
                return x * y
            if op == "/":
                if y == 0:
                    raise XLError("#DIV/0!")
                return x / y
            if x < 0 and not float(y).is_integer():
                raise XLError("#NUM!")
            return x ** y
        if kind == "call":
            _, name, args = node
            if name == "IF":
                cond = self._scalar(args[0], sheet)
                if _num(cond) != 0:
                    return self._eval(args[1], sheet)
                return self._eval(args[2], sheet) if len(args) > 2 else False
            if name == "IFERROR":
                try:
                    return self._eval(args[0], sheet)
                except XLError:
                    return self._eval(args[1], sheet)
            if name not in FUNCTIONS:
                raise ValueError(f"unsupported function {name}")
            if name in _RANGE_FUNCTIONS:
                values = [self._range(a, sheet) if a[0] == "ref" else self._eval(a, sheet)
                          for a in args]
                return FUNCTIONS[name](*values)
            return FUNCTIONS[name](*(self._eval(a, sheet) for a in args))
        raise ValueError(f"bad node {node!r}")

    def _range(self, node, sheet) -> list:
        """A reference as a list of cell values, even a single cell."""
        _, ref_sheet, first, last = node
        r1, c1 = xl_cell_to_rowcol(first)
        r2, c2 = xl_cell_to_rowcol(last or first)
        return [self.get(ref_sheet or sheet, r + 1, c + 1)
                for r in range(r1, r2 + 1) for c in range(c1, c2 + 1)]

    def _scalar(self, node, sheet):
        value = self._eval(node, sheet)
        if isinstance(value, list):
            raise XLError("#VALUE!")
        return value
