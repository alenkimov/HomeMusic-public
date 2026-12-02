"""Replay checks for lyrics evidence and historical changes."""

from __future__ import annotations

import re
from typing import Any

from app.tidy import rules

_SITE_LINE = re.compile(
    r"(?:(?:https?://|www\.)\S+|(?:t\.me|genius\.com|vk\.com|youtu\.be)/\S+"
    r"|lyrics (?:provided|powered|licensed) by .+|\d+ contributors?|you might also like|translations?|\d*embed)",
    re.I,
)


def removal_evidence(line: str) -> str:
    if _SITE_LINE.fullmatch(line.strip()):
        return "site_line"
    junk = rules.lyric_junk([line])
    return ("embedded_marker" if junk[0].sure else "weak_marker") if junk else "no_marker"


def mask_evidence(line: str, words: list[str]) -> str:
    masks = rules.masks(line)
    if not masks or len(masks) != len(words):
        return "incompatible"
    fits = [rules.fits(mask, word) for mask, word in zip(masks, words, strict=True)]
    if any(fit is None for fit in fits):
        return "incompatible"
    return "strict" if all(fit == "strict" for fit in fits) else "loose"


def compare_removal(case: dict[str, Any]) -> tuple[dict, dict]:
    line = case["line"]
    junk = rules.lyric_junk([line])
    current = ("strong_marker" if junk[0].sure else "weak_marker") if junk else "no_marker"
    evidence = removal_evidence(line)
    quoted = line.strip().casefold() in {ref.strip().casefold() for ref in case.get("confirmed_song_lines", [])}
    if quoted:
        decision = "keep_line"
    elif evidence == "site_line":
        decision = "remove_line"
    elif evidence == "no_marker":
        decision = "keep_line"
    else:
        decision = "needs_evidence"
    return {"marker": current}, {"decision": decision}


def compare_restoration(case: dict[str, Any]) -> tuple[dict, dict]:
    line = case["line"]
    references = case.get("references", [])
    matches = [pair for ref in references if (pair := rules.unmask(line, [ref]))]
    alternatives = {tuple(word.casefold() for word in pair.words) for pair in matches}
    current = rules.unmask(line, references)
    current_fit = None if current is None else ("strict" if current.strict else "loose")
    masks = rules.masks(line)
    candidate = {"decision": "needs_evidence"}
    if not masks:
        candidate = {"decision": "keep_line"}
    elif len(alternatives) > 1:
        candidate = {"decision": "review_conflicting_sources"}
    elif matches and all(pair.strict for pair in matches) and all(any(char.isalpha() for char in mask) for mask in masks):
        candidate = {"decision": "restore_words", "text": rules.put_words(line, matches[0].words)}
    elif matches or (case.get("guess") and mask_evidence(line, case["guess"]) != "incompatible"):
        candidate = {"decision": "review_restoration"}
    return {"mask_found": bool(masks), "first_source_fit": current_fit}, candidate
