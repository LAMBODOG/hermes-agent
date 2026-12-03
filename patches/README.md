# Fleet gate patches for SHA-5771

These two patches are the operator-side half of this PR. They live in `~/.hermes/scripts/`
on every fleet host, not in this repo, so they are shipped here as reviewable diffs instead
of an unreproducible "the gate is not installed" note.

Apply from the scripts directory, on a host that has the pristine files:

    cd ~/.hermes/scripts
    patch -p1 --dry-run < /path/to/patches/review-pin-guard.run-record-served-model-evidence.patch
    patch -p1 < /path/to/patches/review-pin-guard.run-record-served-model-evidence.patch
    patch -p1 --dry-run < /path/to/patches/review_independence.run-record-served-model-evidence.patch
    patch -p1 < /path/to/patches/review_independence.run-record-served-model-evidence.patch

Both were generated from the installed files that produced the 2026-12-02 pages
(`review-pin-guard.py` 35122 B, `review_independence.py` 187878 B) and were exercised
against a scratch board — see "Reproduction" below. `patch -p1 --dry-run` was run against
the live scripts for both files; the live files themselves are byte-identical to what they
were before this round (`shasum -a 256` unchanged).

## The trust model these patches enforce

`task_runs.metadata` is worker-writable, so **presence is not proof** and **prose is not
evidence**. Only two things may name a served engine:

1. the machine entries the agent loop wrote (`models_served`, or its durable mirror
   `served_model_evidence`), and
2. output the **host recorder** stamped (`served_source` starting `agent.log:` /
   `unverified:` / `recorder`), which the recorder derives from the profile log.

Everything else — `served_families`, a legacy `family=` token, a `served model=… provider=…`
line in the run summary, or a `served_source` the caller typed — is a claim. The writer in
`tools/kanban_tools.py` strips all of those keys from anything a caller supplies, so a run
cannot mint them.

## `review-pin-guard.run-record-served-model-evidence.patch`

Two things, both about reading the column honestly:

* **live vs finished** (issue comment 1): a **live** run (`status='running'`,
  `ended_at IS NULL`) with no evidence is a measurement **in progress** — the guard waits and
  counts it under `reviewer-run-pending` instead of paging. A **finished** run with no
  evidence is a **defect in the record** and still pages `UNKNOWN-FAMILY`.
* **who wrote the row** (AR finding 5): `run_families()` and `run_served_family()` read
  `models_served[].family`, else the writer's mirror, and accept `served_families` / the
  legacy `family=` token **only on a row the host recorder stamped**. Before this,
  `run_families()` added `served_families` unconditionally, so a worker could forge
  `served_families=["anthropic"]` through the real `kanban_complete` handler and the live gate
  returned `['anthropic']` as the builder family — the PR's own strip covered `models_served`
  and left the sibling key open. The run-summary `served model=… provider=…` line is no longer
  accepted anywhere: it is worker text, and it let a run name its own engine.

## `review_independence.run-record-served-model-evidence.patch`

The claim trap stops asking for a value the run record already holds. When a review card's
body has no ``BUILDER:`` token but the run records of its parent (or of a
``BUILDER-CARD:`` reference) name the served family, ``--claim-warning`` is silent:

* ``_recorded_families(db, task_id)`` reads ``models_served`` off the referenced card's own
  runs — else the writer's durable mirror — and maps each entry through ``provider_family``;
  an explicit ``family`` field wins, and ``unknown`` is never a family. The mirror matters
  because the host recorder may empty ``models_served`` within 30 minutes (AR finding 4).
* ``_parent_builder_families(card)`` unions that with ``_own_implementer_families``, which
  is log-based and may be unreadable on a reviewer's host — a missing log must not defeat
  the record.
* ``missing_builder_warning(..., card=card)`` and ``implementer_families()`` read the SAME
  predicate. That pairing is the point: silencing the claim warning while the verdict gate
  still refused the body would be a deadlock with no warning anywhere.

A card with no parent link, no ``BUILDER-CARD:`` line and no recorded run keeps the old
warning — fail closed, as before.

## Reproduction

Build a scratch board with the record states and run both gates against it with
``HOME``/``RI_BOARD_DBS`` pointed at the fixture (never the live board). The three builders
are committed here so the states are reproducible on any host:

    PYTHONPATH=. python3 -B patches/proof/fixture_make.py     # live / finished / recorded
    PYTHONPATH=. python3 -B patches/proof/fixture_extra.py    # parent-linked review cards
    PYTHONPATH=. python3 -B patches/proof/fixture_control.py  # control: no links, no records
    cp -R ~/.hermes/scripts /tmp/sha5771-scripts && cd /tmp/sha5771-scripts
    patch -p1 < /path/to/patches/review-pin-guard.run-record-served-model-evidence.patch
    patch -p1 < /path/to/patches/review_independence.run-record-served-model-evidence.patch
    HOME=</path>/patches/proof/fixture python3 review-pin-guard.py --verbose --dry-run
    RI_BOARD_DBS=</path>/patches/proof/fixture/.hermes/kanban.db \
        python3 review_independence.py --claim-warning <review-card-id>

`fixture_make.py` and `fixture_extra.py` build every GOOD card through the production writer
(`_handle_request_review` / `_handle_complete`), not by planting `task_runs` rows, and
`fixture_make.py` exits non-zero if the writer stops stamping `models_served`,
`served_source`, `served_verified` or the mirror. Only the finished-with-no-evidence defect
card is planted, because a working writer cannot produce it; it is labelled PLANTED-DEFECT.

Measured on 2026-12-02 with the patched pair:

| card state | before | after |
| --- | --- | --- |
| live reviewer run, no evidence | ``UNKNOWN-FAMILY … ran with no served model/provider evidence`` | ``… run is live and has not written served-model evidence yet — waiting`` |
| finished reviewer run, no evidence | ``UNKNOWN-FAMILY …`` | ``UNKNOWN-FAMILY …`` (unchanged — this is the defect) |
| builder run recorded ``deepseek``/``nous`` | skip (independent) | skip (independent), no page |
| builder run whose ``models_served`` the recorder emptied, mirror intact | builder family UNKNOWN | ``deepseek`` (mirror) |
| builder run with forged ``served_families=["anthropic"]`` via ``kanban_complete`` | gate believes ``['anthropic']`` | forged key dropped at the writer; gate reads ``['deepseek']`` |
| builder run carrying only ``served_families`` and no provenance | gate believes the claim | UNKNOWN — pages, fail closed |
| recorder-stamped legacy row (``served_source="agent.log:…"`` + ``served_families``) | ``deepseek`` | ``deepseek`` (unchanged) |
| review card, no token, parent run proves ``deepseek`` | token warning | **silent, exit 0** |
| review card, no token, parent run proves ``deepseek``, guard view | builder family UNKNOWN | ``skip: reviewer family xai is independent of builder family ['deepseek']`` |
| review card with ``BUILDER: deepseek`` | silent, exit 0 | silent, exit 0 |
| review card, no token, no links, no records | token warning | token warning (fail closed) |
