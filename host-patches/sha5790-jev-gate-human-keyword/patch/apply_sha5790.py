"""Splice the SHA-5790 HUMAN-keyword predicate into a live ``jev_gate.py``.

Dry-run by default: it prints the diff and touches nothing. ``--apply`` writes the
file, after copying it to ``<file>.bak-sha5790-<utc>`` and re-parsing the result.

Why a splicer instead of only a ``.patch``: the live file could not be read from
the builder host (SHA-5790 REPORT §0), so its exact context is unknown. This tool
locates ``def _human_hit`` by AST, keeps the live signature, inserts the helpers
above it and replaces the body with an adapter — no line numbers to drift.

It refuses rather than guesses:
  * no module-level ``def _human_hit``            -> exit 2
  * more than one candidate                       -> exit 2
  * helper names that already exist in the file   -> exit 2 (``--allow-collisions``)
  * no ``--return-convention``                    -> exit 2

Return conventions (the live body's return type is unknown from this lane):
  match   return the matched keyword string, or None          (pre-fix shape)
  bool    return True / False
  hit     return the HumanHit dataclass

Run:
  python3 apply_sha5790.py --file ~/HermesWorkspace/jev-gate/jev_gate.py
  python3 apply_sha5790.py --file … --return-convention match --apply
"""

from __future__ import annotations

import argparse
import ast
import difflib
import os
import py_compile
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
MODULE = os.path.join(ROOT, "jev_gate_human_predicate.py")
KEYWORDS_JSON = os.path.join(ROOT, "live_keywords.json")

BLOCK_START = "# ==== SHA-5790 BEGIN: HUMAN-keyword predicate (apply_sha5790.py) ===="
BLOCK_END = "# ==== SHA-5790 END ===="

INJECT_HEAD = '''{start}
import json
import os
import re
from dataclasses import dataclass
from typing import Iterable, Sequence

_HERE = os.path.dirname(os.path.abspath(__file__))
LIVE_KEYWORDS_FILE = os.path.join(_HERE, "live_keywords.json")

'''.format(start=BLOCK_START)


def helper_source() -> str:
    with open(MODULE) as fh:
        src = fh.read()
    marker = "# ---------------------------------------------------------------------------\n# SHA-5790 splice A"
    body = src[src.index(marker):]
    probe = '\n\nif __name__ == "__main__":'
    if probe in body:
        body = body[: body.index(probe)] + "\n"
    return INJECT_HEAD + body + BLOCK_END + "\n"


def helper_names() -> set[str]:
    tree = ast.parse(helper_source())
    names = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    names.add(target.id)
    return names


def find_target(tree: ast.Module):
    hits = [n for n in tree.body
            if isinstance(n, ast.FunctionDef) and n.name == "_human_hit"]
    return hits


def adapter_source(node: ast.FunctionDef, convention: str) -> str:
    args = [a.arg for a in node.args.args]
    if not args:
        raise SystemExit("BLOCKED: _human_hit on the live file takes no positional argument")
    text_arg = next((a for a in args if a.lower() in ("text", "body", "source", "s", "payload")), args[0])
    params = ", ".join(args)
    if convention == "match":
        expr = "hit.match if hit.hit else None"
    elif convention == "bool":
        expr = "bool(hit.hit)"
    else:
        expr = "hit"
    body = [f"    hit = human_keyword_hit({text_arg}, live_keywords())"]
    body.append(f"    return {expr}")
    return (
        f"def _human_hit({params}):\n"
        '    """SHA-5790: HUMAN-only keyword used as an ORDER (spliced).\n\n'
        "    Comma-separated prohibitions, slash-joined CI job names and descriptive\n"
        "    relative clauses no longer read as orders; second- and first-person\n"
        "    imperatives still do. Keyword list: HUMAN_KEYWORDS (live-derived).\n"
        '    """\n' + "\n".join(body) + "\n"
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", required=True, help="path to the live jev_gate.py")
    ap.add_argument("--return-convention", choices=("match", "bool", "hit"))
    ap.add_argument("--apply", action="store_true", help="write (default: dry-run)")
    ap.add_argument("--allow-collisions", action="store_true")
    ap.add_argument("--keywords-json", default=KEYWORDS_JSON)
    args = ap.parse_args()

    path = os.path.abspath(os.path.expanduser(args.file))
    with open(path) as fh:
        source = fh.read()
    tree = ast.parse(source)

    targets = find_target(tree)
    if not targets:
        print(f"BLOCKED: no module-level `def _human_hit` in {path}", file=sys.stderr)
        return 2
    if len(targets) > 1:
        print("BLOCKED: more than one `_human_hit` definition; resolve by hand", file=sys.stderr)
        return 2
    if BLOCK_START in source:
        print("BLOCKED: this file already carries the SHA-5790 block — nothing to do",
              file=sys.stderr)
        return 2
    if not args.return_convention:
        print("BLOCKED: pass --return-convention match|bool|hit after reading the live body",
              file=sys.stderr)
        return 2

    existing = {n.name for n in ast.walk(tree)
                if isinstance(n, (ast.FunctionDef, ast.ClassDef))}
    existing |= {t.id for n in ast.walk(tree) if isinstance(n, ast.Assign)
                 for t in n.targets if isinstance(t, ast.Name)}
    collisions = sorted(helper_names() & existing - {"_human_hit"})
    if collisions and not args.allow_collisions:
        print("BLOCKED: helper names already exist in the live file: "
              + ", ".join(collisions) + "  (--allow-collisions to override)", file=sys.stderr)
        return 2

    if not os.path.exists(args.keywords_json):
        print(f"BLOCKED: {args.keywords_json} missing — run derive_keywords.py first",
              file=sys.stderr)
        return 2

    target = targets[0]
    start = min([target.lineno] + [d.lineno for d in target.decorator_list])
    end = target.end_lineno or target.lineno
    lines = source.splitlines(keepends=True)
    new_lines = (
        lines[: start - 1]
        + [helper_source()]
        + [adapter_source(target, args.return_convention)]
        + lines[end:]
    )
    new_source = "".join(new_lines)
    try:
        ast.parse(new_source)
    except SyntaxError as exc:
        print(f"BLOCKED: spliced result does not parse: {exc}", file=sys.stderr)
        return 2

    diff = difflib.unified_diff(
        lines, new_lines, fromfile=f"{path} (live)", tofile=f"{path} (spliced)", n=3
    )
    sys.stdout.writelines(diff)
    print()
    print(f"_human_hit signature on the live file: ({', '.join(a.arg for a in target.args.args)})")
    print(f"return convention requested: {args.return_convention}")
    print(f"helper block: {len(helper_source().splitlines())} lines")

    if not args.apply:
        print("\nDRY RUN — nothing written. Re-run with --apply to install.")
        return 0

    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    backup = f"{path}.bak-sha5790-{stamp}"
    shutil.copy2(path, backup)
    with open(path, "w") as fh:
        fh.write(new_source)
    py_compile.compile(path, doraise=True)
    with open(path) as fh:
        ast.parse(fh.read())
    shutil.copy2(args.keywords_json, os.path.join(os.path.dirname(path), "live_keywords.json"))
    print(f"\nAPPLIED. backup={backup}")
    print("next: restart the :8755 service, then run verify_live.py")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
