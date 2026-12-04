"""Read-only Linear fetch for SHA-5790 v2 (issue bodies only; no writes)."""
import json
import os
import sys
import urllib.request

KEY = os.environ.get("LINEAR_API_KEY")
Q = """
query($id:String!){
  issue(id:$id){
    identifier title url updatedAt state{name type}
    description
  }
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
    for ident in sys.argv[1:]:
        d = q(Q, {"id": ident})
        if "errors" in d:
            print(ident, "ERROR", json.dumps(d["errors"])[:400])
            continue
        iss = d["data"]["issue"]
        out[ident] = {
            "identifier": iss["identifier"],
            "title": iss["title"],
            "description": iss.get("description") or "",
            "updatedAt": iss.get("updatedAt"),
            "state": (iss.get("state") or {}).get("name"),
        }
        print(ident, "|", iss["title"][:70], "| updated", iss.get("updatedAt"),
              "| desc chars", len(iss.get("description") or ""))
    here = os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(here, "issue_texts.json")
    with open(path, "w") as fh:
        json.dump(out, fh, indent=1)
    print("wrote", path)
