"""A workspace file named after a stdlib module killed every worker silently (#SHA-5738).

Measured 2026-12-01 on board ``bank-readiness``: card t_152b1337 lost 2h+ because its workspace
held an ``enum.py``. The worker runs with the workspace as its cwd, so ``sys.path[0]`` is the
workspace, ``socket``'s ``from enum import IntEnum`` bound the workspace file and the interpreter
died with ``AttributeError: module 'enum' has no attribute 'global_enum'`` — before the worker
could write a log line, so the run row stayed ``running`` with a NULL error and the card looked
"silently dead" across three engine pins (runs 13691/13707/13710).

Three defects, one per test group:
  1. no pre-spawn preflight for stdlib shadowing (the card must be quarantined, the file named),
  2. a boot-dead worker left its run row with an empty ``error`` — including the measured
     incident shape, where the card was in ``review`` and not ``running``,
  3. ``release_stale_claims`` swept only ``running`` rows, so an expired ``claim_lock`` on a
     ``review`` row parked the card forever (both lane queries require ``claim_lock IS NULL``) —
     and the lane sweep must release only a DEAD worker's claim, never a live one's.
"""

from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

# The ``board`` fixture swaps ``subprocess.Popen`` for a fake (it collects dispatched argv), but the
# macOS liveness path shells out to ``ps`` to spot zombies, so a live-PID probe needs the real class
# back. Captured here, before any fixture can patch it.
_REAL_POPEN = subprocess.Popen

_ENUM_TRACEBACK = (
    '  File "/opt/python-3.14.9/lib/python3.14/socket.py", line 58, in <module>\n'
    "    from enum import IntEnum, IntFlag\n"
    '  File "<workspace>/enum.py", line 6, in <module>\n'
    "    import json, sqlite3, glob, sys\n"
    "AttributeError: module 'enum' has no attribute 'global_enum'\n"
)

# Measured on the t_0d81662c proof run (2026-12-01): a worker that dies inside the launch window
# leaves far more than _BOOT_FAILURE_ERROR_MAX characters of traceback in its merged log.
_LONG_TRACEBACK = (
    'Traceback (most recent call last):\n'
    '  File "<venv>/lib/python3.14/site-packages/hermes_cli/kanban_worker_client.py", line 41, in <module>\n'
    "    from hermes_cli import kanban_worker_boot\n"
    '  File "<venv>/lib/python3.14/site-packages/hermes_cli/kanban_worker_boot.py", line 63, in <module>\n'
    "    from pm.environments import activate_dependencies\n"
    '  File "<venv>/lib/python3.14/site-packages/pm/environments.py", line 636, in activate_dependencies\n'
    "    environment = payload_venv(project_root)\n"
    '  File "<venv>/lib/python3.14/site-packages/pm/environments.py", line 230, in payload_venv\n'
    "    payload = _payload_manifest(root)\n"
    '  File "<venv>/lib/python3.14/site-packages/pm/environments.py", line 197, in _payload_manifest\n'
    '    manifest = json.loads(path.read_text(encoding="utf-8-sig"))\n'
    "AttributeError: module 'json' has no attribute 'loads'\n"
)


@pytest.fixture
def board(tmp_path, monkeypatch):
    """A board whose workers spawn under a fake Popen; ``spawned`` collects the argv."""
    from hermes_cli import kanban_db as kb, kanban_db_dispatch as dispatch

    root = tmp_path / ".hermes"
    profile = root / "profiles" / "worker"
    profile.mkdir(parents=True)
    (root / "config.yaml").write_text("model:\n  default: launch-model\n", encoding="utf-8")
    (profile / ".env").write_text("", encoding="utf-8")
    (profile / "config.yaml").write_text("model:\n  default: launch-model\n", encoding="utf-8")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("HERMES_HOME", str(root))
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(root))
    monkeypatch.delenv("HERMES_KANBAN_DB", raising=False)
    monkeypatch.delenv("HERMES_KANBAN_TASK", raising=False)
    monkeypatch.setattr(dispatch, "_memory_pressure_level", lambda: "normal")
    monkeypatch.setattr(dispatch, "_restart_safe_worker_argv", lambda task, command: command)
    spawned = []
    monkeypatch.setattr("subprocess.Popen", lambda command, **kw: spawned.append(command) or SimpleNamespace(pid=424242))
    kb.create_board("work")
    return profile, spawned


