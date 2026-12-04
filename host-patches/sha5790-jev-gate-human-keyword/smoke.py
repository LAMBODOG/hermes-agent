"""Quick fixture smoke run against the candidate only."""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures  # noqa: E402
from jev_gate_human_predicate import classify, explain, live_keywords  # noqa: E402

kws = live_keywords()
print("live-derived keywords:", kws)
bad = 0
for name, (expected, text) in fixtures.all_fixtures().items():
    body = classify(text, kws)
    ok = body["decision"] == expected
    if not ok:
        bad += 1
    print(f"{'ok  ' if ok else 'FAIL'} {name:<34} {body['decision']:<6} {expected:<6} "
          f"match={body['match']!r} {[e['suppressed_by'] for e in explain(text, kws)]}")
print(f"\n{len(fixtures.all_fixtures())} fixtures, {bad} failing")
sys.exit(1 if bad else 0)
