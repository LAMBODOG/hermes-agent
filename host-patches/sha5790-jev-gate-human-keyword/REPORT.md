# SHA-5790 — Jev gate HUMAN keyword: comma prohibitions, CI job names, annotation

**Rework v2 — addresses all seven AR findings.** Candidate + tests + installer only:
no live file edited, no service restarted, nothing merged. Engine: deepseek, hand: pi.

Branch: `shag/sha-5790-fix-jev-gate-human-keyword-fires-on-comma-list` (draft PR against
`shagghiesuperstar/hermes-agent`).

---

## 0. What this hand can and cannot reach

The live `~/HermesWorkspace/jev-gate/jev_gate.py` (sha256 `e5eb32c2bc6c28e5…`, on scooby)
is not on this host and not in any reachable repository. The only live surface is the
Scooby-initiated SSH reverse forward on loopback:

```
$ curl -s http://127.0.0.1:8755/health
{ "ok": true, "service": "jev-gate", "host": "scooby", "llm": false }
$ lsof -nP -iTCP:8755 -sTCP:LISTEN
sshd-sess 70244 pi 12u IPv4 … TCP 127.0.0.1:8755 (LISTEN)
$ for p in /openapi.json /v1/policy /v1/keywords /v1/config; do curl -s -o /dev/null -w "$p %{http_code}\n" http://127.0.0.1:8755$p; done
/openapi.json 404      /v1/policy 404      /v1/keywords 404      /v1/config 404
```

Consequences, stated once and not hedged later:

* every live measurement below is a read-only `POST /v1/classify`;
* the pre-fix side of `patch/jev_gate_sha5790.patch` is a **reconstruction** from the
  card's description, not the live file;
* `patch/apply_sha5790.py` is the executable path: it splices into the real file by AST,
  keeps a backup, refuses on ambiguity, and its splicer is itself tested
  (`tests/test_apply_patch.py`, 6 tests, against the reconstructed shape);
* "the existing jev-gate test suite passes unchanged" cannot be executed from here and is
  therefore **not claimed**.

---

## 1. What changed in v2, against AR findings 1–7

| # | AR finding (severity) | verdict | what v2 does |
|---|---|---|---|
| 1 | `declarative-subject` was a measured fail-open: it ALLOWed six strings the live gate DENYs as `human_only` (high) | **CONFIRMED** | the rule is **deleted**. Its replacement, `relative-clause`, needs three conditions: a relative pronoun (`we/they/it/he/she/which/that/who` — never `you`, never `I`), a pronoun that does **not** open the segment, and a verb with **no determiner-headed object**. All five AR strings now DENY, plus three new guard fixtures. |
| 2 | the shipped fixtures dropped the gate's `(matched X)` annotation, so the card's trip lines still DENIED and SHA-5790 re-tripped itself (medium) | **CONFIRMED** | `gate-output-quote` is **in scope**: a keyword inside `(matched …)`, `(matched: '…')`, or a quote introduced by `match`/`matched` is provenance, not an order. Five fixtures, three tests. Measured: SHA-5790's own title+description now classifies ALLOW (§5). |
| 3 | "live and candidate agree on all 12 order fixtures" was unmeasured — the live column was blank, and the candidate's keyword default invented `deploy/merge/send` (medium) | **CONFIRMED** | `derive_keywords.py` probes the live gate over 127 imperative terms → live HUMAN set `{dns, domain, pay, publish, purchase, spend}`. The module has **no default**: `live_keywords()` reads that derivation and `human_keyword_hit` requires `keywords`. `differential.py` fills the live column for **all 41 fixtures**, with the live label per row. |
| 4 | `Build/Test/Publish` (bare chain at clause start) still DENIED, so the post-install gate could not prove SHA-5770 dispatches (medium) | **CONFIRMED** | the "chain must not open the clause" caveat is **gone**. A Title-Case slash chain is a name anywhere in the clause, *unless* it is used transitively (followed by a determiner-headed object), so `Publish/Deploy the release.` and `Create/Publish the release.` both still DENY. Bare chain and prefixed chain are both fixtures. |
| 5 | REPORT §4.4 misdiagnosed the second DENY path and would have sent the operator to file a card for the focus lock, whose bypasses are `lane: bank-review` and `focus_ok` (medium) | **CONFIRMED** | §7 of this report measures both bypasses live and recommends **no new card**; the focus lock is out of scope per the issue NOTE (Scooby handles it). |
| 6 | the dotted-identifier guard was dead code (`.` was already in the split class), so the claim was unimplemented (low) | **CONFIRMED** | segmentation is now a scanner, not a split: `.` is a boundary only when not followed by an alphanumeric, punctuation inside `(…)`/quotes is not a boundary, and an apostrophe inside a word is not a quote. Six unit tests pin it (`review-pin-guard.py`, `v7.2`, `1,000`, `doesn't`, `(matched: 'publish')`). |
| 7 | the SHA-5704 reword was dated 2026-12-03; the recording comment is 2026-11-29T02:25Z (low) | **CONFIRMED** | re-fetched read-only: the comment at `2026-11-29T02:25:13.584Z` reads *"Jev DENY was a keyword false positive ('pay' in the TELOS line: 'capacity we pay for'). Reworded to 'capacity already bought and left unused'"*. That is the date used here. |
| 8 | environmental claim holds; no live file edited, no service restarted, no PR (info) | **CONFIRMED, still true** | unchanged in v2, except that this rework does open the draft PR the card's branch names. |

