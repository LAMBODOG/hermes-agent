"""Reconstructed PRE-FIX shape of the jev-gate HUMAN branch — patch context only.

This is NOT the live file. The live ``jev_gate.py`` (sha256 ``e5eb32c2bc6c28e5…``)
lives on the gate host and is not reachable from this lane, so the pre-fix side of
``jev_gate_sha5790.patch`` is a reconstruction from SHA-5790's own description of
the defect:

    "``_human_hit`` splits the prefix segment on ``[.;:•*]`` only, so a
    comma-separated prohibition list never yields a segment that starts with a
    negation."

It carries only the HUMAN branch. It exists so the change is reviewable as a diff;
the executable path is ``apply_sha5790.py``, which splices into the real file by
AST and keeps a backup.
"""

from __future__ import annotations

import re

#: The live keyword list is the gate's own; it is passed in here, not hard-coded.
HUMAN_KEYWORDS: tuple[str, ...] = ()

_SEGMENT_SPLIT = re.compile(r"[.;:\u2022*]")
_WORD = re.compile(r"[\w'-]+")
_NEGATION = re.compile(r"^(?:no|not|never|none|nor|zero)$", re.IGNORECASE)


def _keyword_re(keywords):
    terms = sorted({k.strip().lower() for k in keywords if k and k.strip()}, key=len, reverse=True)
    return re.compile(
        r"(?<![\w-])(?:" + "|".join(re.escape(t) for t in terms) + r")(?:s|es|ed|d|ing|er|ers)?(?![\w-])",
        re.IGNORECASE,
    )


def _human_hit(text, keywords=None):
    """PRE-FIX: keyword anywhere in a segment whose first token is not a negation."""
    kws = HUMAN_KEYWORDS if keywords is None else keywords
    pattern = _keyword_re(kws)
    for segment in _SEGMENT_SPLIT.split(text or ""):
        if not segment.strip():
            continue
        match = pattern.search(segment)
        if not match:
            continue
        prefix_words = _WORD.findall(segment[: match.start()])
        if prefix_words and _NEGATION.match(prefix_words[0]):
            continue
        return match.group(0)
    return None
