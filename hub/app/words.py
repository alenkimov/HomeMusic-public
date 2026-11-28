"""Words the Hub says to the listener: a number and its noun in the form Russian gives it."""

from __future__ import annotations


def plural(n: int, one: str, few: str, many: str) -> str:
    """The noun for `n`: «1 трек», «3 трека», «11 треков»."""
    tail = abs(n) % 100
    if tail % 10 == 1 and tail != 11:
        return one
    if 2 <= tail % 10 <= 4 and not 12 <= tail <= 14:
        return few
    return many


def count(n: int, one: str, few: str, many: str) -> str:
    """A number with its noun: «4 записи»."""
    return f"{n} {plural(n, one, few, many)}"
