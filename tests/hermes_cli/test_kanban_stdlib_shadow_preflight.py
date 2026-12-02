"""A workspace file named after a stdlib module killed every worker silently (#SHA-5738).

Measured 2026-12-01 on board ``bank-readiness``: card t_152b1337 lost 2h+ because its workspace
held an ``enum.py``. The worker runs with the workspace as its cwd, so ``sys.path[0]`` is the
workspace, ``socket``'s ``from enum import IntEnum`` bound the workspace file and the interpreter
died with ``AttributeError: module 'enum' has no attribute 'global_enum'`` — before the worker
could write a log line, so the run row stayed ``running`` with a NULL error and the card looked
"silently dead" across three engine pins (runs 13691/13707/13710).

Three defects, one per test group:
  1. no pre-spawn preflight for stdlib shadowing (the card must be quarantined, the file named),
  2. a boot-dead worker left its run row with an empty ``error``,
  3. ``release_stale_claims`` swept only ``running`` rows, so an expired ``claim_lock`` on a
     ``review`` row parked the card forever (both lane queries require ``claim_lock IS NULL``).
"""

from pathlib import Path
from types import SimpleNamespace

import pytest

_ENUM_TRACEBACK = (
    '  File "/opt/python-3.14.9/lib/python3.14/socket.py", line 58, in <module>\n'
    "    from enum import IntEnum, IntFlag\n"
    '  File "<workspace>/enum.py", line 6, in <module>\n'
    "    import json, sqlite3, glob, sys\n"
    "AttributeError: module 'enum' has no attribute 'global_enum'\n"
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


def _silent_boot_death(board, tmp_path, monkeypatch):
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
        path.write_text(_ENUM_TRACEBACK, encoding="utf-8")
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
