# SHA-5735 — candidate bundle (rework 3, addresses AR round-2 findings)

Branch: `shag/sha-5735-fix-dispatch-starves-review-cards-a-reclaimed`
Code head: `33d09ef674bfadf075c3d9dbac5b9b3b266da364` (unchanged by this rework — AR found no
code defect; the packet commit on top adds `docs/proofs/sha-5735/` only)
Base: `base/upstream-90a8f51d4a` (pinned upstream `main` `90a8f51d4a`)
Draft PR: https://github.com/LAMBODOG/hermes-agent/pull/3 — open, draft, 6 code/test files, +433 / −25

Install: `git apply candidate.patch` into a current-main hermes checkout. Nothing here writes
`~/.hermes/scripts`. Run everything with `./RUN-THE-PROOF.sh`.

## AR round-2 findings — disposition

1. **HIGH — the install packet was not on this host and not in the PR** → **CONFIRMED.**
   Root cause: the packet was written into `~/.hermes/kanban/workspaces/t_3bf42a01/deliver` at
   2026-12-02 12:00Z, after the review ran, and a kanban scratch workspace is deleted when its
   task completes — a workspace is not a place a reviewer seat can rely on. The `404` on
   `contents/SHA256SUMS?ref=33d09ef674` was correct.
   **Fix: the packet is now committed to the branch** at `docs/proofs/sha-5735/`
   (`candidate.patch`, `SHA256SUMS`, `RUN-THE-PROOF.sh`, `proof_review_fairness.py`,
   `REPORT.md`, `bundle-proof.log`, `README.md`). It is readable at any ref:

   ```
   gh api repos/LAMBODOG/hermes-agent/contents/docs/proofs/sha-5735/SHA256SUMS?ref=<head> -q .content \
     | base64 -d | shasum -a 256 -c -
   git show <head>:docs/proofs/sha-5735/RUN-THE-PROOF.sh > RUN-THE-PROOF.sh
   ```

   The workspace copy is refreshed to match; the repo copy is the durable one. No product code
   changed in this rework — AR said the ordering and stats fix holds, and it does.

2. **LOW — two proof writeups named different cards for the same 2704-second wait** → **CONFIRMED.**
   Root cause: the proof calls `create_task()`, which mints a random `t_<8hex>` per run, so each
   writeup quoted whichever id that run happened to create (`t_acbf002f` in one log, `t_d77bcab3`
   in another, `t_5e5ce956` in the reviewer's own re-run). Not two cards — one measurement, three
   random ids.
   **Fix:** `proof_review_fairness.py` now pins its two fixture rows to stable ids
   (`t_5735a001` the waiting review, `t_5735a002` the reclaimed card) and renames the row's
   events/runs/links with it, so every run, log and report names the same card. Re-ran the proof:
   every artifact below quotes `t_5735a001`.

## What the bundle proves

| requirement (issue) | where |
| --- | --- |
| dead run reclaimed → same card ready → review waiting ⇒ REVIEW dispatches first | `proof_review_fairness.py` step 4 (`spawned: ['t_5735a001']`) + `test_waiting_review_beats_a_just_reclaimed_card` |
| a reclaimed card cannot outrank a longer waiter at the same priority | `test_reclaimed_card_waits_behind_an_older_same_priority_card` |
| `stats` shows oldest-review wait minutes, real output | proof step 3: `Oldest review wait: 45m (t_5735a001)` from real `hermes kanban stats` |
| suite RED on unpatched main, GREEN on branch | RUN-THE-PROOF steps 2–3: `19 passed` vs `5 failed, 1 passed` |
| `MAX_PER_HOST` / engine caps unchanged | `test_kanban_host_cap.py` (13 passed) + `test_ordering_never_overshoots_the_host_cap` |
| claimed in-flight review must not mask a waiting one | `test_stats_report_the_oldest_WAITING_review_not_one_already_in_flight` |

## Evidence measured 2026-12-02 (this rework)

```
$ cd ~/projects/sha5735-rework && git rev-parse HEAD
33d09ef674bfadf075c3d9dbac5b9b3b266da364
$ python -m pytest tests/hermes_cli/test_kanban_dispatch_review_fairness.py \
      tests/hermes_cli/test_kanban_host_cap.py -q
19 passed in 11.86s                       # 6 fairness + 13 host-cap

$ # unpatched PR base 90a8f51d4a, same fairness file copied in
$ python -m pytest tests/hermes_cli/test_kanban_dispatch_review_fairness.py -q
FAILED test_waiting_review_beats_a_just_reclaimed_card
FAILED test_reclaimed_card_waits_behind_an_older_same_priority_card
FAILED test_stats_report_the_oldest_waiting_review
FAILED test_stats_report_the_oldest_WAITING_review_not_one_already_in_flight
FAILED test_stale_claim_sweep_clears_ready_and_review_rows
5 failed, 1 passed in 4.62s

$ ./RUN-THE-PROOF.sh                       # bundle-proof.log
== 0. pristine origin/main worktree == 1b48617f44 (moved again during the run)
== 1. candidate.patch applies to origin/main == apply --check: OK
== 2. GREEN: patched branch == 19 passed in 9.00s
== 3. RED: unpatched origin/main, same tests == 5 failed, 1 passed in 3.93s
== 4. PROOF: live-board COPY ==
        live board mtime (untouched by this proof): Wed Dec  2 13:12:12 2026
        migration: requeued_at present = True
step 2  review=t_5735a001   waited 2700s, expired claim
          Oldest review wait: 45m (t_5735a001)
        board_stats(): oldest_review_wait_seconds=2702 oldest_review_task_id=t_5735a001
step 4  dispatch_once(max_in_progress=1) spawned: ['t_5735a001']
        verdict: PASS (the REVIEW takes the only free slot)
RESULT: PASS
BUNDLE CHECK: OK
```

## Suite isolation note

One whole-tree run of the kanban tests (91 files, `pytest tests/hermes_cli/test_kanban*.py -q`) at this
head returned `65 failed, 642 passed, 11 skipped` in 635.87s — this shell's kanban suite shares ports
and temp state across files. Re-running exactly those 65 node ids **in isolation** at this head:
`1 failed, 64 passed`; the same 65 ids on unpatched base `90a8f51d4a`: `1 failed, 64 passed`. The one
failure is the same test on both sides
(`test_kanban_db.py::test_infrastructure_spawn_refusal_never_charges_the_card`, pre-existing), so the
other 64 are order/port interference inside the run, not this change — they pass alone on both sides
of the patch. The two mandated files are green together at head and RED at the base, as above.

## Proof safety

The proof runs against a **copy** of the live `bank-readiness` board under `proof-home/`. The
script pins `HERMES_KANBAN_HOME` to the sandbox and asserts `PRAGMA database_list` points at the
copy before writing a single row; it also parks every other dispatchable row **in the copy** so the
two-card sequence is deterministic. Live board before and after this rework:
`size=128684032 mtime=2026-12-02T13:12:12`, `sha256 7187c9774a5614…` (identical),
`0` rows matching `[SHA-5735%`.

## Files

- `candidate.patch` — the code/test change only, `git diff <base>..<code-head> -- hermes_cli tests`
- `RUN-THE-PROOF.sh` — apply-check, GREEN, RED, PROOF in one shot
- `proof_review_fairness.py` — dispatch-ordering + `stats` proof on the board copy (pinned ids)
- `SHA256SUMS` — checksums (`shasum -a 256 -c` → all OK)
- `bundle-proof.log` — full output of the final `RUN-THE-PROOF.sh`
- `PR_BODY.md` — draft-PR body as published
- `README.md` — how a reviewer seat reads and verifies this packet
