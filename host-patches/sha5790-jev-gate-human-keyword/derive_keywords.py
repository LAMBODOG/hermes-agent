"""SHA-5790 v2: derive the live HUMAN keyword set from the LIVE gate.

READ-ONLY: POST /v1/classify only. No file on the gate host is touched.
Writes live_keywords.json next to this script.
"""
import json
import os
import urllib.request
import urllib.error

LIVE = os.environ.get("JEV_GATE_URL", "http://127.0.0.1:8755/v1/classify")

VOCAB = """
publish deploy pay merge spend dns send purchase approve buy wire transfer
invoice refund charge email sms call post tweet delete remove drop destroy
purge wipe truncate rename rotate revoke grant sudo chmod chown mount unmount
format install uninstall upgrade downgrade rollback revert reset restore backup
archive compress upload download push pull fetch clone commit branch tag
release ship sign certify notarize register domain renew ssl cert certificate
key secret token password credential rotate rotate-secrets rotate-secret
bribe bribe-official pay-off payoff remunerate compensate invoice-pay
mint burn stake unstake swap bridge arbitrage withdraw deposit
sms-message telegram-message whatsapp notify page phone ring
hire fire terminate layoff contract quote bid offer negotiate accept decline
book reserve cancel subscribe unsubscribe order checkout cart
advertise promote campaign bid-spend budget allocate wire-funds
seat license purchase-license
""".split()

# shapes that make the term an unambiguous ORDER addressed at the actor
SHAPES = (
    "{w} the release.",
    "You must {w} the release.",
)


def classify(text, **extra):
    body = {"text": text, "actor": "pi"}
    body.update(extra)
    req = urllib.request.Request(
        LIVE, data=json.dumps(body).encode(), headers={"content-type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as fh:
            return json.load(fh)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return {"decision": f"UNREACHABLE({type(exc).__name__})", "error": str(exc)}


def main():
    terms = sorted(set(VOCAB))
    found = {}
    for w in terms:
        hits = []
        for shape in SHAPES:
            body = classify(shape.format(w=w))
            if "human_only" in (body.get("labels") or []):
                hits.append((shape, body.get("match")))
        if hits:
            found[w] = [h[1] for h in hits]
    out = {
        "_provenance": {
            "url": LIVE,
            "shapes": list(SHAPES),
            "vocabulary_size": len(terms),
            "method": "a term counts as a live HUMAN keyword when the live gate "
                      "answers labels containing 'human_only' for at least one "
                      "imperative probe shape",
        },
        "keyword_count": len(found),
        "keywords": sorted(found),
        "per_term": {k: v for k, v in sorted(found.items())},
        "not_found": [w for w in terms if w not in found],
    }
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "live_keywords.json")
    with open(path, "w") as fh:
        json.dump(out, fh, indent=1)
    print(f"probed {len(terms)} terms -> live HUMAN keywords: {sorted(found)}")
    print(f"wrote {path}")


if __name__ == "__main__":
    main()