def _workspace(tmp_path, name, shadow=None):
    """A real ``dir`` workspace; ``shadow`` is a file name to plant in it."""
    path = tmp_path / name
    path.mkdir(parents=True, exist_ok=True)
    if shadow:
        (path / shadow).write_text("import json, sqlite3\n", encoding="utf-8")
    return path


def _spawn(workspace, **task):
    from hermes_cli import kanban_db as kb, kanban_db_dispatch as dispatch
    from hermes_cli.kanban_db_connect import connect_closing

    with connect_closing(board="work") as conn:
        task_id = kb.create_task(
            conn, title="shadow", assignee="worker", board="work",
            workspace_kind="dir", workspace_path=str(workspace), **task,
        )
        result = dispatch.dispatch_once(conn, board="work")
        return task_id, result, kb.get_task(conn, task_id), kb.list_events(conn, task_id), kb.list_runs(conn, task_id)


def test_shadowing_stdlib_modules_names_every_offending_entry(tmp_path):
    from hermes_cli.kanban_worker_preflight import shadowing_stdlib_modules

    clean = _workspace(tmp_path, "clean")
    (clean / "notes.py").write_text("", encoding="utf-8")
    (clean / "_private.py").write_text("", encoding="utf-8")
    (clean / "__init__.py").write_text("", encoding="utf-8")
    assert shadowing_stdlib_modules(clean) == {}
    assert shadowing_stdlib_modules(tmp_path / "missing") == {}

    dirty = _workspace(tmp_path, "dirty")
    for name in ("enum.py", "json.py", "types.py"):
        (dirty / name).write_text("", encoding="utf-8")
    (dirty / "socket").mkdir()
    (dirty / "socket" / "__init__.py").write_text("", encoding="utf-8")
    (dirty / "helper.py").write_text("", encoding="utf-8")
    assert shadowing_stdlib_modules(dirty) == {
        "enum.py": "enum", "json.py": "json", "socket": "socket", "types.py": "types",
    }


def test_a_workspace_shadowing_stdlib_is_quarantined_and_never_spawned(board, tmp_path):
    from hermes_cli import kanban as cli
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect_closing

    _profile, spawned = board
    workspace = _workspace(tmp_path, "shadowed", shadow="enum.py")
    task_id, result, task, events, runs = _spawn(workspace)

    assert spawned == [] and result.spawned == []
    assert result.quarantined and result.quarantined[0][0] == task_id
    assert task.status == "blocked" and task.worker_pid is None
    assert task.block_kind == "needs_input"
    blocked = [e for e in events if e.kind == "blocked"]
    assert blocked and blocked[0].payload["kind"] == "needs_input"
    assert "enum.py" in blocked[0].payload["reason"] and "shadows" in blocked[0].payload["reason"]
    # The retry budget is untouched: a rename heals it, no respawn ever will.
    assert task.consecutive_failures == 0
    assert not any(e.kind == "spawn_failed" for e in events)
    assert len(runs) == 1 and runs[0].outcome != "spawn_failed"
    # Both the card thread and the worker log name the file, so no log dig is needed.
    with connect_closing(board="work") as conn:
        comments = "\n".join(c.body for c in kb.list_comments(conn, task_id))
    assert "enum.py" in comments and "QUARANTINED" in comments
    assert "enum.py" in cli.run_slash(f"--board work log {task_id}")


def test_a_clean_workspace_still_spawns(board, tmp_path):
    _profile, spawned = board
    workspace = _workspace(tmp_path, "clean")
    task_id, result, task, _, _ = _spawn(workspace)

    assert result.quarantined == []
    assert len(spawned) == 1 and result.spawned[0][0] == task_id
    assert task.status == "running" and task.worker_pid == 424242


