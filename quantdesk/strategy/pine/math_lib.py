"""Supported ``math.*`` helpers. All operations are NA-aware and never call eval/exec."""
from __future__ import annotations

import math

import numpy as np

NAN = np.nan
PI = math.pi


def _arr(x) -> np.ndarray:
    return np.asarray(x, dtype="float64")


def abs_(x):
    return np.abs(_arr(x))


def avg(*args):
    if not args:
        return NAN
    stacked = [_arr(a) for a in args]
    acc = stacked[0]
    for extra in stacked[1:]:
        acc = acc + extra
    return acc / float(len(stacked))


def max_(*args):
    if not args:
        return NAN
    acc = _arr(args[0])
    for extra in args[1:]:
        acc = np.maximum(acc, _arr(extra))
    return acc


def min_(*args):
    if not args:
        return NAN
    acc = _arr(args[0])
    for extra in args[1:]:
        acc = np.minimum(acc, _arr(extra))
    return acc


def pow_(x, y):
    with np.errstate(invalid="ignore", over="ignore"):
        return np.power(_arr(x), _arr(y))


def sqrt(x):
    a = _arr(x)
    with np.errstate(invalid="ignore"):
        return np.where(a < 0, NAN, np.sqrt(a))


def atan(x):
    return np.arctan(_arr(x))


def log(x):
    a = _arr(x)
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(a <= 0, NAN, np.log(a))


def exp(x):
    with np.errstate(over="ignore"):
        return np.exp(_arr(x))


def round_(x, precision=None):
    a = _arr(x)
    if precision is None:
        return np.round(a)
    p = int(precision if not isinstance(precision, np.ndarray) else np.asarray(precision).reshape(-1)[-1])
    return np.round(a, p)


def floor(x):
    return np.floor(_arr(x))


def ceil(x):
    return np.ceil(_arr(x))


def sign(x):
    return np.sign(_arr(x))
