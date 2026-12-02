"""Dispatch ordering fairness: a waiting review must not starve (SHA-5735).

Measured 2026-12-01 on the ``bank-readiness`` board: ``t_cd67233b`` sat
``running`` for 110 min with a dead worker pid, was reclaimed (freeing the host
slot), and the dispatcher immediately re-spawned **that same card** while
``t_152b1337`` — a review card that had waited 45+ min for the slot — stayed
unserved. Three separate mechanisms produced that:

1. A review row carrying an *expired* claim was invisible to dispatch: the
   stale-claim sweep only looks at ``running`` rows, and ``_lane_rows`` skips
   every row whose ``claim_lock`` is set. The review silently vanished from the
   lane and its fairness reservation was never taken.
2. ``_lane_rows`` ordered ties by ``created_at`` ASC, so the card that had just
   leaked the slot (oldest row) was first in line to take it back.
3. Nothing surfaced the wait: ``stats`` only reported the oldest *ready* age.

These tests pin the ordering fix. ``MAX_PER_HOST`` / engine caps are
deliberately untouched — ordering applies inside the budget, never beyond it.
"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_dispatch as kbd
from hermes_cli import kanban_db_connect as kbc


@pytest.fixture
def kanban_home(tmp_path, monkeypatch):
    """Isolated HERMES_HOME with an empty kanban DB."""
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()
    return home


def _review_dispatch_on(monkeypatch):
    import hermes_cli.config as cfgmod
    monkeypatch.setattr(
        cfgmod, "load_config",
        lambda *a, **k: {"kanban": {"review_dispatch": True}},
    )


def _fake_spawn_factory(spawns: list):
    def fake_spawn(task, workspace, board=None):
        spawns.append(task.id)
        return 42
    return fake_spawn


def _set_status(conn: sqlite3.Connection, task_id: str, status: str) -> None:
    conn.execute("UPDATE tasks SET status = ? WHERE id = ?", (status, task_id))


def _spawned_ids(res) -> list[str]:
    return [task_id for task_id, *_ in res.spawned]


def _set_queue_entry_clock(conn: sqlite3.Connection, task_id: str, ts: int) -> None:
    """Backdate when ``task_id`` entered its lane.

    Pre-fix schemas have no ``requeued_at``: dispatch and stats fall back to
    ``created_at`` there, so the test writes whichever column exists.
    """
    cols = {row["name"] for row in conn.execute("PRAGMA table_info(tasks)")}
    column = "requeued_at" if "requeued_at" in cols else "created_at"
    conn.execute(f"UPDATE tasks SET {column} = ? WHERE id = ?", (ts, task_id))


# ---------------------------------------------------------------------------
# 1. The measured sequence: dead run reclaimed -> review already waiting
# ---------------------------------------------------------------------------


def test_waiting_review_beats_a_just_reclaimed_card(
    kanban_home, all_assignees_spawnable, monkeypatch,
):
    """Today's bug, in order: reclaim frees the slot, the reclaiming card must
    NOT take it back ahead of a review that has been waiting."""
    _review_dispatch_on(monkeypatch)
    now = int(time.time())
    spawns: list = []
    with kbc.connect() as conn:
        # Review card that has been waiting 45 min for a slot. Its dispatch
        # claimed the row, the worker died, and the claim expired without any
        # sweep clearing it (the stale-claim sweep only inspects `running`).
        review_id = kb.create_task(conn, title="review-waiting", assignee="reviewer")
        _set_status(conn, review_id, "review")
        conn.execute(
            "UPDATE tasks SET created_at = ?, claim_lock = 'scooby.local:1', "
            "claim_expires = ?, worker_pid = 0 WHERE id = ?",
            (now - 2700, now - 600, review_id),
        )
        # A card sitting `running` on a dead worker, then reclaimed.
        reclaimed_id = kb.create_task(conn, title="just-reclaimed", assignee="alice")
        assert kb.claim_task(conn, reclaimed_id) is not None
        assert kb.reclaim_task(conn, reclaimed_id) is True

        res = kbd.dispatch_once(
            conn, spawn_fn=_fake_spawn_factory(spawns), max_in_progress=1,
        )

    assert _spawned_ids(res) == [review_id], (
        "the reclaimed card re-took the slot ahead of a review that waited 45 min"
    )


# ---------------------------------------------------------------------------
# 2. A reclaimed card cannot outrank a card already waiting at its priority
# ---------------------------------------------------------------------------


def test_reclaimed_card_waits_behind_an_older_same_priority_card(
    kanban_home, all_assignees_spawnable, monkeypatch,
):
    """Same priority, one slot: the card that has been waiting longest wins.

    ``first`` was created first (so ``created_at`` ASC would hand it the slot
    back the moment it is reclaimed) but it re-entered the queue seconds ago.
    ``second`` has been waiting since it was created.
    """
    _review_dispatch_on(monkeypatch)
    spawns: list = []
    with kbc.connect() as conn:
        first_id = kb.create_task(conn, title="runs-then-reclaimed", assignee="alice")
        second_id = kb.create_task(conn, title="waiting-since-created", assignee="alice")
        assert kb.claim_task(conn, first_id) is not None
        # Guarantee the reclaim lands in a later second than both creations so
        # the assertion cannot hinge on a same-second tie.
        time.sleep(1.1)
        assert kb.reclaim_task(conn, first_id) is True

        res = kbd.dispatch_once(
            conn, spawn_fn=_fake_spawn_factory(spawns), max_in_progress=1,
        )

    assert _spawned_ids(res) == [second_id], (
        "a card reclaimed a second ago outranked a card already waiting"
    )


# ---------------------------------------------------------------------------
# 3. Starvation is visible: stats reports the oldest review wait
# ---------------------------------------------------------------------------


def test_stats_report_the_oldest_waiting_review(kanban_home):
    now = int(time.time())
    with kbc.connect() as conn:
        young = kb.create_task(conn, title="young-review", assignee="reviewer")
        _set_status(conn, young, "review")
        oldest = kb.create_task(conn, title="old-review", assignee="reviewer")
        _set_status(conn, oldest, "review")
        conn.execute(
            "UPDATE tasks SET created_at = ? WHERE id = ?", (now - 600, young),
        )
        conn.execute(
            "UPDATE tasks SET created_at = ? WHERE id = ?", (now - 2700, oldest),
        )
        _set_queue_entry_clock(conn, young, now - 600)
        _set_queue_entry_clock(conn, oldest, now - 2700)
        stats = kb.board_stats(conn)

    wait = stats.get("oldest_review_wait_seconds")
    assert wait is not None, "board_stats does not report review wait at all"
    assert wait >= 2600, f"oldest review wait under-reported: {wait}"
    assert stats.get("oldest_review_task_id") == oldest


def test_stats_report_the_oldest_WAITING_review_not_one_already_in_flight(kanban_home):
    """A review with a live claim is being served, not waiting.

    The oldest-wait line must name the unclaimed review that is actually
    starving for a slot, not a longer-lived review whose worker is already on
    it — otherwise a busy review hides the starvation and the wait number lies.
    """
    now = int(time.time())
    with kbc.connect() as conn:
        in_flight = kb.create_task(conn, title="review-being-served", assignee="reviewer")
        _set_status(conn, in_flight, "review")
        waiting = kb.create_task(conn, title="review-actually-waiting", assignee="reviewer")
        _set_status(conn, waiting, "review")
        conn.execute(
            "UPDATE tasks SET claim_lock = 'scooby.local:7', claim_expires = ?, "
            "created_at = ? WHERE id = ?",
            (now + 600, now - 3600, in_flight),
        )
        conn.execute("UPDATE tasks SET created_at = ? WHERE id = ?", (now - 120, waiting))
        _set_queue_entry_clock(conn, in_flight, now - 3600)
        _set_queue_entry_clock(conn, waiting, now - 120)
        stats = kb.board_stats(conn)

    assert stats.get("oldest_review_task_id") == waiting, (
        "a claimed in-flight review masked the unclaimed review that is waiting"
    )
    assert stats.get("oldest_review_wait_seconds") is not None
    assert stats["oldest_review_wait_seconds"] <= 200, (
        "the wait reported an in-flight review's age, not the waiting one's"
    )


# ---------------------------------------------------------------------------
# 4. The stale-claim sweep clears expired claims on ready/review rows too
# ---------------------------------------------------------------------------


def test_stale_claim_sweep_clears_ready_and_review_rows(kanban_home):
    now = int(time.time())
    with kbc.connect() as conn:
        review_id = kb.create_task(conn, title="stuck-review", assignee="reviewer")
        _set_status(conn, review_id, "review")
        ready_id = kb.create_task(conn, title="stuck-ready", assignee="alice")
        running_id = kb.create_task(conn, title="live-run", assignee="bob")
        assert kb.claim_task(conn, running_id) is not None
        conn.execute(
            "UPDATE tasks SET claim_lock = 'scooby.local:9', claim_expires = ? "
            "WHERE id = ?", (now - 120, review_id),
        )
        conn.execute(
            "UPDATE tasks SET claim_lock = 'scooby.local:9', claim_expires = ? "
            "WHERE id = ?", (now - 120, ready_id),
        )

        kb.release_stale_claims(conn)

        rows = {
            row["id"]: row
            for row in conn.execute(
                "SELECT id, status, claim_lock FROM tasks WHERE id IN (?, ?, ?)",
                (review_id, ready_id, running_id),
            )
        }

    assert rows[review_id]["claim_lock"] is None, "expired claim still hides a review row"
    assert rows[ready_id]["claim_lock"] is None, "expired claim still hides a ready row"
    assert rows[running_id]["claim_lock"] is not None, "a live running claim was released"


# ---------------------------------------------------------------------------
# 5. Ordering never becomes capacity: the host cap still gates dispatch
# ---------------------------------------------------------------------------


def test_ordering_never_overshoots_the_host_cap(
    kanban_home, all_assignees_spawnable, monkeypatch,
):
    """MAX_PER_HOST / max_in_progress semantics are untouched by this change."""
    _review_dispatch_on(monkeypatch)
    spawns: list = []
    with kbc.connect() as conn:
        running_id = kb.create_task(conn, title="occupies-the-only-slot", assignee="bob")
        assert kb.claim_task(conn, running_id) is not None
        _set_status(conn, kb.create_task(conn, title="waiting-review", assignee="reviewer"), "review")
        kb.create_task(conn, title="waiting-ready", assignee="alice")

        res = kbd.dispatch_once(
            conn, spawn_fn=_fake_spawn_factory(spawns), max_in_progress=1,
        )

    assert _spawned_ids(res) == [], "ordering must not create capacity past the host cap"
