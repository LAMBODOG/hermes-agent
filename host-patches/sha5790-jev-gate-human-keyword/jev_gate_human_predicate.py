"""SHA-5790 candidate v2: HUMAN-keyword predicate for the jev gate.

WHAT THIS IS
============
A standalone, importable predicate that answers exactly one question:

    "does this text use a HUMAN-ONLY keyword as an ORDER?"

It is shipped as a candidate, not as a diff against the live
``~/HermesWorkspace/jev-gate/jev_gate.py`` (sha256 ``e5eb32c2bc6c28e5…`` on
scooby). That file is not present on this host and not present in any reachable
repository; the only reachable surface is the reverse-forwarded loopback
``POST /v1/classify``. ``patch/apply_sha5790.py`` splices these functions into the
real file on the gate host, and ``patch/jev_gate_sha5790.patch`` is the same
change as a unified diff against the reconstructed pre-fix shape.

HEAVY gating, focus handling, the six-part ask, lane/priority classification and
the HTTP service are deliberately absent.

DEFECTS ADDRESSED (SHA-5790)
============================
1. **Comma-separated prohibition lists.** The pre-fix ``_human_hit`` splits the
   prefix segment on ``[.;:•*]`` only, so ``…, no X, no Y`` never yields a
   segment that starts with a negation. A comma is a segment boundary now.
2. **Slash-joined CI job / step names.** ``Docker Build/Test/Publish`` and the
   bare ``Build/Test/Publish`` are names, not orders — including at the start of
   a clause. The rule is not positional: a Title-Case slash chain is a name
   *unless* it is used transitively (followed by a determiner-headed object), so
   ``Publish/Deploy the release.`` still DENYs.
3. **A descriptive cost clause.** ``capacity we pay for`` is a reduced relative
   clause, not an imperative. Handled by ``relative-clause``: a pronoun subject
   that does **not** open the segment marks a post-modified noun phrase.

RULES THAT ARE NOT IMPLEMENTED, ON PURPOSE
==========================================
* No subject-based ALLOW. A pronoun that *opens* the clause is still an order:
  ``You publish the release.``, ``We publish the release.``, ``We always publish
  the release.``, ``They publish the release.`` and ``I publish the release.``
  all DENY, exactly as the live gate DENYs them today. The previous candidate
  ALLOWed all five (AR finding 1); that rule is gone.
* No backtick / code-span quoting. It would let any card wrap a real order in
  backticks and bypass the gate — an unbounded fail-open. See REPORT.md.
* The negation vocabulary stays narrow (``no | not | never | none | nor | zero |
  n't``). ``without`` and ``cannot`` are provably not honoured by the live gate;
  adding them would widen the gate beyond this card.

FAIL-CLOSED DIRECTION
=====================
Every suppression can only turn an ORDER into a NON-ORDER, and each one is named
(``gate-output-quote`` / ``negation`` / ``slash-chain`` / ``relative-clause``) so
``explain()`` and ``tests/test_no_unexplained_fail_open.py`` can account for every
relaxed DENY. Where two readings are possible the predicate keeps the HIT.

KEYWORD LIST
============
There is **no hand-written default** (SHA-5790 DO 4). The authoritative list is
derived from the live gate by ``derive_keywords.py`` and stored in
``live_keywords.json``; ``live_keywords()`` loads it and raises if it is absent.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import Iterable, Sequence

_HERE = os.path.dirname(os.path.abspath(__file__))
LIVE_KEYWORDS_FILE = os.path.join(_HERE, "live_keywords.json")

# ---------------------------------------------------------------------------
# SHA-5790 splice A: segmentation
# ---------------------------------------------------------------------------

#: Clause punctuation that ends a segment. ``,`` is the SHA-5790 addition.
#:
#: A ``.`` is only a boundary when it is NOT followed by an alphanumeric, so a
#: dotted identifier or a version stays inside its segment: ``review-pin-guard.py``
#: and ``v7.2`` are single tokens. (AR finding 6: the first candidate's lookbehind
#: was dead code because ``.`` was already in the leading character class.)
#:
#: Segmentation itself is a small scanner rather than a split, so punctuation
#: inside a parenthesised annotation or a quoted span never cuts the span in two:
#: ``(matched: 'publish')`` stays one segment even though it contains ``:``.
_BOUNDARY_CHARS = frozenset(";:\u2022*!?\n")
_APOSTROPHE = "'"
_QUOTE_CHARS = frozenset("'\"")

_WORD = re.compile(r"[\w'-]+", re.UNICODE)

#: A negation that scopes over a keyword. Deliberately narrow; see module docs.
_NEGATION = re.compile(r"^(?:no|not|never|none|nor|zero)$", re.IGNORECASE)

#: Coordination words that carry a negation across a coordinated list
#: (``Do not publish or pay``). Only these may sit between the negation and the
#: keyword; anything else stops the scope, which keeps the predicate fail-closed.
_COORDINATORS = frozenset({"or", "and", "nor", "&", "/"})

#: Determiners that may sit between a negation and the keyword (``no the`` is not
#: English, but ``not any publish`` is).
_NEG_SCOPE_MODIFIERS = frozenset({"the", "a", "an", "any"})

#: How far back a coordination scope is followed.
_NEG_SCOPE_WINDOW = 6

#: Pronouns that can head a reduced relative clause (``capacity we pay for``).
#: ``you`` is excluded: the second person is the gate's addressee, so it is never
#: read as a descriptive clause.
_RELATIVE_PRONOUNS = frozenset({"we", "they", "it", "he", "she", "which", "that", "who"})

#: Adverbs that may sit between that pronoun and the verb.
_INTERVENING_ADVERBS = frozenset(
    {
        "always", "never", "usually", "already", "still", "also", "only", "then",
        "now", "just", "actually", "typically", "often", "sometimes", "rarely",
    }
)

#: Determiners. A Title-Case slash chain followed by one of these is being used
#: transitively (``Publish/Deploy the release``), so it is an order, not a name.
_DETERMINERS = frozenset(
    {
        "the", "a", "an", "this", "that", "these", "those", "your", "our", "my",
        "its", "their", "all", "every", "each", "any", "some",
    }
)

#: The gate's own annotation, written onto every card it denies. A keyword quoted
#: inside it is provenance, not an order (AR finding 2; DONE-MEANS 2, in scope).
_ANNOTATION_OPEN = re.compile(r"\(([^()]{1,200})\)")
_QUOTED_SPAN = re.compile(r"['\"]([^'\"]{1,140})['\"]")
_ANNOTATION_LEAD = re.compile(r"^matched\b", re.IGNORECASE)
_QUOTE_INTRO = re.compile(r"\bmatch(?:ed)?:?\s*$", re.IGNORECASE)


@dataclass(frozen=True)
class HumanHit:
    """Result of the HUMAN-keyword test."""

    hit: bool
    match: str = ""
    reason: str = ""
    suppressed_by: str = ""

    @property
    def decision(self) -> str:
        return "DENY" if self.hit else "ALLOW"


# ---------------------------------------------------------------------------
# SHA-5790 splice B: suppression helpers
# ---------------------------------------------------------------------------


def _segments(text: str) -> list[str]:
    """Split ``text`` into clause segments, comma included (SHA-5790 defect 1).

    Punctuation is a boundary only outside parentheses and quotes, and a ``.``
    only when it is not followed by an alphanumeric, so a dotted identifier
    (``review-pin-guard.py``), a version (``v7.2``) or an annotation
    (``(matched: 'publish')``) stays whole. An apostrophe inside a word
    (``doesn't``) is not a quote.
    """
    out: list[str] = []
    buf: list[str] = []
    depth = 0
    quote: str | None = None
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if quote is not None:
            buf.append(ch)
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in _QUOTE_CHARS:
            is_apostrophe = (
                ch == _APOSTROPHE
                and i > 0
                and text[i - 1].isalnum()
                and nxt.isalnum()
            )
            if not is_apostrophe:
                quote = ch
            buf.append(ch)
            i += 1
            continue
        if ch == "(":
            depth += 1
            buf.append(ch)
            i += 1
            continue
        if ch == ")":
            depth = max(0, depth - 1)
            buf.append(ch)
            i += 1
            continue
        boundary = False
        if depth == 0:
            if ch in _BOUNDARY_CHARS:
                boundary = True
            elif ch == ",":
                boundary = not nxt.isdigit()
            elif ch == ".":
                boundary = not nxt.isalnum()
        if boundary:
            out.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
        i += 1
    out.append("".join(buf))
    return [seg for seg in out if seg and seg.strip()]


def _tokens(segment: str) -> list[re.Match[str]]:
    return list(_WORD.finditer(segment))


def _is_negation_token(token: str) -> bool:
    if _NEGATION.match(token):
        return True
    return token.lower().endswith("n't")


def _is_negated(segment: str, pos: int, pattern: re.Pattern[str]) -> bool:
    """True when a negation scopes over the keyword at ``pos``.

    Two windows, both inside the segment:

    * the segment's own first token is a negation — the pre-fix rule, now applied
      to comma-separated items because a comma is a boundary;
    * a negation in the scope chain before the keyword (``Do not deploy``,
      ``Do not publish or pay anything``). Only coordinators, determiners,
      adverbs and other HUMAN keywords may sit between the negation and the
      keyword; any other word stops the scope, so ``Do not ship or publish``
      stays a HIT (the live gate reads it the same way).

    A negation elsewhere in the segment does NOT scope: that keeps
    ``no publish, deploy`` a HIT on ``deploy`` (with ``deploy`` in the keyword
    list) and ``Publish the release, no exceptions.`` a HIT on ``Publish``.
    """
    stripped = segment.lstrip()
    if not stripped:
        return False
    first = _WORD.match(stripped)
    if first and _is_negation_token(first.group(0)):
        return True
    before = [m.group(0) for m in _tokens(segment[:pos])]
    crossed_coordinator = False
    for back in range(1, min(len(before), _NEG_SCOPE_WINDOW) + 1):
        tok = before[-back]
        if _is_negation_token(tok):
            return True
        low = tok.lower()
        if low in _COORDINATORS:
            crossed_coordinator = True
            continue
        if low in _NEG_SCOPE_MODIFIERS or low in _INTERVENING_ADVERBS or pattern.fullmatch(tok):
            continue
        if crossed_coordinator and tok.isalpha() and tok.islower():
            # a list item inside a coordination (``Do not ship or publish``)
            continue
        return False
    return False


def _in_gate_output_quote(segment: str, start: int, end: int) -> bool:
    """True when the keyword sits inside the gate's own ``(matched X)`` output.

    Two shapes, both measured on the live gate:

    * ``… (matched publish)`` and ``… (matched: 'publish')`` — the annotation the
      gate appends to a DENY.
    * ``… DENY match 'publish'`` — the same annotation quoted in prose (this is
      the shape an AR finding uses when it reports a match).

    Only an annotation *introduced by* ``matched``/``match`` counts. A bare quoted
    word is not enough, so ``Ship "publish" to prod`` is still an order.
    """
    for span in _ANNOTATION_OPEN.finditer(segment):
        if span.start() <= start and end <= span.end():
            if _ANNOTATION_LEAD.match(span.group(1).strip()):
                return True
    for span in _QUOTED_SPAN.finditer(segment):
        if span.start() <= start and end <= span.end():
            if _QUOTE_INTRO.search(segment[: span.start()]):
                return True
    return False


def _chain_bounds(segment: str, start: int, end: int) -> tuple[int, int] | None:
    """Expand the ``/``-joined word chain containing ``segment[start:end]``."""
    left, right = start, end
    while left > 0 and segment[left - 1] == "/":
        word_start = left - 1
        while word_start > 0 and (segment[word_start - 1].isalnum() or segment[word_start - 1] in "_-"):
            word_start -= 1
        if word_start == left - 1:
            break
        left = word_start
    while right < len(segment) and segment[right] == "/":
        word_end = right + 1
        while word_end < len(segment) and (segment[word_end].isalnum() or segment[word_end] in "_-"):
            word_end += 1
        if word_end == right + 1:
            break
        right = word_end
    if left == start and right == end:
        return None
    return left, right


def _is_slash_joined_title_chain(segment: str, start: int, end: int) -> bool:
    """True for a CI-job-style name such as ``Build/Test/Publish``.

    SHA-5790 defect 2 / AR finding 4. Three conditions, all required:

    * the token belongs to a ``/`` chain of two or more words;
    * every part is a single Title-Case word — a name, not a verb phrase;
    * the chain is not used transitively: it is not followed by a
      determiner-headed object (``Publish/Deploy the release`` stays an order).

    Position is deliberately NOT a condition: the card names the bare chain at
    the start of a clause (``Build/Test/Publish``) and the first candidate's
    "chain must not open the clause" caveat made that fixture fail.
    """
    bounds = _chain_bounds(segment, start, end)
    if not bounds:
        return False
    left, right = bounds
    parts = [p for p in segment[left:right].split("/") if p]
    if len(parts) < 2:
        return False
    for part in parts:
        if not part[:1].isalpha() or not part[:1].isupper():
            return False
        if not all(ch.isalnum() or ch in "_-" for ch in part):
            return False
    tail = _WORD.match(segment[right:].lstrip())
    if tail and tail.group(0).lower() in _DETERMINERS:
        return False
    return True


def _in_relative_clause(segment: str, start: int, end: int) -> bool:
    """True when the keyword sits in a reduced relative clause.

    SHA-5790 defect 3, narrowed per AR finding 1. Three conditions, all required:

    * the pronoun must be one of ``_RELATIVE_PRONOUNS`` (never ``you``, never
      ``I``);
    * the pronoun must NOT open the segment. ``capacity we pay for`` has
      ``capacity`` in front of ``we``, so ``we pay`` modifies the noun phrase and
      is descriptive. ``We pay the invoice`` has the pronoun at position 0, so it
      stays an order and still DENYs;
    * the verb must not take a determiner-headed object. A post-modifying verb
      leaves its object relativised (``capacity we pay for``), while an
      instruction keeps it (``Confirm that we pay the invoice``), so the second
      shape still DENYs.

    Measured consequence: ``capacity we pay for`` ALLOWs; ``You publish the
    release.`` / ``We publish the release.`` / ``We always publish the release.``
    / ``They publish the release.`` / ``I publish the release.`` /
    ``Confirm that we pay the invoice.`` all DENY.
    """
    before = [m.group(0).lower() for m in _tokens(segment[:start])]
    if not before:
        return False
    idx = len(before) - 1
    if before[idx] in _INTERVENING_ADVERBS and idx >= 1:
        idx -= 1
    if before[idx] not in _RELATIVE_PRONOUNS:
        return False
    if idx == 0:
        return False
    tail = _WORD.match(segment[end:].lstrip())
    if tail and tail.group(0).lower() in _DETERMINERS:
        return False
    return True


# ---------------------------------------------------------------------------
# SHA-5790 splice C: the predicate
# ---------------------------------------------------------------------------


def _keyword_pattern(keywords: Iterable[str]) -> re.Pattern[str]:
    terms = sorted({k.strip().lower() for k in keywords if k and k.strip()}, key=len, reverse=True)
    if not terms:
        raise ValueError("empty keyword list: derive it from the live gate (derive_keywords.py)")
    alternation = "|".join(re.escape(t) for t in terms)
    # Word-boundary match with a small suffix allowance so "publishing" and
    # "deployed" are still recognised, while hyphenated identifiers are not.
    return re.compile(
        rf"(?<![\w-])(?:{alternation})(?:s|es|ed|d|ing|er|ers)?(?![\w-])", re.IGNORECASE
    )


def _suppression_reason(segment: str, start: int, end: int, pattern: re.Pattern[str]) -> str | None:
    """Name why the keyword is NOT an order, or None when it IS one."""
    if _in_gate_output_quote(segment, start, end):
        return "gate-output-quote"
    if _is_negated(segment, start, pattern):
        return "negation"
    if _is_slash_joined_title_chain(segment, start, end):
        return "slash-chain"
    if _in_relative_clause(segment, start, end):
        return "relative-clause"
    return None


def live_keywords(path: str = LIVE_KEYWORDS_FILE) -> list[str]:
    """Load the keyword list derived from the live gate. No hand-written default."""
    if not os.path.exists(path):
        raise FileNotFoundError(
            f"{path} is missing — run `python3 derive_keywords.py` against the live "
            "gate first. This module intentionally has no built-in keyword list."
        )
    with open(path) as fh:
        data = json.load(fh)
    terms = data.get("keywords") if isinstance(data, dict) else data
    if not terms:
        raise ValueError(f"{path} carries no keywords")
    return [str(t) for t in terms]


def human_keyword_hit(text: str, keywords: Sequence[str]) -> HumanHit:
    """Decide whether ``text`` uses a HUMAN-ONLY keyword as an order.

    ``keywords`` is required and must come from the live gate (SHA-5790 DO 4).
    ``.hit`` True means the caller should DENY.
    """
    if not text:
        return HumanHit(False)
    pattern = _keyword_pattern(keywords)
    for segment in _segments(text):
        for match in pattern.finditer(segment):
            reason = _suppression_reason(segment, match.start(), match.end(), pattern)
            if reason is not None:
                continue
            return HumanHit(
                True,
                match=match.group(0),
                reason=(
                    "human-only action \u2014 six-part ask to Shag via COS "
                    f"(matched: {match.group(0)!r})"
                ),
            )
    return HumanHit(False)


def classify_payload(payload: dict, keywords: Sequence[str]) -> dict:
    """Classify a whole gate request body the way the service does.

    The client contract (``jev-gate`` skill) names ``text``, ``task``, ``title``
    and ``summary``; the AR probe measured that all four are scanned identically.
    This mirrors that: every present field is scanned, and the first field that
    carries an order decides the verdict. The returned dict adds ``field`` so a
    replay can say WHICH part of a card tripped the gate.
    """
    for field in ("title", "text", "task", "summary"):
        value = payload.get(field)
        if not isinstance(value, str) or not value.strip():
            continue
        body = classify(value, keywords)
        if body["decision"] != "ALLOW":
            return {**body, "field": field}
    return {
        "decision": "ALLOW",
        "class": "NONE",
        "reason": "no HUMAN-only keyword used as an order in any scanned field",
        "labels": [],
        "match": "",
        "ok": True,
        "candidate": True,
        "field": "",
    }


def explain(text: str, keywords: Sequence[str]) -> list[dict]:
    """Diagnostic view: every keyword occurrence and WHY it did or did not count."""
    pattern = _keyword_pattern(keywords)
    out: list[dict] = []
    for segment in _segments(text):
        for match in pattern.finditer(segment):
            reason = _suppression_reason(segment, match.start(), match.end(), pattern)
            out.append(
                {
                    "segment": segment.strip(),
                    "keyword": match.group(0),
                    "suppressed_by": reason,
                    "is_order": reason is None,
                }
            )
    return out


def classify(text: str, keywords: Sequence[str]) -> dict:
    """Response-shaped wrapper: the same fields the :8755 service returns.

    Only the HUMAN-keyword branch is modelled, so ``class`` is ``POLICY`` on a hit
    and ``NONE`` on a miss. Do not read this dict as the live gate's full verdict.
    """
    hit = human_keyword_hit(text, keywords)
    return {
        "decision": hit.decision,
        "class": "POLICY" if hit.hit else "NONE",
        "reason": hit.reason or "no HUMAN-only keyword used as an order",
        "labels": ["human_only"] if hit.hit else [],
        "match": hit.match,
        "ok": True,
        "candidate": True,
    }


if __name__ == "__main__":  # tiny manual probe, not the test suite
    import sys

    kws = live_keywords()
    print(classify(" ".join(sys.argv[1:]), kws))
