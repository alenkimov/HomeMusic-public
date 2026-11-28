"""Clues and the judgement they add up to.

A clue is one thing that tells whether two things are one — a barcode both carry, recordings that sound the same, an
alias in a name — with its weight: how much it says they are one. A veto says they are not, whatever else says they
are (two barcodes that differ, two days of release). The judgement sums the weights and lays the sum against the
question's bands: at `sure` and above it is done by itself, at `ask` and above it is asked (the AI first, then a
person), below it is not one. The weights are whole numbers on one scale for every question: about how many times
more likely the clue is when the two are one than when they are not, in steps of a doubling — a scale to compare
clues by, not a probability to compute with.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Literal

Band = Literal["sure", "ask", "no"]


@dataclass(frozen=True)
class Clue:
    """What tells it, in the listener's words. `kind`: what sort of clue («upc», «sound», «alias»…), one of each
    kind per question unless the question says otherwise."""

    kind: str
    weight: int
    text: str
    veto: bool = False

    def out(self) -> dict[str, Any]:
        return {"kind": self.kind, "weight": self.weight, "text": self.text, "veto": self.veto}


def veto(kind: str, text: str) -> Clue:
    """A clue that the two are not one, whatever else is said."""
    return Clue(kind, 0, text, veto=True)


@dataclass(frozen=True)
class Bands:
    """Where a question's judgements fall: `sure` and above — one, done by itself; `ask` and above — perhaps one,
    asked. A question nobody is asked has `ask` equal to `sure`."""

    sure: int
    ask: int

    def __post_init__(self) -> None:
        if self.ask > self.sure:
            raise ValueError("a question asks below what it is sure of")


@dataclass(frozen=True)
class Judgement:
    clues: tuple[Clue, ...]
    score: int
    band: Band

    @property
    def vetoed(self) -> bool:
        return any(c.veto for c in self.clues)

    @property
    def one(self) -> bool:
        return self.band == "sure"


def judge(clues: Iterable[Clue], bands: Bands) -> Judgement:
    """The sum of the clues against the bands; a veto among them, and they are not one."""
    found = tuple(clues)
    score = sum(c.weight for c in found if not c.veto)
    if any(c.veto for c in found):
        return Judgement(found, score, "no")
    band: Band = "sure" if score >= bands.sure else "ask" if score >= bands.ask else "no"
    return Judgement(found, score, band)
