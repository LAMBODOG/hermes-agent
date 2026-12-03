"""SHA-5771: a closing run records what answered it, or says that it does not know.

Review independence is proven from ``task_runs.metadata.models_served``. Measured on
2026-12-02: ``task_runs`` 212 (``t_ccb49c89``, cc) carried metadata with no
``models_served`` after reaching ``review``, and 206 (``t_ef2244d1``, redcell) closed with
``metadata = NULL`` -- so the gate paged ``UNKNOWN-FAMILY`` and the verdict could only be
filed after the builder family was reconstructed from ``agent.log`` by hand.

These tests pin the kernel half of the contract: the writer keeps the evidence the worker
stamped, and a worker run that closed with none is marked ``unknown`` on the record plus a
``served_model_missing`` event -- never a silently empty field, which is indistinguishable
from "never written".

The tool half (``tools/kanban_tools._stamp_worker_session_metadata``) is covered in
``tests/tools/test_kanban_models_served_stamp.py``.
"""

from __future__ import annotations

import json
import sqlite3

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc

EVIDENCE = [
    {
        "model": "deepseek/deepseek-v4.1-flash",
        "provider": "nous",
        "source": "api-call",
        "calls": 4,
    }
]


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


def _newest_run(conn: sqlite3.Connection, task_id: str) -> sqlite3.Row:
    return conn.execute(
        "SELECT id, metadata, outcome, status FROM task_runs "
        "WHERE task_id = ? ORDER BY id DESC LIMIT 1",
        (task_id,),
    ).fetchone()


def _meta(row: sqlite3.Row) -> dict:
    return json.loads(row["metadata"]) if row["metadata"] else {}


def _events(conn: sqlite3.Connection, task_id: str, kind: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT id, payload FROM task_events WHERE task_id = ? AND kind = ? ORDER BY id",
        (task_id, kind),
    ).fetchall()


def test_worker_completion_keeps_the_stamped_served_models(kanban_home):
    """The evidence the worker's own tool stamped survives the terminal transition."""
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="build the thing", assignee="cc")
        assert kb.claim_task(conn, tid) is not None
        assert kb.complete_task(
            conn, tid, summary="shipped",
            metadata={"worker_session_id": "sess-cc-1", "models_served": list(EVIDENCE)},
            force=True,
        )
        meta = _meta(_newest_run(conn, tid))
        assert meta["worker_session_id"] == "sess-cc-1"
        assert meta["models_served"] == EVIDENCE
        assert kb.has_served_model_evidence(meta) is True
        assert _events(conn, tid, "served_model_missing") == []
    finally:
        conn.close()


def test_worker_completion_without_evidence_marks_unknown(kanban_home):
    """A worker run that cannot say what answered says ``unknown`` -- loudly."""
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="build with no evidence", assignee="cc")
        assert kb.claim_task(conn, tid) is not None
        assert kb.complete_task(
            conn, tid, summary="shipped", metadata={"worker_session_id": "sess-cc-2"},
            force=True,
        )
        run = _newest_run(conn, tid)
        meta = _meta(run)
        assert meta["models_served"] == [dict(kb.SERVED_MODEL_UNKNOWN)]
        assert kb.has_served_model_evidence(meta) is False
        events = _events(conn, tid, "served_model_missing")
        assert len(events) == 1
        assert json.loads(events[0]["payload"])["reason"].startswith("no served-model evidence")
    finally:
        conn.close()


def test_operator_completion_is_not_marked_unknown(kanban_home):
    """A human completion never claimed to be a worker run, so it is left alone."""
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="approve by hand", assignee="cc")
        assert kb.claim_task(conn, tid) is not None
        assert kb.request_review(conn, tid, summary="for review", force=True)
        assert kb.complete_task(conn, tid, result="approved by operator", force=True)
        meta = _meta(_newest_run(conn, tid))
        assert "models_served" not in meta
        assert _events(conn, tid, "served_model_missing") == []
    finally:
        conn.close()


