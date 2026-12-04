"""Read-only: fetch the SHA-5704 comments that record the trip-line reword."""
import json
import os
import urllib.request

KEY = os.environ.get("LINEAR_API_KEY")
Q = """
query($id:String!){
  issue(id:$id){ identifier comments(first:60){nodes{createdAt body}} }
}
"""


def q(query, variables):
    req = urllib.request.Request(
        "https://api.linear.app/graphql",
        data=json.dumps({"query": query, "variables": variables}).encode(),
        headers={"Content-Type": "application/json", "Authorization": KEY},
    )
    with urllib.request.urlopen(req, timeout=30) as fh:
        return json.load(fh)


if __name__ == "__main__":
    out = {}
    for ident in ("SHA-5704", "SHA-5753", "SHA-5770"):
        d = q(Q, {"id": ident})
        nodes = d["data"]["issue"]["comments"]["nodes"]
        print(f"=== {ident}: {len(nodes)} comments")
        for n in nodes:
            body = n["body"] or ""
            low = body.lower()
            if "capacity" in low or "pay for" in low or "bank-review" in low or "focus_ok" in low:
                print(f"  {n['createdAt']}: {body[:300]!r}")
                out.setdefault(ident, []).append({"createdAt": n["createdAt"], "body": body})
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "issue_comments.json")
    with open(path, "w") as fh:
        json.dump(out, fh, indent=1)
    print("wrote", path)