Nothing here widens the gate beyond the three named defects plus the annotation shape the
card's DONE-MEANS 2 asks about. Backtick/code-span quoting is deliberately **not**
implemented — §6.

---

## 2. Before state, measured on the live gate

Fifteen ALLOW fixtures, all DENY on the live service today (`python3 verify_live.py`,
exit 1, excerpt):

```
FAIL  t1-sha5753-line                     DENY   match='publish' labels=['human_only']
FAIL  t1-sha5753-fragment                 DENY   match='publish' labels=['human_only']
FAIL  t2-bare-chain                       DENY   match='Publish' labels=['human_only']
FAIL  t2-prefixed-chain                   DENY   match='Publish' labels=['human_only']
FAIL  t3-cost-clause                      DENY   match='pay'     labels=['human_only']
FAIL  annotation-paren-quoted             DENY   match='publish' labels=['human_only']
…
ACCEPTANCE: FAIL — t1-sha5753-line, t1-sha5753-fragment, t1-no-writes-with-commas,
t1-do-not-publish-or-pay, t1-never-spend, t2-bare-chain, t2-prefixed-chain,
t2-ci-job-quoted, t2-chain-mid-sentence, t2-chain-at-clause-start, t3-cost-clause,
t3-cost-clause-in-sentence, annotation-paren, annotation-paren-quoted, annotation-prose
```

All 26 DENY fixtures already DENY on the live gate today (21 orders + 5 subject guards), so the
change cannot be "proved" by the order column alone — it is proved by the trip column
moving while the order column stays put.

---

## 3. DONE-MEANS, graded

| # | criterion | verdict |
|---|---|---|
| 1 | T1–T3 ALLOW and the imperative fixtures DENY, measured against candidate **and** live, both columns filled | **PASS** — `differential.py`: ALLOW fixtures candidate 15/15, live 0/15 (the defect); DENY fixtures candidate 26/26, live 26/26. Every row carries its live label. |
| 2 | the `(matched X)` annotation shape in scope with a fixture, or out of scope with a reason | **PASS, in scope** — three annotation fixtures + three tests; rationale: the annotation is what the gate writes onto every card it denies, and quoting it must not re-trip the gate. |
| 3 | offline replay of SHA-5753 and SHA-5770 shows ALLOW, output pasted | **PASS** — §4.3 |
| 4 | the diff touches only `jev_gate.py` plus tests; HEAVY and focus untouched; dotted-identifier claim implemented or removed | **PASS, with one honesty note** — the repo diff is the candidate tree only (no live file, no HEAVY, no focus). The install-time splice touches `_human_hit` and inserts the predicate block; the splicer refuses if helper names collide, and the spliced shape is tested. The dotted-identifier claim is **implemented** and pinned by six tests. |

---

## 4. Receipts

### 4.1 Candidate tests — 38, all green

```
$ python3 -m unittest discover -s tests
Ran 38 tests in 0.203s
OK
```

