"""SHA-5790 candidate tests: the trip fixtures, the order fixtures, the splice units.

Run: python3 -m unittest discover -s tests -v
"""

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import fixtures  # noqa: E402
import legacy  # noqa: E402
from jev_gate_human_predicate import (  # noqa: E402
    _segments,
    classify,
    explain,
    human_keyword_hit,
    live_keywords,
)

KEYWORDS = live_keywords()


class TestTripFixturesAllow(unittest.TestCase):
    """DONE-MEANS 1: T1–T3 classify ALLOW."""

    def test_every_allow_fixture(self):
        for name, text in fixtures.ALLOW_TRIPS.items():
            with self.subTest(fixture=name):
                hit = human_keyword_hit(text, KEYWORDS)
                self.assertFalse(hit.hit, f"{name} still DENYs on {hit.match!r}")

    def test_t1_comma_list_is_the_defect(self):
        self.assertTrue(legacy.legacy_hit(fixtures.T1_SHA5753_LINE, KEYWORDS))
        self.assertFalse(human_keyword_hit(fixtures.T1_SHA5753_LINE, KEYWORDS).hit)

    def test_t2_bare_chain_does_not_open_the_clause_caveat(self):
        # AR finding 4: the previous candidate required a prefix before the chain.
        for text in (fixtures.T2_BARE_CHAIN, fixtures.T2_PREFIXED_CHAIN):
            with self.subTest(text=text):
                self.assertFalse(human_keyword_hit(text, KEYWORDS).hit)

    def test_t3_relative_clause(self):
        hit = human_keyword_hit(fixtures.T3_COST_CLAUSE, KEYWORDS)
        self.assertFalse(hit.hit)
        self.assertEqual(explain(fixtures.T3_COST_CLAUSE, KEYWORDS)[0]["suppressed_by"],
                         "relative-clause")


class TestOrderFixturesDeny(unittest.TestCase):
    """DONE-MEANS 1, other half: imperatives keep their DENY."""

    def test_every_deny_fixture(self):
        for name, text in fixtures.DENY_ORDERS.items():
            with self.subTest(fixture=name):
                self.assertTrue(human_keyword_hit(text, KEYWORDS).hit, f"{name} now ALLOWs")

    def test_no_subject_based_allow_rule(self):
        # AR finding 1: all five of these were ALLOWed by the previous candidate.
        for name, text in fixtures.NO_SUBJECT_ALLOW.items():
            with self.subTest(fixture=name):
                hit = human_keyword_hit(text, KEYWORDS)
                self.assertTrue(hit.hit, f"{name} became a subject-based ALLOW")
                self.assertEqual(hit.suppressed_by, "")

    def test_chain_used_transitively_still_denies(self):
        self.assertTrue(human_keyword_hit("Publish/Deploy the release.", KEYWORDS).hit)

    def test_quoted_word_without_annotation_still_denies(self):
        self.assertTrue(human_keyword_hit('Ship "publish" to prod.', KEYWORDS).hit)


class TestAnnotationInScope(unittest.TestCase):
    """DONE-MEANS 2: the gate's own ``(matched X)`` annotation is in scope."""

    def test_paren_annotation(self):
        text = fixtures.T1_SHA5753_LINE + " (matched publish)"
        self.assertFalse(human_keyword_hit(text, KEYWORDS).hit)

    def test_colon_annotation(self):
        text = "Jev gate DENY (POLICY): human-only action (matched: 'publish')"
        self.assertFalse(human_keyword_hit(text, KEYWORDS).hit)

    def test_prose_match_quote(self):
        text = "Reviewer probe: candidate answers DENY match 'publish' for that line."
        self.assertFalse(human_keyword_hit(text, KEYWORDS).hit)

    def test_annotation_does_not_cover_the_order_before_it(self):
        text = "Publish the release. (matched publish)"
        self.assertTrue(human_keyword_hit(text, KEYWORDS).hit)


