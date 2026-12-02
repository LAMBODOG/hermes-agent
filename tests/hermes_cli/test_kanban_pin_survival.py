"""Pin survival across status transitions, and an authoritative pin event.

Measured defect (board bank-readiness, t_cbd5e69e, 2026-11-26): a pin set to
syn:large:text / custom:synthetic was found, one dispatch later, serving
deepseek/deepseek-v4.1-flash-1017 (nous). The event log shows the pin was
cleared (model_override_set {model: null, provider: null}) and then rewritten,
and neither event carried ``previous`` or ``source``. A reviewer reading the
log could not tell a transition clear from a deliberate re-pin, and the
dispatcher served whatever the column currently held.

What these tests are, precisely:

* ``test_override_event_carries_previous_and_source`` and
  ``test_clear_without_event_is_impossible`` prove NEW kernel behaviour: on the
  base commit the payload carried only {model, provider} and an event-free pin
  clear committed (red before the fix, green after).
* ``test_pin_survives_...`` and ``test_cbd5e69e_replay_...`` hold on the base
  commit too — they are REGRESSION GUARDS. The measured claim (independently
  reproduced by AR on base code) is that no status transition ever touched the
  pin columns; the incident's writes were explicit ``model_override_set``
  writes that named no ``previous``/``source``. These two keep it that way and
  fail loudly if a future transition starts clearing the pin.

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


PIN = ("syn:large:text", "custom:synthetic")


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


def _events(conn, tid, kind=None):
    rows = conn.execute(
        "SELECT kind, payload FROM task_events WHERE task_id = ? ORDER BY id", (tid,),
    ).fetchall()
    out = [(r["kind"], json.loads(r["payload"]) if r["payload"] else None) for r in rows]
    return [e for e in out if e[0] == kind] if kind else out


def _pin(conn, tid):
    row = conn.execute(
        "SELECT model_override, provider_override FROM tasks WHERE id = ?", (tid,),
    ).fetchone()
    return row["model_override"], row["provider_override"]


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


def test_pin_survives_unblock_reclaim_review_reassign(kanban_home, monkeypatch):
    """set-model X, then the four transitions the card names. The stored pin
    and the value the dispatcher would spawn with stay byte-identical to X."""
    import secrets
    import signal
    import time

    with kbc.connect() as conn:
        tid = _task(conn, kanban_home, "pinned review", "worker")
        assert kb.set_model_override(conn, tid, *PIN, source="operator")
        assert _pin(conn, tid) == PIN

        kb.claim_task(conn, tid)
        assert kb.block_task(conn, tid, reason="park", kind="needs_input")
        assert kb.unblock_task(conn, tid)
        assert _pin(conn, tid) == PIN, "unblock cleared the pin"

        # Dispatcher clause, first transition: a fresh claim after unblock
        # spawns with exactly the pinned identity.
        assert kb.claim_task(conn, tid)
        policy = _dispatch_policy(kanban_home.home, conn, tid)
        assert (policy.model, policy.provider) == PIN

        # Reclaim a live claim. The pin must still be X afterwards.
        lock = f"{kb._claimer_id().split(':', 1)[0]}:{secrets.token_hex(4)}"
        future = int(time.time()) + 3600
        state = {"alive": True}
        monkeypatch.setattr(kb, "_pid_alive", lambda _pid: state["alive"])

        def _signal(_pid, sig):
            if sig == signal.SIGTERM:
                state["alive"] = False

        conn.execute(
            "UPDATE tasks SET status='running', claim_lock=?, claim_expires=?, worker_pid=? WHERE id=?",
            (lock, future, 4242, tid),
        )
        conn.execute(
            "INSERT INTO task_runs (task_id, status, claim_lock, claim_expires, worker_pid, started_at) "
            "VALUES (?, 'running', ?, ?, ?, ?)",
            (tid, lock, future, 4242, int(time.time())),
        )
        run_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.execute("UPDATE tasks SET current_run_id=? WHERE id=?", (run_id, tid))
        conn.commit()
        assert kb.reclaim_task(conn, tid, reason="stale", signal_fn=_signal)
        assert _pin(conn, tid) == PIN, "reclaim cleared the pin"

        assert kb.claim_task(conn, tid)
        policy = _dispatch_policy(kanban_home.home, conn, tid)
        assert (policy.model, policy.provider) == PIN

        task = kb.get_task(conn, tid)
        assert task is not None
        run_id = task.current_run_id
        assert kb.request_review(conn, tid, summary="done", reviewer="reviewer", expected_run_id=run_id)
        assert _pin(conn, tid) == PIN, "request_review cleared the pin"

        assert kb.assign_task(conn, tid, "other")
        assert _pin(conn, tid) == PIN, "reassign cleared the pin"
        task = kb.get_task(conn, tid)
        assert task is not None
        assert (task.model_override, task.provider_override) == PIN


def test_override_event_carries_previous_and_source(kanban_home):
    """A pin change is only authoritative when the event names what it replaced
    and who wrote it. A payload of {model, provider} alone is the defect: the
    t_cbd5e69e clear and the deepseek rewrite were indistinguishable."""
    with kbc.connect() as conn:
        tid = _task(conn, kanban_home, "t", "worker")
        kb.set_model_override(conn, tid, *PIN, source="orchestrator")
        kb.set_model_override(conn, tid, "deepseek/deepseek-v4.1-flash-1017", "nous", source="review-trap-guard")
        events = _events(conn, tid, "model_override_set")
        assert len(events) == 2
        first, second = events[0][1], events[1][1]
        assert first["previous"] == {"model": None, "provider": None}
        assert first["source"] == "orchestrator"
        assert first["model"] == PIN[0] and first["provider"] == PIN[1]
        assert second["previous"] == {"model": PIN[0], "provider": PIN[1]}
        assert second["source"] == "review-trap-guard"
        for ev in (first, second):
            assert "previous" in ev and "source" in ev, ev


def test_clear_without_event_is_impossible(kanban_home):
    """Criterion 3: a transition that clears the pin must emit the event AND
    re-assert the pin in the same transaction. A cleared pin with no event is
    the bug, so the kernel refuses to commit that state."""
    with kbc.connect() as conn:
        tid = _task(conn, kanban_home, "t", "worker")
        kb.set_model_override(conn, tid, *PIN, source="operator")
        before = len(_events(conn, tid, "model_override_set"))
        with pytest.raises(kb.PinEventRequired):
            with kbc.write_txn(conn):
                conn.execute(
                    "UPDATE tasks SET model_override = NULL, provider_override = NULL WHERE id = ?",
                    (tid,),
                )
        # The refused clear did not land, and no extra event was committed.
        assert _pin(conn, tid) == PIN
        assert len(_events(conn, tid, "model_override_set")) == before


def test_event_without_previous_is_refused(kanban_home):
    """A writer that touches the pin and logs a bare {model, provider} event —
    the exact payload shape of events 256679 / 257107 — must not commit."""
    with kbc.connect() as conn:
        tid = _task(conn, kanban_home, "t", "worker")
        kb.set_model_override(conn, tid, *PIN, source="operator")
        with pytest.raises(kb.PinEventRequired, match="previous/source"):
            with kbc.write_txn(conn):
                conn.execute(
                    "UPDATE tasks SET model_override = ?, provider_override = ? WHERE id = ?",
                    ("deepseek/deepseek-v4.1-flash-1017", "nous", tid),
                )
                kb._append_event(
                    conn, tid, "model_override_set",
                    {"model": "deepseek/deepseek-v4.1-flash-1017", "provider": "nous"},
                )
        assert _pin(conn, tid) == PIN


def test_create_with_pin_is_not_a_rewrite(kanban_home):
    """create_task(model_override=...) writes its pin in the INSERT and logs a
    `created` event. A pin that arrives with a new row is not a silent rewrite,
    so the guard must let it commit (regression: an eager snapshot that only
    holds pinned rows cannot tell "new row" from "unpinned row just pinned")."""
    with kbc.connect() as conn:
        tid = kb.create_task(
            conn, title="t", assignee="worker",
            model_override=PIN[0], provider_override=PIN[1],
        )
        assert _pin(conn, tid) == PIN


def test_cbd5e69e_replay_dispatches_the_pinned_model(kanban_home):
    """Replay of t_cbd5e69e: pin syn:large:text, unblock, then the value the
    dispatcher would spawn with is still the pinned model — not the builder
    family a later writer substituted."""
    with kbc.connect() as conn:
        tid = _task(conn, kanban_home, "t_cbd5e69e replay", "cc")
        kb.set_model_override(conn, tid, *PIN, source="operator")
        kb.claim_task(conn, tid)
        assert kb.block_task(conn, tid, reason="park", kind="needs_input")
        assert kb.unblock_task(conn, tid)
        # A writer that wants a different model must say so. The dispatcher
        # still reads the pin, which the unblock did not touch.
        assert kb.claim_task(conn, tid)
        policy = _dispatch_policy(kanban_home.home, conn, tid)
        assert policy.model == "syn:large:text"
        assert policy.provider == "custom:synthetic"
        assert policy.model != "deepseek/deepseek-v4.1-flash-1017"