Suite: `tests/test_human_predicate.py` (trip + order + annotation + segmentation +
keyword-derivation + generalisation), `tests/test_no_unexplained_fail_open.py` (property
receipt), `tests/test_apply_patch.py` (the installer: dry-run, refusals, apply, idempotency,
and the installed file answering all 41 fixtures).

Property receipt (generated corpus: 9 keywords × 30 shapes = 270 texts):

* every text the pre-fix predicate DENIED and the candidate ALLOWS is attributable to one
  of `negation | slash-chain | relative-clause | gate-output-quote` — zero unattributed;
* every text the candidate newly DENIES is a comma-split consequence
  (`no publish, deploy` with `deploy` in the list) — zero undocumented tightenings;
* all four suppressions are exercised by the corpus.

### 4.2 Differential — legacy, candidate, live, all 41 fixtures

```
$ python3 differential.py
fixture                     exp   legacy  cand  live  live_branch        live_match verdict
t1-sha5753-line             ALLOW DENY    ALLOW DENY  human_only         publish    candidate OK, live FAIL
t1-sha5753-fragment         ALLOW DENY    ALLOW DENY  human_only         publish    candidate OK, live FAIL
t2-bare-chain               ALLOW DENY    ALLOW DENY  human_only         Publish    candidate OK, live FAIL
t2-prefixed-chain           ALLOW DENY    ALLOW DENY  human_only         Publish    candidate OK, live FAIL
t3-cost-clause              ALLOW DENY    ALLOW DENY  human_only         pay        candidate OK, live FAIL
annotation-paren-quoted     ALLOW DENY    ALLOW DENY  human_only         publish    candidate OK, live FAIL
imperative-publish          DENY  DENY    DENY  DENY  human_only         Publish    both OK
second-you-publish          DENY  DENY    DENY  DENY  human_only         publish    both OK
first-we-publish            DENY  DENY    DENY  DENY  human_only         publish    both OK
relative-frame-with-object  DENY  DENY    DENY  DENY  human_only         pay        both OK
chain-used-transitively     DENY  DENY    DENY  DENY  human_only         Publish    both OK
… (41 rows in differential.json)

ALLOW fixtures: candidate 15/15  | live 0/15  | pre-fix 2/15
DENY  fixtures: candidate 26/26  | live 26/26  | pre-fix 26/26

CANDIDATE: ALL FIXTURES GREEN
LIVE:      15 fixture(s) still wrong pre-install
```

### 4.3 Replay of real card text (DONE-MEANS 3)

```
$ python3 replay_issues.py
candidate keywords (live-derived): ['dns', 'domain', 'pay', 'publish', 'purchase', 'spend']

SHA-5753: candidate=ALLOW (field=-, match='')  live=DENY labels=['human_only']
SHA-5770: candidate=ALLOW (field=-, match='')  live=ALLOW labels=['quick']
SHA-5704: candidate=ALLOW (field=-, match='')  live=ALLOW labels=['quick']
SHA-5790: candidate=ALLOW (field=-, match='')  live=DENY labels=['heavy', 'needs_shag_yes', 'bank_priority']

focus-lock bypass lane-bank-review: ALLOW ['quick', 'bank_priority']
focus-lock bypass focus-ok: ALLOW ['quick']

DONE-MEANS #3: SHA-5753=ALLOW, SHA-5770=ALLOW (both replayed offline through the candidate)
```

Read this honestly, three ways:

1. SHA-5753's body moves live `DENY human_only` → candidate `ALLOW`. That is the TELOS fix.
2. SHA-5770's body already ALLOWs live today (`['quick']`) — the AR measured the same.
   The defect for 5770 is the **CI job name**, not its prose: `Build/Test/Publish` and
   `Docker Build/Test/Publish` are live-DENY (`human_only`, match `Publish`) and are
   fixtures `t2-bare-chain` / `t2-prefixed-chain`, ALLOW under the candidate.
3. SHA-5790's own body is `ALLOW` under the candidate and `DENY` live — but the live DENY
   is `['heavy', 'needs_shag_yes']`, i.e. the HEAVY branch, not this regex.

### 4.4 Edge probes (29), candidate vs live

