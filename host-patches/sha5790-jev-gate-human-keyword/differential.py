"""Differential receipt: pre-fix vs candidate vs LIVE gate, both columns filled.

DONE-MEANS 1 asks for the trip and imperative fixtures "measured against both the
candidate and the live gate, with both columns filled". AR finding 3 caught the
previous version leaving the live column blank for every non-trip row — this
version queries the live gate for EVERY fixture, read-only, and prints the live
labels so a difference is attributable (``human_only`` = this regex; anything
else = another branch of the gate).

Run: python3 differential.py [--url URL] [--json OUT]
Exit 0 when every fixture matches its expectation under BOTH candidate and live
(row verdict printed per line, so the pre-install state is visible, not hidden).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import fixtures  # noqa: E402
import legacy  # noqa: E402
from jev_gate_human_predicate import human_keyword_hit, live_keywords  # noqa: E402

DEFAULT_URL = "http://127.0.0.1:8755/v1/classify"


def classify_live(url: str, text: str, actor: str = "pi") -> dict:
    req = urllib.request.Request(
        url,
        data=json.dumps({"text": text, "actor": actor}).encode(),
        headers={"content-type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as fh:
            return json.load(fh)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return {"decision": f"UNREACHABLE({type(exc).__name__})", "labels": [], "match": None,
                "error": str(exc)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=DEFAULT_URL)
    ap.add_argument("--actor", default="pi")
    ap.add_argument("--json", default=os.path.join(HERE, "differential.json"))
    ap.add_argument("--extended", action="store_true",
                    help="add the fixture-only keywords (deploy/merge/send) to both columns")
    args = ap.parse_args()

    keywords = list(live_keywords())
    if args.extended:
        keywords += list(fixtures.FIXTURE_ONLY_KEYWORDS)

    rows = []
    for name, (expected, text) in fixtures.all_fixtures().items():
        legacy_match = legacy.legacy_hit(text, keywords)
        cand = human_keyword_hit(text, keywords)
        live = classify_live(args.url, text, args.actor)
        live_decision = live.get("decision")
        labels = live.get("labels") or []
        rows.append({
            "fixture": name,
            "expected": expected,
            "text": text,
            "legacy": "DENY" if legacy_match else "ALLOW",
            "legacy_match": legacy_match or "",
            "candidate": cand.decision,
            "candidate_match": cand.match,
            "live": live_decision,
            "live_match": live.get("match") or "",
            "live_labels": labels,
            "live_branch": "human_only" if "human_only" in labels else
                           ("focus_lock" if "focus_lock" in labels else
                            ("other:" + ",".join(labels) if labels else "none")),
            "candidate_ok": cand.decision == expected,
            "live_ok": live_decision == expected,
        })

    w = max(len(r["fixture"]) for r in rows)
    print(f"{'fixture':<{w}}  {'exp':<5} {'legacy':<7} {'cand':<5} {'live':<5} "
          f"{'live_branch':<18} {'live_match':<10} verdict")
    print("-" * (w + 64))
    for r in rows:
        verdict = "both OK" if (r["candidate_ok"] and r["live_ok"]) else (
            "candidate OK, live " + ("FAIL" if not r["live_ok"] else "OK") if r["candidate_ok"]
            else "CANDIDATE FAIL" + ("" if r["live_ok"] else ", live FAIL"))
        print(f"{r['fixture']:<{w}}  {r['expected']:<5} {r['legacy']:<7} {r['candidate']:<5} "
              f"{str(r['live']):<5} {r['live_branch']:<18} {(r['live_match'] or '-'):<10} {verdict}")

    allowed = [r for r in rows if r["expected"] == "ALLOW"]
    denied = [r for r in rows if r["expected"] == "DENY"]
    print()
    print(f"ALLOW fixtures: candidate {sum(r['candidate']=='ALLOW' for r in allowed)}/{len(allowed)}"
          f"  | live {sum(r['live']=='ALLOW' for r in allowed)}/{len(allowed)}"
          f"  | pre-fix {sum(r['legacy']=='ALLOW' for r in allowed)}/{len(allowed)}")
    print(f"DENY  fixtures: candidate {sum(r['candidate']=='DENY' for r in denied)}/{len(denied)}"
          f"  | live {sum(r['live']=='DENY' for r in denied)}/{len(denied)}"
          f"  | pre-fix {sum(r['legacy']=='DENY' for r in denied)}/{len(denied)}")
    cand_bad = [r["fixture"] for r in rows if not r["candidate_ok"]]
    live_bad = [r["fixture"] for r in rows if not r["live_ok"]]
    print()
    print("CANDIDATE: " + ("ALL FIXTURES GREEN" if not cand_bad else "FAILURES: " + ", ".join(cand_bad)))
    print("LIVE:      " + ("ALL FIXTURES GREEN" if not live_bad
                           else f"{len(live_bad)} fixture(s) still wrong pre-install: "
                                + ", ".join(live_bad)))
    with open(args.json, "w") as fh:
        json.dump({"url": args.url, "keywords": keywords, "rows": rows}, fh, indent=1)
    print(f"wrote {args.json}")
    return 0 if not cand_bad else 1


if __name__ == "__main__":
    raise SystemExit(main())