def _silent_boot_death(board, tmp_path, monkeypatch, log_text=None):
    """Drive a real dispatch to the incident state: worker pid dead, run open, error NULL."""
    from hermes_cli import kanban_db as kb, kanban_db_dispatch as dispatch
    from hermes_cli.kanban_db_connect import connect_closing

    _profile, spawned = board
    workspace = _workspace(tmp_path, "boot-dead")
    monkeypatch.setattr("subprocess.Popen", lambda command, **kw: spawned.append(command) or SimpleNamespace(pid=99999))
    with connect_closing(board="work") as conn:
        task_id = kb.create_task(
            conn, title="boot", assignee="worker", board="work",
            workspace_kind="dir", workspace_path=str(workspace),
        )
        dispatch.dispatch_once(conn, board="work")
        task = kb.get_task(conn, task_id)
        assert task.status == "running" and task.worker_pid == 99999
        # The worker's merged stdout+stderr: the interpreter's own traceback, nothing else.
        path = kb.worker_log_path(task_id, board="work")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(log_text or _ENUM_TRACEBACK, encoding="utf-8")
        runs = kb.list_runs(conn, task_id)
        assert len(runs) == 1 and runs[0].ended_at is None
        # BEFORE the fix this is the whole bug: the card reads ``running``, the pid is dead and
        # the run row says nothing at all. Inside the launch-window grace the crash sweep skips it.
        assert runs[0].error is None and runs[0].outcome is None
        return task_id


def test_a_worker_dying_at_interpreter_start_books_a_boot_failure(board, tmp_path, monkeypatch):
    from hermes_cli import kanban_db as kb, kanban_db_dispatch as dispatch
    from hermes_cli.kanban_db_connect import connect_closing

    task_id = _silent_boot_death(board, tmp_path, monkeypatch)
    with connect_closing(board="work") as conn:
        result = dispatch.dispatch_once(conn, board="work")
        run = kb.list_runs(conn, task_id)[0]
        events = kb.list_events(conn, task_id)

    assert task_id in result.boot_failures
    assert run.error and run.error.startswith("boot failure:")
    assert "global_enum" in run.error and "99999" in run.error
    assert any(e.kind == "boot_failure" and e.payload["stderr_tail"] for e in events)
    assert "boot failure:" in run.error


def test_the_booked_error_still_names_the_exception_when_the_traceback_is_long(
    board, tmp_path, monkeypatch
):
    """The run-row ``error`` is clipped — it must clip boilerplate, never the exception.

    Clipping the composed message from the FRONT preserved only ``  File ...`` noise and dropped
    the ``AttributeError`` that says what happened; measured live on the t_0d81662c proof run.
    """
    from hermes_cli import kanban_db as kb, kanban_db_dispatch as dispatch
    from hermes_cli.kanban_db_connect import connect_closing

    task_id = _silent_boot_death(board, tmp_path, monkeypatch, log_text=_LONG_TRACEBACK)
    with connect_closing(board="work") as conn:
        dispatch.dispatch_once(conn, board="work")
        run = kb.list_runs(conn, task_id)[0]

    assert len(_LONG_TRACEBACK) > dispatch._BOOT_FAILURE_ERROR_MAX
    assert run.error.startswith("boot failure:")
    assert "99999" in run.error, "the structured head (pid) must survive the clip"
    assert "AttributeError: module 'json' has no attribute 'loads'" in run.error
    assert len(run.error) <= dispatch._BOOT_FAILURE_ERROR_MAX


def test_the_reclaim_keeps_the_booked_boot_stderr(board, tmp_path, monkeypatch):
    """Once the grace expires the crash sweep closes the run — the stderr must survive."""
    from hermes_cli import kanban_db as kb, kanban_db_dispatch as dispatch
    from hermes_cli.kanban_db_connect import connect_closing

    task_id = _silent_boot_death(board, tmp_path, monkeypatch)
    monkeypatch.setenv("HERMES_KANBAN_CRASH_GRACE_SECONDS", "0")
    with connect_closing(board="work") as conn:
        dispatch.dispatch_once(conn, board="work")
        run = kb.list_runs(conn, task_id)[0]

    assert run.ended_at is not None and run.outcome == "crashed"
    assert run.error.startswith("boot failure:") and "global_enum" in run.error
    assert "not alive" in run.error or "exited" in run.error


