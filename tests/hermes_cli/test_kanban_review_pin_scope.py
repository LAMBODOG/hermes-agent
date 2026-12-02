"""The reviewer's pin must not be inherited by the implementer.

Measured defect (board bank-readiness, 2026-11-29): a pin written for the
REVIEW phase — ``review-pin-guard`` runs ``hermes kanban set-model <id>
grok-4.7 --provider xai-oauth`` on cards sitting in ``review`` — survived
``request_changes`` and the next dispatch launched the BUILDER on the
reviewer's engine:

* ``t_fe2b963a``: after a redcell review the row read ``status=ready
  assignee=cc model_override=grok-4.7 provider_override=xai-oauth``.
* ``t_e5c4d2fd``: review verdict 20:28, then run 13285 spawned ``cc pid=28398
  model=grok-4.7``. After ``set-model t_e5c4d2fd none`` run 13286 spawned
  ``model=None`` (correct).

The pin column is task-scoped, so it cannot express "for the reviewer only".
The fix clears it on the review -> implementer exit and records the clear as a
``model_override_set`` event with ``previous``/``source``, which
``_guard_pin_events`` requires of any writer that moves a pin.

What each test is, precisely:

* ``test_request_changes_clears_the_review_pin`` and
  ``test_reopen_review_clears_the_review_pin`` are the RED ones: on the base
  commit the pin is still on the builder's row, and the dispatcher seam still
  resolves the reviewer's engine for the implementer.
* ``test_review_phase_still_dispatches_the_pinned_reviewer_engine``,
  ``test_review_pin_guard_repins_the_next_review`` and
  ``test_cli_set_model_none_still_clears_the_pin`` hold before and after: the
  reviewer-side pinning behaviour (``review-pin-guard``) and the operator's
  ``set-model none`` escape hatch must not regress.

The dispatcher clause is asserted through the real spawn seam,
``gateway.session_kanban.build_kanban_policy`` — not by re-reading the columns,
which would pass even if the seam stopped reading them.
"""

from __future__ import annotations

import json
import pathlib
from types import SimpleNamespace

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc

# review-pin-guard's first reviewer candidate: the pin the incident measured.
REVIEW_PIN = ("grok-4.7", "xai-oauth")
BUILDER = "cc"
REVIEWER = "redcell"


