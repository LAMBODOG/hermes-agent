"""SHA-5771: the worker's own terminal tool stamps ``models_served`` on the run.

The agent loop records what answered each API call in a per-session ledger
(``agent.served_model``). The terminal Kanban tool holds the session id and the run id,
so it is the only place that can attach that evidence to ``task_runs.metadata`` -- the
field ``review_independence`` and ``review-pin-guard`` read to prove builder/reviewer
family separation.

Two properties are pinned here:

1. The stamp carries the ledger's real entries, keyed by the session the dispatcher
   exported as ``HERMES_SESSION_ID``.
2. A ``models_served`` value supplied IN THE TOOL CALL is discarded. A run cannot attest
   its own served engine any more than it can attest its own role (SHA-5761), or review
   independence is whatever the reviewer types.
"""

from __future__ import annotations

import json

import pytest

from agent import served_model as sm


@pytest.fixture
def worker_env(monkeypatch, tmp_path):
    """A dispatcher-owned worker: isolated home, one claimed task, its run id pinned."""
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_PROFILE", "test-worker")
    monkeypatch.delenv("HERMES_SESSION_ID", raising=False)
    from pathlib import Path as _Path
    monkeypatch.setattr(_Path, "home", lambda: tmp_path)

    from hermes_cli import kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc

    kb._INITIALIZED_PATHS.clear()
    kb.init_db()
    conn = kbc.connect()
    try:
        requested = kb.create_task(conn, title="stamp the served model", assignee="cc")
        kb.claim_task(conn, requested)
        run_id = kb._current_run_id(conn, requested)
        review = kb.create_task(conn, title="review the served model", assignee="redcell")
        kb.claim_task(conn, review)
        kb.request_review(conn, review, summary="ready", force=True)
        kb.claim_review_task(conn, review)
        review_run_id = kb._current_run_id(conn, review)
    finally:
        conn.close()
    monkeypatch.setenv("HERMES_SESSION_ID", "sess-sha-5771")
    monkeypatch.setenv("HERMES_KANBAN_TASK", requested)
    monkeypatch.setenv("HERMES_KANBAN_RUN_ID", str(run_id))
    sm._reset_ledger_for_tests()
    return {"task": requested, "run_id": run_id, "review": review, "review_run_id": review_run_id}


def _run_metadata(task_id: str, run_id: int) -> dict:
    from hermes_cli import kanban_db_connect as kbc

    conn = kbc.connect()
    try:
        row = conn.execute(
            "SELECT metadata FROM task_runs WHERE task_id = ? AND id = ?", (task_id, run_id)
        ).fetchone()
    finally:
        conn.close()
    return json.loads(row["metadata"]) if row and row["metadata"] else {}


def test_complete_stamps_the_ledger(worker_env):
    sm.record_served_model(
        "sess-sha-5771", model="deepseek/deepseek-v4.1-flash", provider="nous",
        requested_model="deepseek/deepseek-v4.1-flash",
    )
    from tools import kanban_tools as kt

    kt._handle_complete({"summary": "built it"})

    meta = _run_metadata(worker_env["task"], worker_env["run_id"])
    assert meta["worker_session_id"] == "sess-sha-5771"
    entries = meta["models_served"]
    assert len(entries) == 1
    assert entries[0]["model"] == "deepseek/deepseek-v4.1-flash"
    assert entries[0]["provider"] == "nous"
    assert entries[0]["source"] == "api-call"


def test_complete_discards_a_caller_supplied_models_served(worker_env):
    sm.record_served_model("sess-sha-5771", model="grok-4.7", provider="xai-oauth")
    from tools import kanban_tools as kt

    forged = [{"model": "claude-sonnet-5-5", "provider": "anthropic", "source": "api-call"}]
    kt._handle_complete({"summary": "built it", "metadata": {"models_served": forged}})

    meta = _run_metadata(worker_env["task"], worker_env["run_id"])
    assert [e["model"] for e in meta["models_served"]] == ["grok-4.7"]


def test_complete_without_a_ledger_marks_the_run_unknown(worker_env):
    from tools import kanban_tools as kt

    kt._handle_complete({"summary": "built it"})

    meta = _run_metadata(worker_env["task"], worker_env["run_id"])
    assert meta["worker_session_id"] == "sess-sha-5771"
    assert meta["models_served"] == [{"model": "unknown", "provider": "unknown", "evidence": "missing"}]