def test_request_review_keeps_the_implementer_evidence(kanban_home):
    """The handoff run is the one the reviewer's gate reads: it must carry the model."""
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="hand off to review", assignee="cc")
        assert kb.claim_task(conn, tid) is not None
        assert kb.request_review(
            conn, tid, summary="please review",
            metadata={"worker_session_id": "sess-cc-3", "models_served": list(EVIDENCE)},
            force=True,
        )
        run = _newest_run(conn, tid)
        assert run["outcome"] == "review_requested"
        assert _meta(run)["models_served"] == EVIDENCE
    finally:
        conn.close()


def test_request_review_without_evidence_marks_unknown(kanban_home):
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="hand off blind", assignee="cc")
        assert kb.claim_task(conn, tid) is not None
        assert kb.request_review(
            conn, tid, summary="please review",
            metadata={"worker_session_id": "sess-cc-4"}, force=True,
        )
        meta = _meta(_newest_run(conn, tid))
        assert meta["models_served"] == [dict(kb.SERVED_MODEL_UNKNOWN)]
        assert len(_events(conn, tid, "served_model_missing")) == 1
    finally:
        conn.close()


def test_request_changes_records_the_reviewer_run(kanban_home):
    """The verdict run that REFUSED the work is the one nobody could attribute."""
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="review me", assignee="cc")
        assert kb.claim_task(conn, tid) is not None
        assert kb.request_review(conn, tid, summary="please review", force=True)
        assert kb.claim_review_task(conn, tid) is not None
        ok, detail = kb.request_changes(
            conn, tid, reason="missing tests",
            metadata={
                "worker_session_id": "sess-redcell-1",
                "models_served": [
                    {"model": "grok-4.7", "provider": "xai-oauth", "source": "api-call", "calls": 2}
                ],
            },
        )
        assert ok, detail
        run = _newest_run(conn, tid)
        assert run["outcome"] == "changes_requested"
        meta = _meta(run)
        assert meta["models_served"][0]["model"] == "grok-4.7"
        assert meta["worker_session_id"] == "sess-redcell-1"
    finally:
        conn.close()


def test_request_changes_without_evidence_marks_unknown(kanban_home):
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="review me blind", assignee="cc")
        assert kb.claim_task(conn, tid) is not None
        assert kb.request_review(conn, tid, summary="please review", force=True)
        assert kb.claim_review_task(conn, tid) is not None
        ok, detail = kb.request_changes(
            conn, tid, reason="missing tests", metadata={"worker_session_id": "sess-redcell-2"},
        )
        assert ok, detail
        assert _meta(_newest_run(conn, tid))["models_served"] == [dict(kb.SERVED_MODEL_UNKNOWN)]
    finally:
        conn.close()


def test_has_served_model_evidence_rejects_unknown_and_empty():
    assert kb.has_served_model_evidence(None) is False
    assert kb.has_served_model_evidence({}) is False
    assert kb.has_served_model_evidence({"models_served": []}) is False
    assert kb.has_served_model_evidence({"models_served": [{"model": "unknown"}]}) is False
    assert kb.has_served_model_evidence({"models_served": ["deepseek"]}) is False
    assert kb.has_served_model_evidence({"models_served": [{"model": "grok-4.7"}]}) is True


def test_unobserved_entry_keeps_the_alias_it_asked_for(kanban_home):
    """A call whose upstream named nothing is kept, stamped missing, with the request."""
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="blind upstream", assignee="cc")
        assert kb.claim_task(conn, tid) is not None
        unobserved = [{
            "model": "unknown", "provider": "unknown", "source": "unobserved",
            "requested_model": "deepseek/deepseek-v4.1-flash-1017", "calls": 3,
        }]
        assert kb.complete_task(
            conn, tid, summary="shipped",
            metadata={"worker_session_id": "sess-cc-9", "models_served": unobserved},
            force=True,
        )
        meta = _meta(_newest_run(conn, tid))
        assert meta["models_served"][0]["requested_model"] == "deepseek/deepseek-v4.1-flash-1017"
        assert meta["models_served"][0]["evidence"] == "missing"
        assert kb.has_served_model_evidence(meta) is False
        assert len(_events(conn, tid, "served_model_missing")) == 1
    finally:
        conn.close()


