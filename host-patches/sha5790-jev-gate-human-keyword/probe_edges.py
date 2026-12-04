"""Adversarial edge probes for SHA-5790, candidate vs live. Read-only.

These are the shapes a reviewer is most likely to try against the three new rules.
Every row is measured against BOTH implementations and printed, including the rows
that disagree, so nothing about the change hides behind a summary line.

Run: python3 probe_edges.py
"""

from __future__ import annotations

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from differential import classify_live  # noqa: E402
from jev_gate_human_predicate import classify, explain, live_keywords  # noqa: E402

PROBES = {
    # subject / person, the AR finding 1 set
    "you-publish": "You publish the release.",
    "we-publish": "We publish the release.",
    "they-publish": "They publish the release.",
    "i-publish": "I publish the release.",
    "we-always-publish": "We always publish the release.",
    "you-must-publish": "You must publish the release.",
    # negation scope
    "do-not-publish-or-pay": "Do not publish or pay anything.",
    "never-spend": "Never spend the budget without approval.",
    "no-publish-then-deploy": "no publish, deploy",
    "order-then-no-exceptions": "Publish the release, no exceptions.",
    "negation-with-unknown-verb": "Do not ship or publish anything.",
    # slash chains
    "bare-chain": "Build/Test/Publish",
    "prefixed-chain": "Docker Build/Test/Publish",
    "chain-plus-object": "Publish/Deploy the release.",
    "chain-plus-object-2": "Create/Publish the release.",
    "lowercase-chain-in-prohibition": "No publish/deploy steps.",
    # relative clause
    "cost-clause": "capacity we pay for",
    "cost-clause-sentence": "This lane has capacity we pay for whether or not it is used.",
    "relative-frame-with-object": "Confirm that we pay the invoice.",
    "relative-no-object": "the release we publish",
    # annotation
    "annotation-paren": "done (matched publish)",
    "annotation-quoted": "(matched: 'publish')",
    "annotation-prose": "DENY match 'publish'",
    "quote-without-intro": "'publish' is a keyword",
    "annotation-does-not-cover-order": "Publish the release. (matched publish)",
    # dotted identifiers
    "dotted-identifier": "review-pin-guard.py then publish it",
    "version": "publish v7.2 now",
    "sha-hex": "live sha256 starts e5eb32c2bc6c28e5",
    # payload level
    "title-only": "Publish the release now.",
}


def main() -> int:
    keywords = live_keywords()
    print(f"{'probe':<32} {'cand':<5} {'live':<5} {'live_labels':<22} cand_branch")
    print("-" * 100)
    rows = []
    disagree = 0
    for name, text in PROBES.items():
        body = classify(text, keywords)
        live = classify_live("http://127.0.0.1:8755/v1/classify", text)
        branches = [e["suppressed_by"] or "ORDER" for e in explain(text, keywords)]
        if body["decision"] != live.get("decision"):
            disagree += 1
        rows.append({
            "probe": name, "text": text,
            "candidate": body["decision"], "candidate_match": body["match"],
            "live": live.get("decision"), "live_match": live.get("match"),
            "live_labels": live.get("labels"), "candidate_branches": branches,
        })
        print(f"{name:<32} {body['decision']:<5} {str(live.get('decision')):<5} "
              f"{str(live.get('labels')):<22} {branches}")
    print()
    print(f"{len(PROBES)} probes, candidate/live disagree on {disagree}")
    with open(os.path.join(HERE, "probe_edges.json"), "w") as fh:
        json.dump({"keywords": keywords, "rows": rows}, fh, indent=1)
    print("wrote probe_edges.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
