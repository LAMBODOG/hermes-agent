"""Build ``jev_gate_sha5790.patch`` from the shipped module.

The post-fix side is GENERATED from ``jev_gate_human_predicate.py`` so the diff can
never drift from the module that ships, and the tests that pin the module also pin
the patch.

Run: python3 patch/build_patch.py
"""

from __future__ import annotations

import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
MODULE = os.path.join(ROOT, "jev_gate_human_predicate.py")
PRE = os.path.join(HERE, "pre", "jev_gate.py")
POST = os.path.join(HERE, "post", "jev_gate.py")
PATCH = os.path.join(HERE, "jev_gate_sha5790.patch")

PREAMBLE = '''"""POST-FIX shape of the jev-gate HUMAN branch — generated from the candidate.

Do not edit by hand: ``patch/build_patch.py`` regenerates it from
``jev_gate_human_predicate.py``. The adapter at the bottom keeps the pre-fix
``_human_hit`` entry point, so the caller in ``jev_gate.py`` needs no change beyond
passing the live keyword list. ``apply_sha5790.py`` performs the splice on the real
file, keeping a backup.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import Iterable, Sequence

_HERE = os.path.dirname(os.path.abspath(__file__))
LIVE_KEYWORDS_FILE = os.path.join(_HERE, "live_keywords.json")

'''


def _module_body() -> str:
    with open(MODULE) as fh:
        src = fh.read()
    marker = "# ---------------------------------------------------------------------------\n# SHA-5790 splice A"
    idx = src.index(marker)
    body = src[idx:]
    # The module's own __main__ probe is not part of the splice.
    probe = '\n\nif __name__ == "__main__":'
    if probe in body:
        body = body[: body.index(probe)] + "\n"
    return body


def _adapter() -> str:
    return '''

# ---------------------------------------------------------------------------
# Adapter: the gate's existing entry point
# ---------------------------------------------------------------------------


def _human_hit(text, keywords=None):
    """POST-FIX: same name, same call shape, corrected predicate.

    Returns the matched keyword (truthy) or None, which is the pre-fix return
    convention. ``apply_sha5790.py --return-convention`` exists because the live
    body could not be read from this lane; verify it against the real file.

    ``live_keywords.json`` (derived from the live gate) must sit next to this
    module; there is no built-in keyword list (SHA-5790 DO 4).
    """
    kws = live_keywords() if keywords is None else keywords
    hit = human_keyword_hit(text, kws)
    return hit.match if hit.hit else None
'''


def main() -> int:
    os.makedirs(os.path.dirname(POST), exist_ok=True)
    body = _module_body()
    with open(POST, "w") as fh:
        fh.write(PREAMBLE + body + _adapter())
    rel_pre = os.path.relpath(PRE, HERE)
    rel_post = os.path.relpath(POST, HERE)
    result = subprocess.run(
        ["diff", "-u", rel_pre, rel_post], cwd=HERE, capture_output=True, text=True
    )
    if result.returncode not in (0, 1):
        print(result.stderr, file=sys.stderr)
        return result.returncode
    with open(PATCH, "w") as fh:
        fh.write(result.stdout)
    lines = result.stdout.count("\n")
    print(f"wrote {POST}")
    print(f"wrote {PATCH}  ({lines} diff lines)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