def test_served_model_evidence_pending_while_the_run_is_live(kanban_home):
    """A live run that has not answered yet is a WAIT, not a defect."""
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="still running", assignee="cc")
        assert kb.claim_task(conn, tid) is not None
        state, entries = kb.served_model_evidence(conn, tid)
        assert state == kb.SERVED_EVIDENCE_PENDING
        assert entries == []
    finally:
        conn.close()


def test_served_model_evidence_missing_once_the_run_finished(kanban_home):
    """The same empty column on a FINISHED run is a defect, and reads as one."""
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="finished blind", assignee="cc")
        assert kb.claim_task(conn, tid) is not None
        assert kb.complete_task(
            conn, tid, summary="shipped", metadata={"worker_session_id": "sess-cc-10"},
            force=True,
        )
        state, entries = kb.served_model_evidence(conn, tid)
        assert state == kb.SERVED_EVIDENCE_MISSING
        assert entries[0]["evidence"] == "missing"
        assert kb.served_model_evidence(conn, "t_does_not_exist")[0] == kb.SERVED_EVIDENCE_MISSING
    finally:
        conn.close()


def test_served_model_evidence_is_recorded_with_the_gates_own_entries(kanban_home):
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="answered", assignee="cc")
        assert kb.claim_task(conn, tid) is not None
        assert kb.request_review(
            conn, tid, summary="please review",
            metadata={"worker_session_id": "sess-cc-11", "models_served": list(EVIDENCE)},
            force=True,
        )
        state, entries = kb.served_model_evidence(conn, tid, profile="cc")
        assert state == kb.SERVED_EVIDENCE_RECORDED
        assert entries == EVIDENCE
    finally:
        conn.close()


def test_unknown_completion_carries_its_provenance(kanban_home):
    """A run with no measurement says WHICH kind of nothing it has (SHA-5771 AR finding 4)."""
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="nothing measured", assignee="cc")
        assert kb.claim_task(conn, tid) is not None
        assert kb.complete_task(
            conn, tid, summary="shipped", metadata={"worker_session_id": "sess-cc-12"},
            force=True,
        )
        meta = _meta(_newest_run(conn, tid))
        assert meta["served_source"] == kb.SERVED_SOURCE_UNKNOWN
        assert meta["served_verified"] is False
        assert "served_at" in meta
        mirror = meta[kb.SERVED_MODEL_EVIDENCE_KEY]
        assert mirror["source"] == kb.SERVED_SOURCE_UNKNOWN
        assert mirror["entries"] == [dict(kb.SERVED_MODEL_UNKNOWN)]
    finally:
        conn.close()


def test_evidence_survives_a_recorder_quarantine(kanban_home):
    """The host recorder may empty ``models_served``; the durable mirror still answers.

    record-served-engine.py owns the primary column: a value it cannot corroborate from
    agent.log is demoted to ``models_served_claim`` and the column is emptied. The writer's
    mirror is not one of its keys, so the gate must still be able to decide.
    """
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="quarantined", assignee="cc")
        assert kb.claim_task(conn, tid) is not None
        assert kb.request_review(
            conn, tid, summary="please review",
            metadata={"worker_session_id": "sess-cc-13", "models_served": list(EVIDENCE)},
            force=True,
        )
        # What the recorder leaves behind when agent.log cannot corroborate the value.
        conn.execute(
            "UPDATE task_runs SET metadata = ? WHERE task_id = ?",
            (json.dumps({
                "worker_session_id": "sess-cc-13",
                "models_served_claim": list(EVIDENCE),
                "served_source": "unverified:pre-existing",
                "served_verified": False,
                "served_model_evidence": {
                    "source": "agent-loop", "verified": True, "entries": list(EVIDENCE),
                },
            }), tid),
        )
        conn.commit()
        state, entries = kb.served_model_evidence(conn, tid, profile="cc")
        assert state == kb.SERVED_EVIDENCE_RECORDED
        assert entries == EVIDENCE
    finally:
        conn.close()

