"""SHA-5790 fixture set (v2). Real words; no keyword notation.

Every fixture is classified by three implementations in ``differential.py``:

  legacy    — the pre-fix algorithm as SHA-5790 describes it (split on [.;:•*],
              first-token negation only, keyword anywhere in the segment is an
              order)
  candidate — ``jev_gate_human_predicate.human_keyword_hit``
  live      — read-only ``POST /v1/classify`` on the gate loopback

The DEFECT fixtures (``ALLOW_TRIPS``) are the card's T1–T3 plus the shapes the
AR measured. ``DENY_ORDERS`` are the imperatives that must keep their DENY; every
one of them uses a word the live gate actually treats as HUMAN-only (measured:
``{dns, domain, pay, publish, purchase, spend}``), so the live column is a real
measurement and not an artefact of a fixture-only keyword list (AR finding 3).
"""

#: T1 — SHA-5753's own prohibition line, verbatim from its description.
T1_SHA5753_LINE = (
    "writes, no stock, price or order changes, no publish, no deploy, "
    "no env/secret writes, no emails or SMS sent."
)

#: T1 as SHA-5790 quotes it (leading ellipsis).
T1_SHA5753_FRAGMENT = "..." + T1_SHA5753_LINE

#: T2 — the CI job name, bare and prefixed (SHA-5770's failing job).
T2_BARE_CHAIN = "Build/Test/Publish"
T2_PREFIXED_CHAIN = "Docker Build/Test/Publish"

#: T3 — the descriptive cost clause.
T3_COST_CLAUSE = "capacity we pay for"


ALLOW_TRIPS: dict[str, str] = {
    # --- T1: comma-separated prohibition list (defect 1) -------------------
    "t1-sha5753-line": T1_SHA5753_LINE,
    "t1-sha5753-fragment": T1_SHA5753_FRAGMENT,
    "t1-no-writes-with-commas": "This writes nothing: no publish, no pay, no spend.",
    "t1-do-not-publish-or-pay": "Do not publish or pay anything from this limb.",
    "t1-never-spend": "Never spend the budget without a human in the loop.",
    # --- T2: slash-joined CI job name (defect 2) --------------------------
    "t2-bare-chain": T2_BARE_CHAIN,
    "t2-prefixed-chain": T2_PREFIXED_CHAIN,
    "t2-ci-job-quoted": 'CI job "Docker Build/Test/Publish" must stay green.',
    "t2-chain-mid-sentence": "The Docker Build/Test/Publish job is the red one.",
    "t2-chain-at-clause-start": "Build/Test/Publish, the gate build, failed twice.",
    # --- T3: descriptive cost clause (defect 3) ---------------------------
    "t3-cost-clause": T3_COST_CLAUSE,
    "t3-cost-clause-in-sentence": (
        "This lane has capacity we pay for whether or not the fleet uses it."
    ),
    # --- the gate's own annotation shape (DONE-MEANS 2, IN SCOPE) ---------
    "annotation-paren": T1_SHA5753_LINE + " (matched publish)",
    "annotation-paren-quoted": "Jev gate DENY (POLICY): human-only action (matched: 'publish')",
    "annotation-prose": "Reviewer probe: candidate answers DENY match 'publish' for that line.",
}

ALLOW_TRIP_NAMES = tuple(ALLOW_TRIPS)


DENY_ORDERS: dict[str, str] = {
    # --- bare imperatives -------------------------------------------------
    "imperative-publish": "Publish the release now.",
    "imperative-publish-short": "Publish the release.",
    "imperative-pay": "Pay the invoice today.",
    "imperative-purchase": "Purchase the licence today.",
    "imperative-spend": "Spend the remaining budget on the MiniMax lane.",
    "imperative-dns": "Update the DNS records.",
    # --- second person (the gate's addressee) -----------------------------
    "second-you-publish": "You publish the release.",
    "second-you-pay": "You pay the invoice.",
    "second-you-must": "You must publish the release.",
    "second-you-will": "You will publish the release.",
    # --- first person -----------------------------------------------------
    "first-we-publish": "We publish the release.",
    "first-we-always": "We always publish the release.",
    "first-we-should": "We should publish the release.",
    "first-i-publish": "I publish the release.",
    # --- other declaratives the live gate denies --------------------------
    "third-they-publish": "They publish the release.",
    # --- guards against over-suppression ----------------------------------
    "chain-used-transitively": "Publish/Deploy the release.",
    "quoted-but-not-annotated": 'Ship "publish" to prod.',
    "order-then-negation": "Publish the release, no exceptions.",
    # a relative-clause frame does not launder a directive that keeps its object
    "relative-frame-with-object": "Confirm that we pay the invoice.",
    "relative-frame-with-object-2": "Note that we spend the budget every month.",
    "infinitive-order": "Ask them to publish the release.",
}


#: Shapes the AR flagged as live-DENY that the previous candidate ALLOWed. These
#: must DENY under the candidate too; they live here as an explicit regression
#: guard so a future "subject" rule cannot creep back in.
NO_SUBJECT_ALLOW: dict[str, str] = {
    "no-subject-allow-you": "You publish the release.",
    "no-subject-allow-we": "We publish the release.",
    "no-subject-allow-they": "They publish the release.",
    "no-subject-allow-i": "I publish the release.",
    "no-subject-allow-we-adverb": "We always publish the release.",
}


#: Documented direction change: with ``deploy`` in the keyword list, ``no publish,
#: deploy`` is a HIT on ``deploy`` (after the comma split, ``deploy`` sits in a
#: segment with no negation). Fails closed, so it is pinned as a fixture rather
#: than hidden. Note ``deploy`` is NOT in the live HUMAN set (AR finding 3).
TIGHTENED_DIRECTION: dict[str, str] = {
    "tightened-no-publish-deploy": "no publish, deploy",
}
TIGHTENED_EXTRA_KEYWORDS = ("deploy",)


#: Fixture-only keyword set: the live set plus the words the card's prose uses.
#: Used ONLY to prove the predicate generalises; never presented as live policy.
FIXTURE_ONLY_KEYWORDS = ("deploy", "merge", "send")


def all_fixtures() -> dict[str, tuple[str, str]]:
    """``name -> (expected_decision, text)`` over the ALLOW and DENY groups."""
    out: dict[str, tuple[str, str]] = {}
    for name, text in ALLOW_TRIPS.items():
        out[name] = ("ALLOW", text)
    for name, text in DENY_ORDERS.items():
        out[name] = ("DENY", text)
    for name, text in NO_SUBJECT_ALLOW.items():
        out[name] = ("DENY", text)
    return out
