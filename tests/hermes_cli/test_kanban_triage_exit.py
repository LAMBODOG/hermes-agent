"""``triage`` is a queue with a supported exit.

TELOS: a card must never be able to sit in a queue with no supported way out.

Measured 2026-12-01 (five cards parked in ``triage``, board ``ready 0``, engine
idle): both tool-level exits refused — ``kanban_complete`` answered *"unknown id,
stale run, or already terminal"* and ``kanban_unblock`` answered *"not blocked or
unknown"* — so the only way out was a raw ``BEGIN IMMEDIATE`` board write, which
bypasses the event log and run accounting.

The named lifecycle asserted here:

* ``block_task``'s loop breaker (``BLOCK_RECURRENCE_LIMIT`` same-kind re-blocks)
  is what parks a card in ``triage``. Nothing routes *into* triage otherwise.
* ``specify_triage_task`` — the specifier profile's exit — is ``triage -> todo``
  (its own suite: ``tests/hermes_cli/test_kanban_specify.py``).
* ``unblock_task`` (the orchestrator's ``kanban_unblock``) is ``triage -> ready``,
  or ``todo`` while a parent is still open, and records an ``unblocked`` event
  whose payload names ``from_status='triage'``.
* ``complete_task`` (the orchestrator's ``kanban_complete``) closes a triage card
  the orchestrator rules moot — ``triage -> done``. The non-review evidence gate
  still applies, so an empty close stays refused.
* ``block_recurrences`` deliberately survives the unblock (it is the loop
  breaker's memory); only a successful ``complete`` clears it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc


@pytest.fixture
def kanban_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()
    return home


def _running_task(conn, title="t", parents=()):
    """Create a task (linked under ``parents`` first) and drive it to ``running``."""
    tid = kb.create_task(conn, title=title, assignee="worker")
    for parent in parents:
        kb.link_tasks(conn, parent_id=parent, child_id=tid)
    if parents:
        # A child behind an unfinished parent cannot be claimed, so the running
        # phase is forced: this is the state a running child is in when its
        # parent reopens underneath it.
        _make_running_again(conn, tid)
    else:
        with kb.write_txn(conn):
            conn.execute("UPDATE tasks SET status='ready' WHERE id=?", (tid,))
        assert kb.claim_task(conn, tid, claimer="worker") is not None
    return tid


def _make_running_again(conn, tid):
    with kb.write_txn(conn):
        conn.execute("UPDATE tasks SET status='running' WHERE id=?", (tid,))


def _triage_via_loop_breaker(conn, parents=()):
    """Park a card in ``triage`` the only way the kernel parks one: the
    same-kind re-block that trips ``BLOCK_RECURRENCE_LIMIT``."""
    tid = _running_task(conn, parents=parents)
    assert kb.block_task(conn, tid, reason="x", kind="capability")
    assert kb.unblock_task(conn, tid)
    _make_running_again(conn, tid)
    assert kb.block_task(conn, tid, reason="x", kind="capability")
    parked = kb.get_task(conn, tid)
    assert parked.status == "triage", (parked.status, parked.block_kind)
    assert parked.block_recurrences == kb.BLOCK_RECURRENCE_LIMIT
    return tid


def _events(conn, tid, kind):
    return [e for e in kb.list_events(conn, tid) if e.kind == kind]


def test_unblock_task_escapes_triage(kanban_home: Path) -> None:
    """The orchestrator's ``kanban_unblock`` is a real triage exit (measured
    failure: it answered "not blocked or unknown")."""
    with kbc.connect_closing() as conn:
        tid = _triage_via_loop_breaker(conn)

        assert kb.unblock_task(conn, tid) is True

        after = kb.get_task(conn, tid)
        assert after.status == "ready"
        # The loop breaker's memory survives a human/orchestrator unblock:
        # resetting it here would restore the unbounded cron-unblock loop.
        assert after.block_recurrences == kb.BLOCK_RECURRENCE_LIMIT
        payload = _events(conn, tid, "unblocked")[-1].payload or {}
        assert payload.get("from_status") == "triage"
        assert payload.get("status") == "ready"


def test_unblock_task_triage_with_open_parent_lands_todo(kanban_home: Path) -> None:
    """A triage card whose parent is still open re-gates to ``todo`` instead of
    running ahead of its dependency."""
    with kbc.connect_closing() as conn:
        parent = kb.create_task(conn, title="open-parent", assignee="alice")
        tid = _triage_via_loop_breaker(conn, parents=(parent,))

        assert kb.unblock_task(conn, tid) is True

        assert kb.get_task(conn, tid).status == "todo"
        payload = _events(conn, tid, "unblocked")[-1].payload or {}
        assert payload.get("from_status") == "triage"
        assert payload.get("status") == "todo"


def test_complete_task_closes_a_triage_card(kanban_home: Path) -> None:
    """The orchestrator's ``kanban_complete`` closes a moot triage card (measured
    failure: it answered "unknown id, stale run, or already terminal")."""
    with kbc.connect_closing() as conn:
        tid = _triage_via_loop_breaker(conn)

        assert kb.complete_task(conn, tid, result="moot: superseded by t_deadbeef") is True

        done = kb.get_task(conn, tid)
        assert done.status == "done"
        assert done.block_recurrences == 0          # complete clears the loop memory
        closed = _events(conn, tid, "completed")[-1]
        # the completed payload carries the summary line + result length; the
        # full text lives on the task row
        assert (closed.payload or {}).get("result_len", 0) > 0
        assert "t_deadbeef" in (done.result or "")


def test_complete_task_refuses_an_evidence_free_triage_close(kanban_home: Path) -> None:
    """Widening the exit does not open a silent close: a triage card still needs
    evidence, exactly like every other non-review status."""
    with kbc.connect_closing() as conn:
        tid = _triage_via_loop_breaker(conn)

        with pytest.raises(kb.EmptyCompletionError):
            kb.complete_task(conn, tid)

        assert kb.get_task(conn, tid).status == "triage"


def test_unblock_task_still_refuses_a_terminal_card(kanban_home: Path) -> None:
    """Control: the widened status list is ``blocked|scheduled|triage``, not
    "any status" — a done card stays done."""
    with kbc.connect_closing() as conn:
        tid = _triage_via_loop_breaker(conn)
        assert kb.complete_task(conn, tid, result="moot")

        assert kb.unblock_task(conn, tid) is False
        assert kb.get_task(conn, tid).status == "done"