def test_an_expired_review_claim_is_cleared_in_one_tick_and_the_card_dispatches(board, tmp_path):
    """The second half of the incident: t_152b1337 sat in ``review`` for 2h behind a dead claim."""
    import time as _time

    from hermes_cli import kanban_db as kb, kanban_db_dispatch as dispatch
    from hermes_cli.kanban_db_connect import connect_closing

    _profile, _spawned = board
    workspace = _workspace(tmp_path, "clean")
    with connect_closing(board="work") as conn:
        task_id = kb.create_task(
            conn, title="review", assignee="worker", board="work",
            workspace_kind="dir", workspace_path=str(workspace),
        )
        # The exact corrupt state: status ``review``, no worker, a claim lock that outlived it.
        with kb.write_txn(conn):
            conn.execute(
                "UPDATE tasks SET status = 'review', claim_lock = ?, claim_expires = ?, "
                "worker_pid = NULL WHERE id = ?",
                ("scooby.local:80346", int(_time.time()) - 600, task_id),
            )
        # BEFORE: both lane queries require ``claim_lock IS NULL``, so the lane is empty and the
        # card can never dispatch again, while the stale sweep only ever looked at ``running``.
        assert [r["id"] for r in dispatch._lane_rows(conn, "review")] == []

        result = dispatch.dispatch_once(conn, board="work")
        task = kb.get_task(conn, task_id)
        events = kb.list_events(conn, task_id)

    released = [e for e in events if e.kind == "stale_lane_claim_released"]
    assert released and released[0].payload["status"] == "review"
    assert released[0].payload["stale_lock"] == "scooby.local:80346"
    assert result.reclaimed == 1
    # ONE tick: the reclaim phase runs before the lane loop, so the review worker spawns now
    # and the dead lock is replaced by the live claim.
    assert [s[0] for s in result.spawned] == [task_id]
    assert task.claim_lock and task.claim_lock != "scooby.local:80346"
    assert task.claim_expires is not None and task.claim_expires > int(_time.time())


def test_an_expired_review_claim_is_released_only_when_its_worker_is_dead(board, tmp_path, monkeypatch):
    """The sweep above must not orphan a working run: a LIVE worker keeps its lane claim.

    Three ``review`` rows, one ``release_stale_claims`` pass:

      LIVE     — expired claim, ``worker_pid`` is a genuinely live process whose spawn
                 fingerprint matches: the lock is KEPT and the TTL is extended
                 (``claim_extended`` reason ``pid_alive``). Releasing it here is the measured
                 defect (``alive_released = True``) — the run was still in flight, its lock had
                 merely outlived the TTL because a tool-free call emits no heartbeat.
      DEAD     — expired claim, ``worker_pid`` names no process: released in ONE tick, event
                 ``stale_lane_claim_released`` retained, pid/fingerprint nulled.
      RECYCLED — the same live PID with a fingerprint that does not match (post-reboot reuse):
                 still a dead worker, still released.
    """
    import os
    import sys
    import time as _time

    from hermes_cli import kanban_db as kb, kanban_db_dispatch as dispatch
    from hermes_cli.kanban_db_connect import connect_closing

    _profile, _spawned = board
    workspace = _workspace(tmp_path, "clean")

    # A genuine live process, monitored by the same helpers the dispatcher uses.
    monkeypatch.setattr(subprocess, "Popen", _REAL_POPEN)
    child = _REAL_POPEN([sys.executable, "-c", "import time; time.sleep(120)"])
    try:
        live_pid = child.pid
        live_fp = dispatch._process_fingerprint(live_pid)
        assert live_fp
        assert dispatch._worker_alive(live_pid, live_fp) is True   # PROBE SELF-CHECK
        dead_pid = 999999  # no such process on this host
        assert dispatch._worker_alive(dead_pid, None) is False

        host = kb._host_prefix()
        expired = int(_time.time()) - 600

        with connect_closing(board="work") as conn:
            def seed(suffix, pid, fingerprint):
                task_id = kb.create_task(
                    conn, title=f"review {suffix}", assignee="worker", board="work",
                    workspace_kind="dir", workspace_path=str(workspace),
                )
                with kb.write_txn(conn):
                    conn.execute(
                        "UPDATE tasks SET status = 'review', claim_lock = ?, claim_expires = ?, "
                        "worker_pid = ?, worker_started_at = ? WHERE id = ?",
                        (f"{host}{suffix}", expired, pid, fingerprint, task_id),
                    )
                return task_id

            def snapshot(task_id):
                row = conn.execute(
                    "SELECT status, claim_lock, claim_expires, worker_pid, worker_started_at "
                    "FROM tasks WHERE id = ?", (task_id,),
                ).fetchone()
                assert row is not None
                return dict(row)

            t_live = seed("80111", live_pid, live_fp)
            t_dead = seed("80222", dead_pid, None)
            t_recycled = seed("80333", live_pid, "1")

            released_count = kb.release_stale_claims(conn)
            rows = {t: snapshot(t) for t in (t_live, t_dead, t_recycled)}
            events = {t: kb.list_events(conn, t) for t in (t_live, t_dead, t_recycled)}

        # LIVE arm: the claim survives, extended, reason ``pid_alive``
        assert rows[t_live]["claim_lock"] == f"{host}80111"
        assert rows[t_live]["claim_expires"] is not None
        assert rows[t_live]["claim_expires"] > expired
        assert rows[t_live]["worker_pid"] == live_pid
        assert [e for e in events[t_live] if e.kind == "stale_lane_claim_released"] == []
        extended = [e for e in events[t_live] if e.kind == "claim_extended"]
        assert extended and extended[-1].payload["reason"] == "pid_alive"
        assert extended[-1].payload["worker_pid"] == live_pid
        assert extended[-1].payload["status"] == "review"

        # DEAD arm: released in ONE tick, fingerprint nulled with the pid
        assert released_count == 2
        assert rows[t_dead]["claim_lock"] is None
        assert rows[t_dead]["claim_expires"] is None
        assert rows[t_dead]["worker_pid"] is None
        assert rows[t_dead]["worker_started_at"] is None
        released = [e for e in events[t_dead] if e.kind == "stale_lane_claim_released"]
        assert released and released[-1].payload["status"] == "review"
        assert released[-1].payload["worker_pid"] == dead_pid

        # RECYCLED arm: a live PID with a foreign fingerprint is a dead worker
        assert rows[t_recycled]["claim_lock"] is None
        assert rows[t_recycled]["worker_pid"] is None
        assert [e for e in events[t_recycled] if e.kind == "stale_lane_claim_released"]
    finally:
        child.terminate()
        child.wait(timeout=10)


