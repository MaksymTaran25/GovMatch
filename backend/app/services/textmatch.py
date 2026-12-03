"""Keyword tests that respect word boundaries.

A plain `needle in text` reads "ai" into "raised" and "epa" into "department".
Every keyword table in this package is matched with one of the two tests here.
"""
from __future__ import annotations

import re
from functools import lru_cache

_SHORT = 3  # a needle this short is an abbreviation, never a stem


@lru_cache(maxsize=None)
def _word(needle: str) -> re.Pattern:
    return re.compile(rf"(?<![a-z0-9]){re.escape(needle)}(?![a-z0-9])")


@lru_cache(maxsize=None)
def _stem(needle: str) -> re.Pattern:
    return re.compile(rf"(?<![a-z0-9]){re.escape(needle)}")


def has_word(text: str, needle: str) -> bool:
    """`needle` appears in `text` as a whole word or phrase, in any case."""
    needle = needle.strip().lower()
    return bool(needle) and bool(_word(needle).search(text.lower()))


def has_stem(text: str, needle: str) -> bool:
    """`needle` starts a word of `text`: "manufactur" finds "manufacturing".

    A needle of three letters or fewer has to be the whole word, so "ai" finds
    "AI-powered" and not "aim".
    """
    needle = needle.strip().lower()
    if len(needle) <= _SHORT:
        return has_word(text, needle)
    return bool(_stem(needle).search(text.lower()))


def any_stem(text: str, needles) -> bool:
    return any(has_stem(text, n) for n in needles)
