# Fleet gate patches for SHA-5771

These two patches are the operator-side half of this PR. They live in `~/.hermes/scripts/`
on every fleet host, not in this repo, so they are shipped here as reviewable diffs instead
of an unreproducible "the gate is not installed" note.

Apply from the scripts directory, on a host that has the pristine files:

    cd ~/.hermes/scripts
    git apply -p1 --check /path/to/patches/review-pin-guard.live-run-vs-finished-run.patch
    git apply -p1        /path/to/patches/review-pin-guard.live-run-vs-finished-run.patch
    git apply -p1 --check /path/to/patches/review_independence.run-record-builder-family.patch
    git apply -p1        /path/to/patches/review_independence.run-record-builder-family.patch

Both were generated from the installed files that produced the 2026-12-02 pages
(`review-pin-guard.py` 35122 B, `review_independence.py` 187878 B) and were exercised
against a scratch board — see "Reproduction" below.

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

The claim warning no longer sends the operator into ``agent.log``. When the card body has
no ``BUILDER:`` token but the run records of the card's parent (or a ``BUILDER-CARD:``
reference) name a served family, the warning names that family:

    REVIEW-INDEPENDENCE: card body has no BUILDER: <family> token. ... Run records already
    prove builder family(ies): deepseek — record that value, no other lookup needed.

It does **not** silence the token trap, and that is deliberate: the verdict gate parses
``tasks.body``, and a citation may constrain a declaration but never stand in for one. The
hand-work the issue measured was reconstructing the family from ``agent.log``; that lookup
is what this removes.

## Reproduction

Build a scratch board with the three record states and run both gates against it with
``HOME``/``RI_BOARD_DBS`` pointed at the fixture (never the live board):

    python3 -B .proof/fixture_make.py     # live / finished / recorded cards
    python3 -B .proof/fixture_extra.py    # parent-linked review cards for the claim warning
    HOME=$PWD/.proof/fixture python3 review-pin-guard.py --verbose --dry-run
    RI_BOARD_DBS=$PWD/.proof/fixture/.hermes/kanban.db python3 review_independence.py \
        --claim-warning <review-card-id>

Measured on 2026-12-02 with the patched pair:

| card state | before | after |
| --- | --- | --- |
| live reviewer run, no evidence | ``UNKNOWN-FAMILY … ran with no served model/provider evidence`` | ``… run is live and has not written served-model evidence yet — waiting`` |
| finished reviewer run, no evidence | ``UNKNOWN-FAMILY …`` | ``UNKNOWN-FAMILY …`` (unchanged — this is the defect) |
| builder run recorded ``deepseek``/``nous`` | skip (independent) | skip (independent), no page |
| review card, token absent, parent run proves ``deepseek`` | token warning, no family named | token warning **plus** ``Run records already prove builder family(ies): deepseek`` |
| review card with ``BUILDER: deepseek`` | silent, exit 0 | silent, exit 0 |
