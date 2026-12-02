"""SHA-5761: a run's role is a machine-written CLAIM-TIME field.

`review_independence.is_reviewer_run` used to decide reviewer-ness from ambient card
state: the card's CURRENT status, and "this run id is newer than the newest
``review_requested``". Both are true for the builder's own next run, so a builder could
satisfy the review gate on its own card.

Measured on card ``t_5b6fe308``: the builder's run 104 handed off with
``review_requested``; runs 109/112 reviewed it; ``changes_requested`` sent it back; the
builder's own rework run 118 -- claimed out of ``ready`` -- read ``118 > 104`` and was
classified as a reviewer run.

These tests pin the new machine fact: ``task_runs.run_role`` (``builder``|``reviewer``)
and ``task_runs.engine_family`` are written inside the claim transaction, from the
claim's own source lane, and are NULL (never inferred) on rows that were never claimed.
"""

from __future__ import annotations

import sqlite3
import time

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc


@pytest.fixture
def kanban_home(tmp_path, monkeypatch):
    """Isolated HERMES_HOME with an empty kanban DB."""
    from pathlib import Path

    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()
    return home


def _roles(conn: sqlite3.Connection, task_id: str) -> list[tuple[int, str | None]]:
    return [
        (row["id"], row["run_role"])
        for row in conn.execute(
            "SELECT id, run_role FROM task_runs WHERE task_id = ? ORDER BY id", (task_id,)
        ).fetchall()
    ]


def _families(conn: sqlite3.Connection, task_id: str) -> list[str | None]:
    return [
        row["engine_family"]
        for row in conn.execute(
            "SELECT engine_family FROM task_runs WHERE task_id = ? ORDER BY id", (task_id,)
        ).fetchall()
    ]


def test_schema_carries_the_claim_time_fields(kanban_home):
    conn = kbc.connect()
    try:
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(task_runs)")}
    finally:
        conn.close()
    assert {"run_role", "engine_family"} <= cols


def test_builder_claim_writes_builder_and_review_claim_writes_reviewer(kanban_home):
    """The claim lane is the ONLY input: ready -> builder, review -> reviewer."""
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="skill: ship the builder lane", assignee="cc")
        assert kb.claim_task(conn, tid) is not None
        kb.request_review(conn, tid, summary="done, please review", force=True)
        assert kb.claim_review_task(conn, tid) is not None

        roles = _roles(conn, tid)
        assert [role for _id, role in roles] == ["builder", "reviewer"]
    finally:
        conn.close()


def test_builder_rework_run_after_changes_requested_is_never_a_reviewer_run(kanban_home):
    """The t_5b6fe308 sequence: the rework run is newer than the last review handoff,
    yet it is a BUILDER run -- and the reviewer runs around it are reviewer runs."""
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="[FIX] something real", assignee="cc")
        builder = kb.claim_task(conn, tid)
        assert builder is not None
        builder_run = conn.execute(
            "SELECT current_run_id FROM tasks WHERE id = ?", (tid,)
        ).fetchone()["current_run_id"]
        kb.request_review(conn, tid, summary="first pass", force=True)
        assert kb.claim_review_task(conn, tid) is not None
        reviewer_run = conn.execute(
            "SELECT current_run_id FROM tasks WHERE id = ?", (tid,)
        ).fetchone()["current_run_id"]
        ok, implementer = kb.request_changes(
            conn, tid, reason="assert the field is written at claim time",
        )
        assert ok, implementer
        assert kb.claim_task(conn, tid) is not None
        rework_run = conn.execute(
            "SELECT current_run_id FROM tasks WHERE id = ?", (tid,)
        ).fetchone()["current_run_id"]

        # The retired heuristic's exact trigger: the rework run is NEWER than the last
        # review_requested run, so `run_id > latest_review_run` called it a reviewer.
        assert rework_run > builder_run
        latest_review_request = conn.execute(
            "SELECT run_id FROM task_events WHERE task_id = ? AND kind = 'review_requested' "
            "ORDER BY id DESC LIMIT 1", (tid,),
        ).fetchone()["run_id"]
        assert rework_run > latest_review_request

        roles = dict(_roles(conn, tid))
        assert roles[builder_run] == "builder"
        assert roles[reviewer_run] == "reviewer"
        assert roles[rework_run] == "builder"
        assert set(roles.values()) <= {"builder", "reviewer"}
    finally:
        conn.close()


