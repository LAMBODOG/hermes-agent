# SHA-5735 install packet (dispatch starves review cards)

This directory is the durable copy of the SHA-5735 candidate bundle. The ticket asks for an
*uninstalled* candidate bundle, `SHA256SUMS` and `RUN-THE-PROOF.sh`; a kanban scratch workspace is
deleted when its task completes, so the packet lives here, on the branch, at any ref.

Code/test change: 6 files, +433 / −25, over base `90a8f51d4a` (`base/upstream-90a8f51d4a`).
This directory is docs-only — it changes no product code and no tests.

## Verify

```
shasum -a 256 -c SHA256SUMS          # all OK
git apply --check candidate.patch    # against a current-main hermes checkout
./RUN-THE-PROOF.sh                   # apply-check + GREEN + RED + live-board-copy proof
```

`RUN-THE-PROOF.sh` takes three optional arguments: the patched worktree (default
`~/Projects/sha5735-rework`), the python that has pytest + the project deps, and a worktree it can
detach at `origin/main` for the RED pass (default `~/Projects/sha5735-red`).

## Layout

| file | what |
| --- | --- |
| `candidate.patch` | the change (`git diff <base>..<code-head> -- hermes_cli tests`) |
| `RUN-THE-PROOF.sh` | one-shot apply-check / GREEN / RED / PROOF |
| `proof_review_fairness.py` | dispatch ordering + `kanban stats` on a **copy** of the live board |
| `bundle-proof.log` | output of the final `RUN-THE-PROOF.sh` |
| `REPORT.md` | findings, dispositions, measured evidence |
| `PR_BODY.md` | draft-PR body as published |
| `SHA256SUMS` | checksums for the files above |

## Proof fixture ids

The proof pins its two fixture rows so every run names the same cards:

- `t_5735a001` — the `review` card that has waited 45 minutes (expired claim, so it is waiting)
- `t_5735a002` — the card whose dead run was just reclaimed

Earlier writeups quoted different ids (`t_acbf002f`, `t_d77bcab3`, `t_5e5ce956`) because
`create_task()` mints a random `t_<8hex>` per run; that is fixed here. The ids exist only inside
the sandbox copy under `proof-home/` and are never written to a live board.

## Safety

`proof_review_fairness.py` copies the live `bank-readiness` DB into `proof-home/`, pins
`HERMES_KANBAN_HOME` there, and asserts `PRAGMA database_list` points at the copy before writing a
row. The live board is opened read-only, never written.