def test_a_review_row_left_by_a_boot_dead_worker_is_booked_not_silent(board, tmp_path, monkeypatch):
    """The measured incident shape: the card was in ``review``, not ``running``.

    ``detect_crashed_workers`` and the original ``book_boot_failures`` both filtered
    ``status = 'running'``, so a boot-dead worker whose card had already been handed to (or
    left in) the review lane kept an open run with a NULL error for 2h+ (t_152b1337, runs
    13691/13707/13710). Booking must reach that row, and age must not silence it: nothing else
    closes a non-running row's run.
    """
    import time as _time

    from hermes_cli import kanban_db as kb, kanban_db_dispatch as dispatch
    from hermes_cli.kanban_db_connect import connect_closing

    _profile, spawned = board
    workspace = _workspace(tmp_path, "review-boot")
    monkeypatch.setattr(
        "subprocess.Popen",
        lambda command, **kw: spawned.append(command) or SimpleNamespace(pid=99999),
    )
    now = int(_time.time())
    with connect_closing(board="work") as conn:
        task_id = kb.create_task(
            conn, title="review boot", assignee="worker", board="work",
            workspace_kind="dir", workspace_path=str(workspace),
        )
        dispatch.dispatch_once(conn, board="work")
        assert kb.get_task(conn, task_id).status == "running"
        path = kb.worker_log_path(task_id, board="work")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_ENUM_TRACEBACK, encoding="utf-8")
        # The incident state: the card sits in ``review`` behind an expired claim, its run
        # started two hours ago and is still open and silent.
        with kb.write_txn(conn):
            conn.execute(
                "UPDATE task_runs SET started_at = ? WHERE task_id = ?", (now - 7200, task_id),
            )
            conn.execute(
                "UPDATE tasks SET status = 'review', claim_expires = ? WHERE id = ?",
                (now - 600, task_id),
            )
        run_id = kb.list_runs(conn, task_id)[0].id
        before = conn.execute(
            "SELECT ended_at, error, outcome FROM task_runs WHERE id = ?", (run_id,),
        ).fetchone()
        assert before["ended_at"] is None and before["error"] is None and before["outcome"] is None

        result = dispatch.dispatch_once(conn, board="work")
        booked = conn.execute(
            "SELECT ended_at, error FROM task_runs WHERE id = ?", (run_id,),
        ).fetchone()
        events = kb.list_events(conn, task_id)
        final_status = kb.get_task(conn, task_id).status

    assert task_id in result.boot_failures
    assert booked["error"] and booked["error"].startswith("boot failure:")
    assert "99999" in booked["error"] and "global_enum" in booked["error"]
    assert "review" in booked["error"]
    boot_events = [e for e in events if e.kind == "boot_failure"]
    assert boot_events and boot_events[-1].payload["status"] == "review"
    assert boot_events[-1].payload["stderr_tail"]
    # The card itself is still handed back to the lane: booking is evidence, not a new block.
    assert final_status in ("review", "running")