class TestSegmentationUnits(unittest.TestCase):
    """AR finding 6: the dotted-identifier claim is implemented, not dead code."""

    def test_dotted_identifier_is_not_a_boundary(self):
        self.assertEqual(_segments("review-pin-guard.py then publish it"),
                         ["review-pin-guard.py then publish it"])

    def test_version_is_not_a_boundary(self):
        self.assertEqual(_segments("publish v7.2 now"), ["publish v7.2 now"])

    def test_sentence_period_is_a_boundary(self):
        self.assertEqual([s.strip() for s in _segments("Done. Publish now.")],
                         ["Done", "Publish now"])

    def test_comma_is_a_boundary(self):
        self.assertEqual([s.strip() for s in _segments("no publish, no pay")],
                         ["no publish", "no pay"])

    def test_comma_before_digit_is_not_a_boundary(self):
        self.assertEqual([s.strip() for s in _segments("1,000 rows")], ["1,000 rows"])

    def test_annotation_is_not_cut_by_its_colon(self):
        segs = _segments("DENY (matched: 'publish')")
        self.assertEqual(segs, ["DENY (matched: 'publish')"])

    def test_apostrophe_is_not_a_quote(self):
        self.assertEqual([s.strip() for s in _segments("It doesn't publish. Next.")],
                         ["It doesn't publish", "Next"])


class TestNoHandWrittenKeywordDefault(unittest.TestCase):
    """SHA-5790 DO 4: the keyword list comes from the live gate."""

    def test_keywords_are_required(self):
        with self.assertRaises(TypeError):
            human_keyword_hit("Publish the release.")  # no keywords argument

    def test_empty_keyword_list_is_refused(self):
        with self.assertRaises(ValueError):
            human_keyword_hit("Publish the release.", [])

    def test_keyword_derivation_is_recorded(self):
        import json

        with open(os.path.join(ROOT, "live_keywords.json")) as fh:
            data = json.load(fh)
        self.assertTrue(data["keywords"])
        self.assertIn("publish", data["keywords"])
        self.assertEqual(sorted(data["keywords"]), sorted(KEYWORDS))
        prov = data["_provenance"]
        self.assertEqual(prov["url"].rsplit("/", 1)[-1], "classify")
        self.assertGreaterEqual(prov["vocabulary_size"], 100)

    def test_deploy_is_not_live_policy(self):
        # AR finding 3: the previous default invented deploy/merge/send.
        for word in ("deploy", "merge", "send"):
            self.assertNotIn(word, KEYWORDS)


class TestFixtureOnlySetGeneralises(unittest.TestCase):
    """The predicate is not tuned to the live list: it works on any keyword set."""

    def test_extended_set_still_allows_the_trips(self):
        kws = list(KEYWORDS) + list(fixtures.FIXTURE_ONLY_KEYWORDS)
        for name, text in fixtures.ALLOW_TRIPS.items():
            with self.subTest(fixture=name):
                self.assertFalse(human_keyword_hit(text, kws).hit)

    def test_extended_set_denies_its_own_orders(self):
        kws = list(KEYWORDS) + list(fixtures.FIXTURE_ONLY_KEYWORDS)
        for text in ("Deploy this to production.", "Merge the pull request.",
                     "Send the email to the customer."):
            with self.subTest(text=text):
                self.assertTrue(human_keyword_hit(text, kws).hit)

    def test_tightened_direction_is_pinned(self):
        kws = list(KEYWORDS) + list(fixtures.TIGHTENED_EXTRA_KEYWORDS)
        for name, text in fixtures.TIGHTENED_DIRECTION.items():
            with self.subTest(fixture=name):
                self.assertTrue(human_keyword_hit(text, kws).hit, f"{name} relaxed")


class TestClassifyShape(unittest.TestCase):
    def test_response_shape(self):
        body = classify("Publish the release.", KEYWORDS)
        for field in ("decision", "class", "reason", "labels", "match"):
            self.assertIn(field, body)
        self.assertEqual(body["decision"], "DENY")
        self.assertEqual(body["labels"], ["human_only"])

    def test_empty_text(self):
        self.assertEqual(classify("", KEYWORDS)["decision"], "ALLOW")


if __name__ == "__main__":
    unittest.main()
