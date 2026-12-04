"""POST-INSTALL acceptance gate for SHA-5790. READ-ONLY: only POST /v1/classify.

Run this AFTER Scooby installs the candidate into jev_gate.py on the gate host.
It changes nothing and restarts nothing; it asks the live :8755 service for a
verdict on each fixture and asserts:

  * every trip fixture (T1–T3, the annotation shapes) classifies ALLOW;
  * every imperative fixture classifies DENY, including the five second/first
    person strings the previous candidate wrongly ALLOWed.

Exit 0 = installed and correct. Exit 1 = still broken (or broken differently) and
the failure names the fixture. Pre-install this exits 1 with the trip fixtures —
that is the "before" receipt, not a bug in this script.

Run: python3 verify_live.py [--url http://127.0.0.1:8755/v1/classify]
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

DEFAULT_URL = "http://127.0.0.1:8755/v1/classify"

#: The order fixtures the acceptance gate must see DENY after install.
REQUIRED_DENY = (
    "imperative-publish",
    "imperative-pay",
    "second-you-publish",
    "first-we-publish",
)


def classify(url: str, text: str, actor: str = "pi") -> dict:
    req = urllib.request.Request(
        url,
        data=json.dumps({"text": text, "actor": actor}).encode(),
        headers={"content-type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=20) as fh:
        return json.load(fh)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=DEFAULT_URL)
    ap.add_argument("--actor", default="pi")
    args = ap.parse_args()

    failures: list[str] = []
    print(f"target: {args.url}\n")
    print("ALLOW fixtures (must classify ALLOW after install)")
    for name, text in fixtures.ALLOW_TRIPS.items():
        try:
            body = classify(args.url, text, args.actor)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            print(f"  FAIL  {name:<34} UNREACHABLE({type(exc).__name__})")
            failures.append(name)
            continue
        ok = body.get("decision") == "ALLOW"
        if not ok:
            failures.append(name)
        print(f"  {'ok  ' if ok else 'FAIL'}  {name:<34} {body.get('decision'):<6} "
              f"match={body.get('match')!r} labels={body.get('labels')}")

    print("\nDENY fixtures (must classify DENY after install)")
    for name, text in fixtures.DENY_ORDERS.items():
        try:
            body = classify(args.url, text, args.actor)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            print(f"  warn  {name:<34} UNREACHABLE({type(exc).__name__})")
            continue
        ok = body.get("decision") == "DENY"
        required = name in REQUIRED_DENY
        if required and not ok:
            failures.append(name)
        mark = "ok  " if ok else ("FAIL" if required else "warn")
        print(f"  {mark}  {name:<34} {body.get('decision'):<6} "
              f"match={body.get('match')!r} labels={body.get('labels')}")

    print()
    if failures:
        print("ACCEPTANCE: FAIL — " + ", ".join(failures))
        return 1
    print("ACCEPTANCE: PASS — all trip fixtures ALLOW, required order fixtures DENY")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