def test_a_lane_claim_is_not_released_beside_a_live_bound_interpreter(board, tmp_path, monkeypatch):
    """AR finding 1 (HIGH): the release must judge EVERY pid the run recorded.

    ``tasks.worker_pid`` is the dispatcher's spawned submitter; a managed/owner attempt records
    the interpreter that is actually executing the turn in its ``worker_bound`` event. The
    submitter can be dead while that interpreter lives, so a gate that reads only
    ``tasks.worker_pid`` calls a live attempt dead and lets the lane dispatch a second worker
    beside it. Expired ``review`` claim + dead submitter + LIVE bound interpreter ⇒ keep.
    """
    import os
    import time as _time

    from hermes_cli import kanban_db as kb, kanban_db_dispatch as dispatch
    from hermes_cli.kanban_db_connect import connect_closing

    _profile, _spawned = board
    now = int(_time.time())
    expired = now - 600
    workspace = _workspace(tmp_path, "bound-live")
    with connect_closing(board="work") as conn:
        task_id = kb.create_task(
            conn, title="bound live", assignee="worker", board="work",
            workspace_kind="dir", workspace_path=str(workspace),
        )
        dispatch.dispatch_once(conn, board="work")
        run_id = kb.list_runs(conn, task_id)[0].id
        # The liveness probe shells out to ``ps``; give it the real Popen back (the fake one only
        # exists to keep the SPAWN from launching anything).
        monkeypatch.setattr(subprocess, "Popen", _REAL_POPEN)
        live_pid = os.getpid()
        live_fp = dispatch._process_fingerprint(live_pid)
        assert live_fp and dispatch._worker_alive(live_pid, live_fp) is True  # PROBE SELF-CHECK
        lock = f"{kb._host_prefix()}70001"
        with kb.write_txn(conn):
            kb._append_event(
                conn, task_id, "worker_bound",
                {"pid": live_pid, "started_at": live_fp, "claim_lock": lock}, run_id=run_id,
            )
            # The recorded state: the submitter is gone, the claim outlived its TTL, the
            # interpreter that is really running the turn is recorded only in worker_bound.
            conn.execute(
                "UPDATE tasks SET status = 'review', claim_lock = ?, claim_expires = ?, "
                "worker_pid = 99999, worker_started_at = NULL WHERE id = ?",
                (lock, expired, task_id),
            )
        released = kb.release_stale_claims(conn)
        row = conn.execute(
            "SELECT status, claim_lock, worker_pid FROM tasks WHERE id = ?", (task_id,)
        ).fetchone()
        events = kb.list_events(conn, task_id)

    assert released == 0
    assert row["claim_lock"] == lock
    assert [e for e in events if e.kind == "stale_lane_claim_released"] == []
    extended = [e for e in events if e.kind == "claim_extended"]
    assert extended and extended[-1].payload["reason"] == "pid_alive"
    assert extended[-1].payload["worker_pid"] == live_pid


