"""DONE-MEANS 3: offline replay of real card text through the candidate.

Replays the FULL title + description of the affected cards as a puller payload
(``title`` and ``text`` fields, the shape the ``jev-gate`` client skill documents),
through the candidate, and through the live gate for the before column.

  SHA-5753  must ALLOW  (the comma-list prohibition card — TELOS)
  SHA-5770  must ALLOW  (the CI-job-name / dotted-identifier card — TELOS)
  SHA-5704  out of scope (its DENY is the focus lock, per the card's NOTE); the
            live bypasses are measured and printed, not claimed
  SHA-5790  this card itself — reported as measured, including the residual

Run: python3 replay_issues.py [--no-live]
"""

from __future__ import annotations

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from differential import classify_live  # noqa: E402
from jev_gate_human_predicate import classify_payload, live_keywords  # noqa: E402

REQUIRED_ALLOW = ("SHA-5753", "SHA-5770")


def load_cards() -> dict:
    path = os.path.join(HERE, "issue_texts.json")
    with open(path) as fh:
        return json.load(fh)


def payload_for(card: dict) -> dict:
    return {
        "title": card.get("title") or "",
        "text": card.get("description") or "",
        "actor": "pi",
        "wake_type": "dispatch",
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8755/v1/classify")
    ap.add_argument("--no-live", action="store_true")
    args = ap.parse_args()

    keywords = live_keywords()
    cards = load_cards()
    print(f"candidate keywords (live-derived): {keywords}\n")
    failures = []
    for ident in ("SHA-5753", "SHA-5770", "SHA-5704", "SHA-5790"):
        card = cards.get(ident)
        if not card:
            print(f"{ident}: MISSING from issue_texts.json — re-run fetch_issues.py")
            failures.append(ident)
            continue
        body = classify_payload(payload_for(card), keywords)
        live = ({"decision": "skipped", "labels": []} if args.no_live
                else classify_live(args.url, (card.get("title") or "") + "\n\n"
                                  + (card.get("description") or "")))
        line = (f"{ident}: candidate={body['decision']:<5} "
                f"(field={body['field'] or '-'}, match={body['match']!r})  "
                f"live={live.get('decision')} labels={live.get('labels')}")
        print(line)
        if ident in REQUIRED_ALLOW and body["decision"] != "ALLOW":
            failures.append(ident)
        if body["decision"] != "ALLOW":
            print(f"    residual order in {ident}: {body['reason']}")

    print()
    # The card's own body is reported honestly: it quotes imperative fixtures in
    # backticks on purpose, and a backtick-quoting rule is out of scope.
    own = classify_payload(payload_for(cards["SHA-5790"]), keywords) if "SHA-5790" in cards else {}
    if own.get("decision") == "DENY":
        print("NOTE: SHA-5790's own body still carries an order by its own rule "
              f"(field={own['field']}, match={own['match']!r}). See REPORT.md §7 "
              "for the measured residual and why a backtick rule is out of scope.")

    # focus-lock bypasses are measured, not assumed (AR finding 5).
    if not args.no_live:
        for probe, extra in (("lane-bank-review", {"lane": "bank-review"}),
                             ("focus-ok", {"focus_ok": True})):
            req = {"text": "hello", **extra, "actor": "pi"}
            import urllib.request

            r = urllib.request.Request(args.url, data=json.dumps(req).encode(),
                                       headers={"content-type": "application/json"})
            with urllib.request.urlopen(r, timeout=20) as fh:
                ans = json.load(fh)
            print(f"focus-lock bypass {probe}: {ans.get('decision')} {ans.get('labels')}")

    print()
    if failures:
        print("DONE-MEANS #3: FAIL — " + ", ".join(failures))
        return 1
    print("DONE-MEANS #3: SHA-5753=ALLOW, SHA-5770=ALLOW (both replayed offline "
          "through the candidate)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
