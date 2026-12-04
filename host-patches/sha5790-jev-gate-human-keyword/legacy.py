"""The pre-fix predicate, reconstructed from SHA-5790's description of it.

This is NOT an import of the live ``jev_gate.py`` (unreachable from this host);
it is the algorithm the card describes: "``_human_hit`` splits the prefix segment
on ``[.;:•*]`` only, so a comma-separated prohibition list never yields a segment
that starts with a negation".

Used by ``differential.py`` and ``tests/test_no_unexplained_fail_open.py`` as the
baseline the candidate is compared against.
"""

from __future__ import annotations

import re

_LEGACY_SPLIT = re.compile(r"[.;:\u2022*]")
_LEGACY_WORD = re.compile(r"[\w'-]+")
_LEGACY_NEG = re.compile(
    r"\b(?:no|not|never|without|none|nor|zero|cannot|can't|won't|don't|doesn't)\b",
    re.IGNORECASE,
)


def keyword_pattern(keywords):
    terms = sorted({k.strip().lower() for k in keywords if k and k.strip()}, key=len, reverse=True)
    return re.compile(
        r"(?<![\w-])(?:" + "|".join(re.escape(t) for t in terms) + r")(?:s|es|ed|d|ing|er|ers)?(?![\w-])",
        re.IGNORECASE,
    )


def legacy_hit(text, keywords):
    """Return the matched keyword when the pre-fix predicate would flag ``text``."""
    if not text:
        return None
    pattern = keyword_pattern(keywords)
    for segment in _LEGACY_SPLIT.split(text):
        if not segment.strip():
            continue
        m = pattern.search(segment)
        if not m:
            continue
        prefix_words = _LEGACY_WORD.findall(segment[: m.start()])
        if prefix_words and _LEGACY_NEG.fullmatch(prefix_words[0]):
            continue
        return m.group(0)
    return None