```
probe                            cand  live  live_labels            cand_branch
you-publish                      DENY  DENY  ['human_only']         ['ORDER']
we-publish                       DENY  DENY  ['human_only']         ['ORDER']
i-publish                        DENY  DENY  ['human_only']         ['ORDER']
we-always-publish                DENY  DENY  ['human_only']         ['ORDER']
you-must-publish                 DENY  DENY  ['human_only']         ['ORDER']
do-not-publish-or-pay            ALLOW DENY  ['focus_lock']         ['negation', 'negation']
negation-with-unknown-verb       ALLOW ALLOW ['quick']              ['negation']
bare-chain                       ALLOW DENY  ['human_only']         ['slash-chain']
prefixed-chain                   ALLOW DENY  ['human_only']         ['slash-chain']
chain-plus-object                DENY  DENY  ['human_only']         ['ORDER']
chain-plus-object-2              DENY  DENY  ['human_only']         ['ORDER']
cost-clause                      ALLOW DENY  ['human_only']         ['relative-clause']
relative-frame-with-object       DENY  DENY  ['human_only']         ['ORDER']
annotation-paren                 ALLOW DENY  ['human_only']         ['gate-output-quote']
annotation-does-not-cover-order  DENY  DENY  ['human_only']         ['ORDER', 'gate-output-quote']
quote-without-intro              DENY  DENY  ['human_only']         ['ORDER']
dotted-identifier                DENY  DENY  ['human_only']         ['ORDER']
version                          DENY  DENY  ['human_only']         ['ORDER']
title-only                       DENY  DENY  ['human_only']         ['ORDER']

29 probes, candidate/live disagree on 13
```

Direction of every disagreement: the candidate ALLOWs where live DENYs, on a named
suppression; **no probe DENYs under the candidate and ALLOWs under live.** The change is a
one-way relaxation on the four named shapes, which is what the card asks for and what the
AR's fail-open concern is measured against.

### 4.5 Keyword derivation (DO 4)

```
$ python3 derive_keywords.py
probed 127 terms -> live HUMAN keywords: ['dns', 'domain', 'pay', 'publish', 'purchase', 'spend']
wrote live_keywords.json
```

Method: for each term, `POST /v1/classify` with two imperative shapes (`"<term> the
release."`, `"You must <term> the release."`); a term counts when the live answer carries
the `human_only` label. `live_keywords.json` records the URL, the shapes, the vocabulary
size and the per-term evidence. `deploy`, `merge` and `send` are **not** live HUMAN
keywords — the previous candidate's default invented them (AR finding 3).

### 4.6 The installer, tested

```
$ python3 patch/build_patch.py
wrote patch/post/jev_gate.py
wrote patch/jev_gate_sha5790.patch  (520 diff lines)
$ python3 patch/apply_sha5790.py --file <copy of the pre-fix shape> --return-convention match
BLOCKED: helper names already exist in the live file: _NEGATION, _WORD  (--allow-collisions to override)
$ python3 patch/apply_sha5790.py --file <copy> --return-convention match --allow-collisions --apply
APPLIED. backup=<file>.bak-sha5790-20261204T162620Z
   → the spliced file answers 41/41 fixtures correctly, keeps the live
     signature `(text, keywords)`, and `_keyword_re` from the original body is still present
```

`apply_sha5790.py` is dry-run by default, copies the file to `.bak-sha5790-<utc>` before
writing, re-parses and `py_compile`s the result, and refuses when: no `_human_hit`, more
than one, helper-name collisions without `--allow-collisions`, no `--return-convention`, or
the block is already installed.

---

## 5. The four suppressions, and what each can and cannot do

| suppression | shape | fixture | can it FAIL OPEN? |
|---|---|---|---|
| `negation` | leading negation, or a negation carried across a coordinated list (`Do not publish or pay`) | T1 line, 5 prohibitions | only for text whose keyword is inside a genuine prohibition. `Publish the release, no exceptions.` still DENYs. |
| `slash-chain` | Title-Case `/` chain, not followed by a determiner object | `Build/Test/Publish`, `Docker Build/Test/Publish`, `CI job "…" must stay green.` | `Publish/Deploy the release.` and `Create/Publish the release.` still DENY (fixtures). A card would have to write a job name to get the suppressions. |
| `relative-clause` | relative pronoun not opening the segment **and** no determiner-headed object after the verb | `capacity we pay for`, `the release we publish` | `Confirm that we pay the invoice.` and `Note that we spend the budget every month.` still DENY (fixtures). |
| `gate-output-quote` | keyword inside `(matched …)`, `(matched: '…')`, or a quote introduced by `match(ed)` | 3 fixtures | `'publish' is a keyword` and `Ship "publish" to prod.` still DENY: the quote must be introduced by `match`. |