def test_claim_engine_family_is_the_gate_answer_never_a_guess(kanban_home, monkeypatch):
    """Plumbing: the claim asks the host gate; with no gate it stores NULL, not a guess."""
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="pinned review card", assignee="redcell")
        monkeypatch.setattr(kb, "_CLAIM_GATE", None)
        assert kb.claim_task(conn, tid) is not None
        assert _families(conn, tid) == [None]
    finally:
        conn.close()

    class _Gate:
        @staticmethod
        def claim_engine_family(profile: str = "", model: str = "", provider: str = "") -> str:
            return "Grok" if (model, provider, profile) else ""

    conn = kbc.connect()
    try:
        tid = kb.create_task(
            conn, title="pinned review card 2", assignee="redcell",
            model_override="grok-4.7", provider_override="xai-oauth",
        )
        monkeypatch.setattr(kb, "_CLAIM_GATE", _Gate)
        assert kb.claim_task(conn, tid) is not None
        assert _families(conn, tid) == ["grok"]

        # A gate that raises must not break the claim, and must not fabricate a family.
        class _Broken:
            @staticmethod
            def claim_engine_family(**_kw) -> str:
                raise RuntimeError("gate exploded")

        tid2 = kb.create_task(conn, title="broken gate card", assignee="redcell")
        monkeypatch.setattr(kb, "_CLAIM_GATE", _Broken)
        assert kb.claim_task(conn, tid2) is not None
        assert _families(conn, tid2) == [None]
        run2 = conn.execute(
            "SELECT current_run_id FROM tasks WHERE id = ?", (tid2,)
        ).fetchone()["current_run_id"]
        assert _roles(conn, tid2) == [(run2, "builder")]
    finally:
        conn.close()


def test_legacy_rows_keep_null_and_read_as_no_machine_fact(kanban_home):
    """Fail closed: a row written before this field existed keeps NULL -- it is never
    back-filled from the card's status, its handoff order or its profile."""
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="legacy card", assignee="cc")
        now = int(time.time())
        conn.execute(
            "INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome) "
            "VALUES (?, 'cc', 'done', ?, ?, 'completed')", (tid, now, now),
        )
        conn.commit()
        row = conn.execute(
            "SELECT run_role, engine_family FROM task_runs WHERE task_id = ?", (tid,)
        ).fetchone()
        assert row["run_role"] is None
        assert row["engine_family"] is None

        # A synthetic run (never claimed) is not a reviewer either.
        kb.complete_task(conn, tid, summary="manual completion, no run")
        synth = conn.execute(
            "SELECT run_role FROM task_runs WHERE task_id = ? ORDER BY id DESC LIMIT 1", (tid,)
        ).fetchone()
        assert synth["run_role"] is None
    finally:
        conn.close()


def test_init_db_migrates_a_board_that_predates_the_columns(kanban_home, tmp_path):
    """A board created by an older hermes-agent heals on connect: add optional columns."""
    db_path = tmp_path / "legacy" / "kanban.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    seed = sqlite3.connect(db_path)
    seed.execute(
        "CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT NOT NULL, "
        "status TEXT NOT NULL, created_at INTEGER NOT NULL)"
    )
    seed.execute(
        "CREATE TABLE task_runs (id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "task_id TEXT NOT NULL, profile TEXT, step_key TEXT, status TEXT NOT NULL, "
        "claim_lock TEXT, claim_expires INTEGER, worker_pid INTEGER, "
        "max_runtime_seconds INTEGER, last_heartbeat_at INTEGER, "
        "started_at INTEGER NOT NULL, ended_at INTEGER, outcome TEXT, summary TEXT, "
        "metadata TEXT, error TEXT)"
    )
    seed.execute(
        "INSERT INTO tasks (id, title, status, created_at) VALUES ('t_legacy', 'old', 'done', 0)"
    )
    seed.execute(
        "INSERT INTO task_runs (task_id, status, started_at, ended_at, outcome) "
        "VALUES ('t_legacy', 'done', 1, 2, 'completed')"
    )
    seed.commit()
    seed.close()

    conn = kbc.connect(db_path)
    try:
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(task_runs)")}
        assert {"run_role", "engine_family"} <= cols
        old = conn.execute(
            "SELECT run_role, engine_family FROM task_runs WHERE task_id = 't_legacy'"
        ).fetchone()
        assert old["run_role"] is None and old["engine_family"] is None
    finally:
        conn.close()