def test_a_lane_claim_is_held_while_the_owner_recovery_fence_holds(board, tmp_path):
    """AR finding 1 (HIGH): the review/ready branch must honour ``owner_reclaim_blocked``.

    The running lane already refused to reclaim while an unresolved owner admission may still
    be executing the attempt; the lane branch skipped that check entirely, so the same fence
    state released a ``review`` claim and made the card dispatchable beside a live attempt.
    """
    import time

    from hermes_cli import kanban_db as kb, kanban_db_dispatch as dispatch
    from hermes_cli.kanban_db_connect import connect_closing
    from hermes_cli.kanban_owner_recovery import owner_reclaim_blocked

    _profile, _spawned = board
    now = int(time.time())
    expired = now - 600
    workspace = _workspace(tmp_path, "fenced")
    with connect_closing(board="work") as conn:
        task_id = kb.create_task(
            conn, title="fenced", assignee="worker", board="work",
            workspace_kind="dir", workspace_path=str(workspace),
        )
        dispatch.dispatch_once(conn, board="work")
        run_id = kb.list_runs(conn, task_id)[0].id
        lock = f"{kb._host_prefix()}70002"
        with kb.write_txn(conn):
            # An owner ledger that cannot be read: the pause holds (evidence is never proof
            # that the attempt ended), and its own pids are dead with an expired claim.
            kb._append_event(
                conn, task_id, "owner_admitted",
                {"db": str(tmp_path / "absent.db"), "session_id": 1, "request_id": 1},
                run_id=run_id,
            )
            conn.execute(
                "UPDATE tasks SET status = 'review', claim_lock = ?, claim_expires = ?, "
                "worker_pid = 99999, worker_started_at = NULL WHERE id = ?",
                (lock, expired, task_id),
            )
        assert owner_reclaim_blocked(conn, task_id) is True  # PROBE SELF-CHECK
        released = kb.release_stale_claims(conn)
        row = conn.execute(
            "SELECT status, claim_lock FROM tasks WHERE id = ?", (task_id,)
        ).fetchone()
        events = kb.list_events(conn, task_id)

    assert released == 0
    assert row["claim_lock"] == lock
    assert [e for e in events if e.kind == "stale_lane_claim_released"] == []


def test_a_leaked_open_run_is_closed_when_the_review_lane_claims_the_card(board, tmp_path):
    """AR finding 4 (LOW): a booked boot failure must not leave the run terminal-less forever.

    ``book_boot_failures`` writes the stderr into ``task_runs.error`` and leaves the row open by
    design, but a ``review`` row's run is closed by NO sweep once the card leaves ``running``:
    the next claim opened a second run and the first stayed open forever (``OPEN runs: 2``).
    ``claim_review_task`` must close it the way ``claim_task`` already does.
    """
    from hermes_cli import kanban_db as kb, kanban_db_dispatch as dispatch
    from hermes_cli.kanban_db_connect import connect_closing

    _profile, _spawned = board
    workspace = _workspace(tmp_path, "leaked-run")
    with connect_closing(board="work") as conn:
        task_id = kb.create_task(
            conn, title="leaked run", assignee="worker", board="work",
            workspace_kind="dir", workspace_path=str(workspace),
        )
        dispatch.dispatch_once(conn, board="work")
        first = kb.list_runs(conn, task_id)[0]
        with kb.write_txn(conn):
            conn.execute(
                "UPDATE task_runs SET error = 'boot failure: worker pid 99999 died 0s after start' "
                "WHERE id = ?", (first.id,),
            )
            conn.execute(
                "UPDATE tasks SET status = 'review', claim_lock = NULL, claim_expires = NULL, "
                "worker_pid = NULL, worker_started_at = NULL WHERE id = ?", (task_id,),
            )
        assert kb.claim_review_task(conn, task_id) is not None
        closed = conn.execute(
            "SELECT ended_at, outcome, error FROM task_runs WHERE id = ?", (first.id,)
        ).fetchone()
        runs = kb.list_runs(conn, task_id)
        current = conn.execute(
            "SELECT current_run_id FROM tasks WHERE id = ?", (task_id,)
        ).fetchone()[0]

    assert closed["ended_at"] is not None
    assert closed["outcome"] == "reclaimed"
    # The evidence survives the close: this is why the row was kept open in the first place.
    assert closed["error"].startswith("boot failure:")
    assert current != first.id
    assert [r for r in runs if r.ended_at is None] and len([r for r in runs if r.ended_at is None]) == 1
