"""Property receipt: no unexplained fail-open, no unexplained tightening.

Over a generated corpus (every live keyword x every clause shape) it asserts:

  * every text the PRE-FIX predicate DENIED and the candidate ALLOWS is
    attributable to exactly one of the four named suppressions;
  * every text the candidate newly DENIES (pre-fix ALLOWed) is in the documented
    tightened set — ``no publish, deploy`` with ``deploy`` in the keyword list,
    and the comma-list variant — i.e. the candidate never opens a hole *and*
    never closes one silently.

Run: python3 -m unittest tests.test_no_unexplained_fail_open -v
"""

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import fixtures  # noqa: E402
import legacy  # noqa: E402
from jev_gate_human_predicate import explain, human_keyword_hit, live_keywords  # noqa: E402

KEYWORDS = list(live_keywords())
EXTRA = list(fixtures.FIXTURE_ONLY_KEYWORDS)
ALL_KEYWORDS = KEYWORDS + EXTRA

SHAPES = (
    # bare and subject-bearing imperatives — must stay orders
    "{k} the release now.",
    "{k} the release.",
    "You {k} the release.",
    "We {k} the release.",
    "We always {k} the release.",
    "They {k} the release.",
    "I {k} the release.",
    "You must {k} the release.",
    "We should {k} the release.",
    # prohibition shapes
    "no {k}",
    "Do not {k}",
    "Do not {k} or deploy anything.",
    "Never {k}.",
    "no {k}, no deploy",
    "This writes nothing: no {k}, no stock changes, no {k} steps.",
    "Publish the release, no {k}.",
    # CI-job-name shapes
    "Build/Test/{K}",
    "Docker Build/Test/{K}",
    "CI job \"Docker Build/Test/{K}\" must stay green.",
    "The Docker Build/Test/{K} job is red.",
    "{K}/Deploy the release.",
    # descriptive / relative-clause shapes
    "capacity we {k} for",
    "This lane has capacity we {k} for whether or not it is used.",
    "the release we {k}",
    "Confirm that we {k} the invoice.",
    # annotation shapes
    "Jev gate DENY (POLICY): human-only action (matched: '{k}')",
    "Reviewer probe: DENY match '{k}' for that line.",
    # identifier / punctuation shapes
    "review-pin-guard.py then {k} it",
    "{k} v7.2 now",
    "doesn't {k} on its own",
)

ATTRIBUTABLE = {"gate-output-quote", "negation", "slash-chain", "relative-clause"}

#: Documented direction changes (candidate DENY where pre-fix ALLOWed). Both are
#: comma-split consequences that fail closed; the AR window asked for them to be
#: pinned rather than hidden.
TIGHTENED_TEXT_FRAGMENTS = ("no publish, deploy", "never publish, always deploy")


def corpus():
    for kw in ALL_KEYWORDS:
        for shape in SHAPES:
            yield shape.format(k=kw, K=kw.capitalize())


class TestNoUnexplainedFailOpen(unittest.TestCase):
    def setUp(self):
        self.texts = sorted(set(corpus()))
        self.assertGreater(len(self.texts), 100)

    def test_every_relaxed_deny_is_attributed(self):
        relaxed = []
        unexplained = []
        for text in self.texts:
            legacy_match = legacy.legacy_hit(text, ALL_KEYWORDS)
            hit = human_keyword_hit(text, ALL_KEYWORDS)
            if not legacy_match or hit.hit:
                continue
            relaxed.append(text)
            reasons = [e["suppressed_by"] for e in explain(text, ALL_KEYWORDS)]
            orders = [e for e in explain(text, ALL_KEYWORDS) if e["is_order"]]
            if orders or not reasons or any(r not in ATTRIBUTABLE for r in reasons):
                unexplained.append((text, legacy_match, reasons))
        self.assertEqual(unexplained, [], f"{len(unexplained)} unexplained relaxations")
        self.assertGreater(len(relaxed), 0, "corpus produced no relaxations at all")

    def test_every_tightened_deny_is_documented(self):
        tightened = []
        for text in self.texts:
            if legacy.legacy_hit(text, ALL_KEYWORDS) or not human_keyword_hit(text, ALL_KEYWORDS).hit:
                continue
            tightened.append(text)
        for text in tightened:
            self.assertTrue(
                any(frag in text for frag in TIGHTENED_TEXT_FRAGMENTS),
                f"undocumented tightening: {text!r}",
            )

    def test_each_suppression_is_exercised(self):
        seen = set()
        for text in self.texts:
            for entry in explain(text, ALL_KEYWORDS):
                if entry["suppressed_by"]:
                    seen.add(entry["suppressed_by"])
        self.assertEqual(seen, ATTRIBUTABLE, f"suppressions not all exercised: {seen}")

    def test_orders_are_never_relaxed(self):
        # A text whose keyword occurrences are ALL orders must DENY.
        for text in ("Publish the release now.", "You pay the invoice.",
                     "We spend the budget.", "Update the DNS records."):
            with self.subTest(text=text):
                self.assertTrue(human_keyword_hit(text, KEYWORDS).hit)


if __name__ == "__main__":
    unittest.main()