@pytest.fixture
def kanban_home(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(pathlib.Path, "home", lambda: tmp_path)
    kb.init_db()
    return SimpleNamespace(home=home, ws=ws)


def _task(conn, ns, title, assignee):
    return kb.create_task(
        conn, title=title, assignee=assignee,
        workspace_kind="dir", workspace_path=str(ns.ws),
    )


def _pin(conn, tid):
    row = conn.execute(
        "SELECT model_override, provider_override FROM tasks WHERE id = ?", (tid,),
    ).fetchone()
    return row["model_override"], row["provider_override"]


def _events(conn, tid, kind=None):
    rows = conn.execute(
        "SELECT kind, payload FROM task_events WHERE task_id = ? ORDER BY id", (tid,),
    ).fetchall()
    out = [(r["kind"], json.loads(r["payload"]) if r["payload"] else None) for r in rows]
    return [e for e in out if e[0] == kind] if kind else out


def _profile_dir(home, name):
    profile = home / "profiles" / name
    profile.mkdir(parents=True, exist_ok=True)
    (profile / "config.yaml").write_text("{}\n")  # identity marker: a bare dir is not a live profile
    return profile


def _dispatch_policy(home, conn, tid):
    """Resolve the model/provider the dispatcher would spawn this task with.

    This is the production seam (``gateway.session_kanban.build_kanban_policy``):
    it reads the task row off the board and feeds model/provider into
    ``build_policy``. The task must be claimed and running, which is the only
    state a spawn can happen in.
    """
    from gateway.session_contract import SessionActor
    from gateway.session_kanban import build_kanban_policy

    task = kb.get_task(conn, tid)
    profile = _profile_dir(home, task.assignee)
    actor = SessionActor("owner", str(profile), frozenset({"session:create"}), "transport")
    connection = SimpleNamespace(
        authority=SimpleNamespace(profile_id=str(profile)), actor=actor, native_owner=True,
    )
    config = {
        "model": {"default": "profile-model", "provider": "custom"},
        "platform_toolsets": {"cli": ["terminal"]},
    }
    params = {
        "board": "default",
        "task_id": tid,
        "run_id": task.current_run_id,
        "claim_lock": task.claim_lock,
        "db": str(kb.kanban_db_path()),
    }
    policy, _secrets = build_kanban_policy(connection, params, config)
    return policy


def _into_review(conn, ns, *, implementer=BUILDER, reviewer=REVIEWER):
    """Implementer claims, hands off to review, reviewer claims from review.

    Returns ``(task_id, review_run_id)`` — the state ``review-pin-guard`` writes
    its pin into: ``status='running'`` under a run whose ``claimed`` event says
    ``source_status=review``.
    """
    tid = _task(conn, ns, "pinned review", implementer)
    assert kb.claim_task(conn, tid)
    task = kb.get_task(conn, tid)
    assert kb.request_review(
        conn, tid, summary="implementation complete", reviewer=reviewer,
        expected_run_id=task.current_run_id,
    )
    review = kb.claim_review_task(conn, tid, claimer="reviewer:1")
    assert review is not None and review.current_run_id is not None
    return tid, review.current_run_id


def _pin_for_review(conn, tid):
    """The pin review-pin-guard writes: the reviewer's engine, on the review row."""
    assert kb.set_model_override(conn, tid, *REVIEW_PIN, source="review-pin-guard")
    assert _pin(conn, tid) == REVIEW_PIN


# ---------------------------------------------------------------------------
# The defect: the review pin reaches the implementer
# ---------------------------------------------------------------------------


def test_request_changes_clears_the_review_pin(kanban_home):
    """``request_changes`` returns the card to the implementer; the reviewer's
    pin must not ride along. t_fe2b963a / t_e5c4d2fd, driven end to end."""
    with kbc.connect() as conn:
        tid, review_run = _into_review(conn, kanban_home)
        _pin_for_review(conn, tid)

        ok, implementer = kb.request_changes(
            conn, tid, reason="add a boundary assertion", expected_run_id=review_run,
        )
        assert ok, implementer
        assert implementer == BUILDER

        task = kb.get_task(conn, tid)
        assert task.assignee == BUILDER, "the card did not route back to the implementer"
        assert (task.model_override, task.provider_override) == (None, None), (
            "the reviewer's pin survived onto the builder's row: "
            f"{_pin(conn, tid)}"
        )

        # ...and the seam that actually spawns the worker agrees.
        assert kb.claim_task(conn, tid)
        policy = _dispatch_policy(kanban_home.home, conn, tid)
        assert (policy.model, policy.provider) == ("profile-model", "custom"), (
            f"the builder would still spawn on the reviewer's engine: {policy.model}"
        )


def test_request_changes_records_the_clear_as_an_authoritative_event(kanban_home):
    """A clear the audit trail cannot explain is the t_cbd5e69e bug: the event
    must name what was replaced and who replaced it."""
    with kbc.connect() as conn:
        tid, review_run = _into_review(conn, kanban_home)
        _pin_for_review(conn, tid)

        ok, _implementer = kb.request_changes(
            conn, tid, reason="rework", expected_run_id=review_run,
        )
        assert ok

        clears = [e[1] for e in _events(conn, tid, "model_override_set") if e[1]["model"] is None]
        assert len(clears) == 1, f"expected exactly one pin clear, got {clears}"
        clear = clears[0]
        assert clear["previous"] == {"model": REVIEW_PIN[0], "provider": REVIEW_PIN[1]}
        assert clear["source"] == "request_changes"


def test_reopen_review_clears_the_review_pin(kanban_home):
    """The sibling door: ``reopen_review_task`` (``hermes kanban reopen-review``,
    the dashboard's "return to implementer") is the same review -> implementer
    transition and must clear the same pin."""
    with kbc.connect() as conn:
        tid = _task(conn, kanban_home, "reopened review", BUILDER)
        assert kb.claim_task(conn, tid)
        task = kb.get_task(conn, tid)
        assert kb.request_review(
            conn, tid, summary="handoff", reviewer=REVIEWER,
            expected_run_id=task.current_run_id,
        )
        _pin_for_review(conn, tid)

        assert kb.reopen_review_task(conn, tid)
        assert _pin(conn, tid) == (None, None), (
            f"reopen-review handed the reviewer's pin to the implementer: {_pin(conn, tid)}"
        )
        assert kb.get_task(conn, tid).assignee == BUILDER


# ---------------------------------------------------------------------------
# Must not regress: reviewer-side pinning, and the operator's clear
# ---------------------------------------------------------------------------


def test_review_phase_still_dispatches_the_pinned_reviewer_engine(kanban_home):
    """The ``review-pin-guard`` behaviour the fix must preserve: a card pinned
    while in review spawns its reviewer on that engine."""
    with kbc.connect() as conn:
        tid, _review_run = _into_review(conn, kanban_home)
        _pin_for_review(conn, tid)

        policy = _dispatch_policy(kanban_home.home, conn, tid)
        assert (policy.model, policy.provider) == REVIEW_PIN, (
            "reviewer-side pinning regressed: the reviewer would not run on its engine"
        )


def test_review_pin_guard_repins_the_next_review(kanban_home):
    """review-pin-guard only acts on a review card with NO override. The clear
    hands it that precondition back for the next cycle instead of leaving a
    stale reviewer pin on the row."""
    with kbc.connect() as conn:
        tid, review_run = _into_review(conn, kanban_home)
        _pin_for_review(conn, tid)
        assert kb.request_changes(conn, tid, reason="rework", expected_run_id=review_run)[0]

        # Builder runs the rework (no pin), hands back for the next review.
        assert kb.claim_task(conn, tid)
        task = kb.get_task(conn, tid)
        assert kb.request_review(
            conn, tid, summary="reworked", reviewer=REVIEWER,
            expected_run_id=task.current_run_id,
        )
        assert _pin(conn, tid) == (None, None), "a fresh review must start unpinned"

        # The guard's own write is still what pins the review phase.
        assert kb.claim_review_task(conn, tid, claimer="reviewer:2") is not None
        _pin_for_review(conn, tid)
        review_policy = _dispatch_policy(kanban_home.home, conn, tid)
        assert (review_policy.model, review_policy.provider) == REVIEW_PIN


def test_cli_set_model_none_still_clears_the_pin(kanban_home):
    """``hermes kanban set-model <id> none`` is the operator's escape hatch and
    the command that was used to recover both incidents."""
    from hermes_cli import kanban as kc

    with kbc.connect() as conn:
        tid = _task(conn, kanban_home, "operator clear", BUILDER)
        assert kb.set_model_override(conn, tid, *REVIEW_PIN, source="review-pin-guard")

    out = kc.run_slash(f"set-model {tid} none")
    assert "Cleared model override" in out, out

    with kbc.connect() as conn:
        assert _pin(conn, tid) == (None, None)


def test_parent_reopen_demotion_clears_the_review_pin(kanban_home):
    """Third door onto the same bug: ``claim_review_task`` demotes ``review ->
    todo`` when an ancestor reopened, and ``todo`` is the IMPLEMENTER lane, so
    the reviewer's pin must not survive that exit either."""
    with kbc.connect() as conn:
        parent = _task(conn, kanban_home, "ancestor", "planner")
        assert kb.complete_task(conn, parent, result="done")
        tid = kb.create_task(
            conn, title="child in review", assignee=BUILDER, parents=[parent],
            workspace_kind="dir", workspace_path=str(kanban_home.ws),
        )
        assert kb.claim_task(conn, tid)
        task = kb.get_task(conn, tid)
        assert task is not None
        assert kb.request_review(
            conn, tid, summary="implementation complete", reviewer=REVIEWER,
            expected_run_id=task.current_run_id,
        )
        _pin_for_review(conn, tid)

        # The ancestor reopens while the card waits in review.
        with kb.write_txn(conn):
            conn.execute(
                "UPDATE tasks SET status = 'todo', completed_at = NULL WHERE id = ?",
                (parent,),
            )

        assert kb.claim_review_task(conn, tid, claimer="reviewer:1") is None, (
            "the demotion did not happen, so this test proves nothing"
        )
        task = kb.get_task(conn, tid)
        assert task is not None
        assert task.status == "todo", task.status
        assert (task.model_override, task.provider_override) == (None, None), (
            f"the reviewer's pin survived the review -> todo demotion: {_pin(conn, tid)}"
        )
        clears = [
            p for _k, p in _events(conn, tid, "model_override_set")
            if p is not None and p["model"] is None
        ]
        assert clears, "the pin was cleared with no audit event"
        assert clears[-1]["source"] == "parent_reopen_demotion"
        assert clears[-1]["previous"] == {"model": REVIEW_PIN[0], "provider": REVIEW_PIN[1]}