def test_request_changes_stamps_the_reviewer_run(worker_env, monkeypatch):
    """The verdict run that refuses work is attributable too."""
    sm.record_served_model("sess-redcell", model="grok-4.7", provider="xai-oauth")
    monkeypatch.setenv("HERMES_SESSION_ID", "sess-redcell")
    monkeypatch.setenv("HERMES_KANBAN_TASK", worker_env["review"])
    monkeypatch.setenv("HERMES_KANBAN_RUN_ID", str(worker_env["review_run_id"]))
    from tools import kanban_tools as kt

    kt._handle_request_changes({"reason": "missing tests"})

    meta = _run_metadata(worker_env["review"], worker_env["review_run_id"])
    assert meta["worker_session_id"] == "sess-redcell"
    assert [e["model"] for e in meta["models_served"]] == ["grok-4.7"]


def test_complete_discards_caller_supplied_family_and_provenance(worker_env):
    """``served_families`` is the sibling of ``models_served``: both belong to the writer.

    review-pin-guard.run_families() reads ``served_families`` as an authoritative family list,
    so before this strip a reviewer could forge independence with one key while
    ``models_served`` was protected (SHA-5771 AR finding 5). Provenance is writer-owned for the
    same reason: a caller-written ``served_source`` makes the host recorder treat a claim as
    its own earlier output.
    """
    sm.record_served_model("sess-sha-5771", model="deepseek/deepseek-v4.1-flash",
                           provider="nous", source="response-model")
    from tools import kanban_tools as kt

    kt._handle_complete({
        "summary": "built it",
        "metadata": {
            "served_families": ["anthropic"],
            "served_families_claim": ["anthropic"],
            "served_source": "agent.log:forged",
            "served_verified": True,
            "served_at": 1,
            "served_model_evidence": {"source": "agent-loop", "entries": [
                {"model": "claude-sonnet-5-5", "provider": "anthropic"}]},
            "models_served_claim": [{"model": "claude-sonnet-5-5"}],
        },
    })

    meta = _run_metadata(worker_env["task"], worker_env["run_id"])
    for key in ("served_families", "served_families_claim", "models_served_claim",
                "session_id_claim"):
        assert key not in meta, key
    assert meta["served_source"] == "agent-loop"
    assert meta["served_verified"] is True
    assert meta["served_at"] != 1
    assert [e["model"] for e in meta["models_served"]] == ["deepseek/deepseek-v4.1-flash"]
    assert meta["served_model_evidence"]["source"] == "agent-loop"
    assert [e["model"] for e in meta["served_model_evidence"]["entries"]] == [
        "deepseek/deepseek-v4.1-flash"]


def test_stamp_carries_provenance_and_a_durable_mirror(worker_env):
    """The record must say WHO wrote it, and survive the host recorder's pass.

    record-served-engine.py quarantines any ``models_served`` it cannot corroborate from
    agent.log: the primary column is emptied and the value demoted to ``models_served_claim``.
    The mirror under ``served_model_evidence`` is not one of the recorder's keys, so the
    machine record survives it (SHA-5771 AR finding 4).
    """
    sm.record_served_model("sess-sha-5771", model="deepseek/deepseek-v4.1-flash",
                           provider="nous", requested_model="deepseek-v4.1-flash",
                           source="served-header")
    from tools import kanban_tools as kt

    kt._handle_complete({"summary": "built it"})

    meta = _run_metadata(worker_env["task"], worker_env["run_id"])
    assert meta["served_source"] == "agent-loop"
    assert meta["served_verified"] is True
    assert isinstance(meta["served_at"], int)
    mirror = meta["served_model_evidence"]
    assert mirror["source"] == "agent-loop"
    assert mirror["verified"] is True
    assert mirror["session_id"] == "sess-sha-5771"
    assert mirror["entries"] == meta["models_served"]


def test_stamp_is_unverified_when_the_vendor_named_nothing(worker_env):
    """A response whose upstream named nothing is evidence of a gap, not a verified model."""
    sm.record_served_model("sess-sha-5771", model="unknown", provider="unknown",
                           requested_model="deepseek-v4.1-flash", source="unobserved")
    from tools import kanban_tools as kt

    kt._handle_complete({"summary": "built it"})

    meta = _run_metadata(worker_env["task"], worker_env["run_id"])
    assert meta["served_source"] == "agent-loop"
    assert meta["served_verified"] is False
    assert meta["served_model_evidence"]["verified"] is False