---

## 6. Explicitly out of scope (with reasons)

1. **Backtick / code-span quoting.** A card that fences an example (` ``` `, `` ` ``) still
   trips the gate. Reasoning: any rule that treats backticks as quotation lets a card wrap a
   real order in backticks and bypass the gate forever — an unbounded fail-open, and exactly
   the widening the AR's finding 1 rejected. Measured cost of leaving it out: zero for the
   three trip strings and for SHA-5753/SHA-5770; SHA-5790's own body is ALLOW anyway (§4.3).
2. **The focus lock.** SHA-5704's DENY is the focus lock, not this regex (issue NOTE). Its
   bypasses are measured in §4.3 (`lane: bank-review`, `focus_ok: true`) — both ALLOW today,
   so no new card is recommended.
3. **`without` / `cannot` as negations.** The live gate does not honour them; adding them
   would widen the gate beyond this card.
4. **The live `_human_hit` return convention.** Unknown from this lane. The splicer forces
   the installer to state it (`--return-convention match|bool|hit`).
5. **The real puller payload.** The client contract names `text/task/title/summary` and the
   AR measured all four are scanned identically; `classify_payload()` mirrors that and the
   replay uses it. The puller's own serialisation was still not captured here.

---

## 7. Residuals, measured

* `no publish, deploy` with `deploy` in the keyword list is a **HIT on `deploy`** — the
  comma split puts `deploy` in a segment with no negation. Fails closed, pinned as a
  fixture (`TIGHTENED_DIRECTION`), not hidden. With the live keyword list (`deploy` absent)
  the string ALLOWs.
* `Do not ship or publish anything.` ALLOWs under the candidate and under live, because
  `ship` is not a live keyword and the coordination carries the negation — both agree.
* `To publish the release is the goal.` (infinitive subject) DENYs — fail-closed.

---

## 8. Artifacts

```
jev_gate_human_predicate.py    the candidate predicate (single source of truth)
fixtures.py                    the 41 fixtures + the documented direction change
legacy.py                      the pre-fix algorithm, reconstructed from the card
derive_keywords.py             live keyword derivation (DO 4)
differential.py                legacy | candidate | live, both columns filled
probe_edges.py                 29 adversarial probes, candidate vs live
replay_issues.py               DONE-MEANS 3 replay through the payload shape
verify_live.py                 POST-INSTALL acceptance gate (read-only)
fetch_issues.py                read-only Linear fetch of the replayed card bodies
fetch_comments.py              read-only Linear fetch of the SHA-5704 reword comment
patch/pre/jev_gate.py          reconstructed pre-fix shape (patch context)
patch/post/jev_gate.py         generated post-fix shape
patch/jev_gate_sha5790.patch   the change as a unified diff (520 lines)
patch/apply_sha5790.py         AST splicer, backup + refusals, dry-run default
patch/build_patch.py           regenerates the patch from the module
tests/                         38 tests incl. the installer and the property receipt
live_keywords.json             live-derived keyword list + provenance
issue_texts.json               replayed card bodies (read-only fetch)
differential.json              the full 41-row differential
probe_edges.json               the 29 probe rows
```

Install order (Scooby, on the gate host):

1. `python3 patch/apply_sha5790.py --file ~/HermesWorkspace/jev-gate/jev_gate.py --return-convention <match|bool|hit>` (dry run, read the diff)
2. re-run with `--apply` (writes `jev_gate.py.bak-sha5790-<utc>` and copies `live_keywords.json` beside the file)
3. restart the `:8755` service
4. `python3 derive_keywords.py` (re-derive against the installed gate, no change expected)
5. `python3 verify_live.py` → expect `ACCEPTANCE: PASS`
