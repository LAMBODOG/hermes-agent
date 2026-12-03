# Fleet gate patches for SHA-5771

These two patches are the operator-side half of this PR. They live in `~/.hermes/scripts/`
on every fleet host, not in this repo, so they are shipped here as reviewable diffs instead
of an unreproducible "the gate is not installed" note.

Apply from the scripts directory, on a host that has the pristine files:

    cd ~/.hermes/scripts
    patch -p1 --dry-run < /path/to/patches/review-pin-guard.live-run-vs-finished-run.patch
    patch -p1 < /path/to/patches/review-pin-guard.live-run-vs-finished-run.patch
    patch -p1 --dry-run < /path/to/patches/review_independence.run-record-builder-family.patch
    patch -p1 < /path/to/patches/review_independence.run-record-builder-family.patch

Both were generated from the installed files that produced the 2026-12-02 pages
(`review-pin-guard.py` 35122 B, `review_independence.py` 187878 B) and were exercised
against a scratch board — see "Reproduction" below. `patch -p1 --dry-run` was run against
the live scripts on the review host for both files.

## `review-pin-guard.live-run-vs-finished-run.patch`

Implements the distinction the issue's second comment calls for:

* a **live** run (``status='running'``, ``ended_at IS NULL``) with an empty
  ``metadata.models_served`` is a measurement **in progress** — the guard now waits and
  counts it under ``reviewer-run-pending`` instead of paging;
* a **finished** run with the same empty column is a **defect in the record** and still
  pages ``UNKNOWN-FAMILY``.

Before this, both states were indistinguishable to the guard, so a reviewer mid-review
paged the operator forever and a verdict with no evidence looked identical.

## `review_independence.run-record-builder-family.patch`

The claim trap stops asking for a value the run record already holds. When a review card's
body has no ``BUILDER:`` token but the run records of its parent (or of a
``BUILDER-CARD:`` reference) name the served family, ``--claim-warning`` is silent:

* ``_recorded_families(db, task_id)`` reads ``models_served`` off the referenced card's own
  runs and maps each entry through ``provider_family``; an explicit ``family`` field wins,
  and ``unknown`` is never a family.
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
    patch -p1 < /path/to/patches/review-pin-guard.live-run-vs-finished-run.patch
    patch -p1 < /path/to/patches/review_independence.run-record-builder-family.patch
    HOME=</path>/patches/proof/fixture python3 review-pin-guard.py --verbose --dry-run
    RI_BOARD_DBS=</path>/patches/proof/fixture/.hermes/kanban.db \
        python3 review_independence.py --claim-warning <review-card-id>

Measured on 2026-12-02 with the patched pair:

| card state | before | after |
| --- | --- | --- |
| live reviewer run, no evidence | ``UNKNOWN-FAMILY … ran with no served model/provider evidence`` | ``… run is live and has not written served-model evidence yet — waiting`` |
| finished reviewer run, no evidence | ``UNKNOWN-FAMILY …`` | ``UNKNOWN-FAMILY …`` (unchanged — this is the defect) |
| builder run recorded ``deepseek``/``nous`` | skip (independent) | skip (independent), no page |
| review card, no token, parent run proves ``deepseek`` | token warning | **silent, exit 0** |
| review card, no token, parent run proves ``deepseek``, guard view | builder family UNKNOWN | ``skip: reviewer family xai is independent of builder family ['deepseek']`` |
| review card with ``BUILDER: deepseek`` | silent, exit 0 | silent, exit 0 |
| review card, no token, no links, no records | token warning | token warning (fail closed) |
