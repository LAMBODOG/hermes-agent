## What this fixes

A `review` card can starve indefinitely while dead workers are reclaimed and re-spawned in front of it. Measured 2026-12-01 on a live board (`bank-readiness`):

- `t_cd67233b` sat `running` for 110 min with a **dead** worker pid (`ps -p` empty), 0 workspace writes in 25 min.
- `kanban reclaim` freed the host slot; the dispatcher immediately re-spawned **that same card** (run 13699, pid 63772) instead of `t_152b1337`, a review that had been `review pid=0` for 45+ minutes waiting for exactly that slot.
- Workaround at the time was hand toil: `set-model none`, `reassign adversary`, `edit --priority 100`.

Three ordering causes:

1. review rows default to `priority 0`, so any ready card outranked them;
2. a reclaimed card returned to the queue at its existing priority — first in line for the slot it had just leaked;
3. nothing aged: ranking used the static integer only.

## The change

A nullable `requeued_at` column records when a row last (re-)entered a dispatchable lane — created, auto-reclaimed, reclaimed, `request_review`, `request_changes`, reopened, unblocked, promoted. Each lane is then ordered

```sql
ORDER BY priority DESC, COALESCE(requeued_at, created_at) ASC, id ASC
```

so a card that just leaked a slot queues behind everything already waiting at its priority, and legacy rows keep their old behaviour via the `created_at` fallback (no rewrite, no backfill).

The dispatch tick serves the review lane **first** for one reserved slot when spawnable review work exists, then ready, then returns any leftover budget to reviews. Both lanes still draw from the same `spawn_budget`: **`MAX_PER_HOST` / engine caps are untouched — ordering only.**

`release_stale_claims` also releases an **expired** claim on a `ready`/`review` row. Such a row was invisible to dispatch (the lane skips claimed rows), which is one reason the fairness reservation never fired in the measured incident. A *fresh* claim is left alone — that is a dispatcher mid-spawn and clearing it would double-spawn.

`hermes kanban stats` now reports the oldest **waiting** review and its wait in minutes. A review whose worker holds a live claim is in flight, not waiting, and no longer masks a younger unclaimed review that is actually starving; an expired claim still counts as waiting because the next tick frees it.

```
Oldest review wait: 45m (t_5735a001)
```

(`t_5735a001` is the proof's pinned fixture card — the proof now names one id on every run instead of minting a random one each time.)

## Install packet

This branch carries the whole packet at `docs/proofs/sha-5735/` so a reviewer seat can read it at any ref, not just a scratch workspace that the next task deletes:

```
gh api repos/LAMBODOG/hermes-agent/contents/docs/proofs/sha-5735/SHA256SUMS?ref=<head> -q .content | base64 -d | head
git show <head>:docs/proofs/sha-5735/candidate.patch > candidate.patch
git show <head>:docs/proofs/sha-5735/RUN-THE-PROOF.sh > RUN-THE-PROOF.sh && chmod +x RUN-THE-PROOF.sh
```

The packet commit touches `docs/proofs/sha-5735/` only — no code, no tests. The code/test head stays `33d09ef674`.

## Evidence

`tests/hermes_cli/test_kanban_dispatch_review_fairness.py` (+6 tests):

- **RED on the unpatched PR base** (`90a8f51d4a`): `5 failed, 1 passed`
  - `the reclaimed card re-took the slot ahead of a review that waited 45 min`
  - `a card reclaimed a second ago outranked a card already waiting`
  - `board_stats does not report review wait at all`
  - `a claimed in-flight review masked the unclaimed review that is waiting`
  - `expired claim still hides a review row`
- **RED on unpatched current `origin/main`** (`1b48617f44`): `5 failed, 1 passed` (`RUN-THE-PROOF.sh` step 3).
- **GREEN on this branch** (`33d09ef674`): `6 passed` (fairness) and `13 passed` (`test_kanban_host_cap.py`, which pins that caps gate dispatch unchanged).
- The masked-review test also fails against the previous head `93098897` (`1 failed, 1 passed`), where `board_stats` returned the in-flight review `t_32df89ff` instead of the waiting `t_d838c1f7` — that finding was real and is fixed here.
- Broader context: a single whole-tree run of the kanban tests (91 files) at this head returned `65 failed, 642 passed, 11 skipped` — this suite shares ports/temp state across files in this shell. Re-running exactly those 65 node ids in isolation at this head gives `1 failed, 64 passed`, and the same 65 on unpatched base `90a8f51d4a` give `1 failed, 64 passed`: the same single test both times (`test_kanban_db.py::test_infrastructure_spawn_refusal_never_charges_the_card`, pre-existing). The other 64 pass alone on both sides of the patch.

End-to-end proof on a **copy** of the live board (the live board was never opened for writing — the script asserts the connection's file is the copy before it writes a row; live DB `size=128684032 mtime=2026-12-02T13:12:12` and `sha256 7187c9774a5614…`, identical before and after; 0 `[SHA-5735%` rows before/after):

```
Oldest review wait: 45m (t_5735a001)
board_stats(): oldest_review_wait_seconds=2702 oldest_review_task_id=t_5735a001
step 4  dispatch_once(max_in_progress=1) spawned: ['t_5735a001']
        t_5735a001  [SHA-5735 proof] review waited 45 min
        reclaimed this tick: 1   skipped_unassigned: []
        verdict: PASS (the REVIEW takes the only free slot)
RESULT: PASS
```

## Rework history (AR rounds)

- **Round 1:** PR was opened against the fork's months-stale `main` (26,686 files) and `stats` counted an in-flight review as the oldest. Both fixed (retarget at `base/upstream-90a8f51d4a`; claim filter), verified.
- **Round 2 (this rework):** (a) the install packet was only in an ephemeral kanban workspace → now committed under `docs/proofs/sha-5735/`; (b) two proof writeups quoted different random ids for the same measurement → the proof now pins `t_5735a001` / `t_5735a002` and every log names the same card. No product-code change; AR found none needed.

## Base

This PR is based on `base/upstream-90a8f51d4a` — a branch pinned at upstream `main` `90a8f51d4a` — because the fork's own `main` is months behind upstream and a PR against it showed 26,686 files. The branch is a local merge-forward of upstream `main` into `shag/sha-5735-…`, so the diff below is only this fix (6 code/test files; the packet adds a docs directory).

## Scope

- No prompt, config-flag, or docs changes to product behaviour.
- No change to spawn accounting, engine caps, or `MAX_PER_HOST`.
- Draft PR only.

AI-assisted: written and verified with an agent harness; every claim above was reproduced in the session that produced it.
