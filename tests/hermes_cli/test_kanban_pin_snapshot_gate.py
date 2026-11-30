"""The pin guard's snapshot is gated on pin-touching statements, not taken eagerly.

Measured (board ``bank-readiness``, 2026-11-26): 5,968 tasks, 258,244 events and
**4,166 pinned rows**, so ``_pinned_rows`` cost a median 7.2 ms *inside*
``BEGIN IMMEDIATE`` — every claim CAS, status flip and comment insert held the
board's global write lock for a scan it could not use.  Narrowing the query
cannot help (two thirds of the board is pinned); the scan has to be skipped.

``write_txn`` now installs a SQLite trace callback and takes the snapshot at the
first statement that names ``model_override`` / ``provider_override`` — the only
way a statement can move or read a pin — and never at all for a transaction that
does not name them.  The callback fires *before* the statement executes, so the
snapshot it takes is still the pre-write state.

What these tests are, precisely:

* ``test_non_pin_write_txn_never_scans_the_tasks_table`` and
  ``test_pin_write_takes_the_snapshot_before_the_write`` prove NEW behaviour.
  The first traces the WHOLE transaction (BEGIN → COMMIT, installed by wrapping
  the installer), so an eager BEGIN snapshot cannot hide outside the probe: with
  the pre-change code that trace contains a ``FROM tasks`` scan and the test
  fails.
* ``test_pin_clear_through_a_cursor_is_still_refused``,
  ``test_pin_clear_through_executemany_is_still_refused`` and
  ``test_connection_without_trace_hook_falls_back_to_the_eager_snapshot`` are
  invariants: they hold before and after, and they exist because gating a
  correctness guard is only safe if the gate cannot be blinded.  They must never
  be weakened.
* ``test_gate_callback_is_removed_after_the_transaction`` proves the hook is not
  left installed on the shared connection (a left-behind callback would silently
  eat a later perf-guard probe's statements).
"""

from __future__ import annotations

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


def _task(conn, ns, title, assignee="worker"):
    return kb.create_task(
        conn, title=title, assignee=assignee,
        workspace_kind="dir", workspace_path=str(ns.ws),
    )


def _pin(conn, tid):
    row = conn.execute(
        "SELECT model_override, provider_override FROM tasks WHERE id = ?", (tid,),
    ).fetchone()
    return row["model_override"], row["provider_override"]


def whole_txn_probe(monkeypatch):
    """Trace every statement a ``write_txn`` issues, from BEGIN to COMMIT.

    ``sqlite3`` allows one trace callback per connection, so a probe installed
    inside the transaction body would miss everything before it — including the
    eager BEGIN snapshot this change removes.  Wrapping the installer instead
    chains our recorder in front of the gate for the whole transaction, so the
    measurement covers exactly what the old code did wrong.
    """
    seen: list[str] = []
    real = kbc._install_pin_gate

    def install(conn):
        gate = real(conn)
        if gate is not None:
            def _trace(sql: str) -> None:
                seen.append(sql)
                gate(sql)

            conn.set_trace_callback(_trace)
        return gate

    monkeypatch.setattr(kbc, "_install_pin_gate", install)
    return seen


def test_non_pin_write_txn_never_scans_the_tasks_table(kanban_home, monkeypatch):
    """A write that cannot touch a pin executes ZERO ``... FROM tasks`` statements.

    Non-vacuous by construction: the board carries a pinned row (so an eager
    snapshot would scan), the trace spans BEGIN → COMMIT, and the transaction
    really writes.
    """
    seen = whole_txn_probe(monkeypatch)
    with kbc.connect() as conn:
        pinned = _task(conn, kanban_home, "pinned")
        assert kb.set_model_override(conn, pinned, *PIN, source="operator")
        tid = _task(conn, kanban_home, "plain")
        seen.clear()

        with kbc.write_txn(conn) as c:
            gate = kb.active_pin_gate()
            assert gate is not None, "write_txn installed no pin gate"
            assert not gate.fired, "the pin snapshot was taken eagerly at BEGIN"
            c.execute("UPDATE tasks SET priority = 7 WHERE id = ?", (tid,))
            assert not gate.fired, "a non-pin statement fired the gate"
            kb._append_event(c, tid, "commented", {"author": "probe"})

        assert seen, "the probe captured no statements: the measurement is vacuous"
        scans = [s for s in seen if "from tasks" in s.lower()]
        assert scans == [], f"a non-pin write transaction scanned the tasks table: {scans}"
        # The transaction really did write, and the pin guard had nothing to check.
        assert conn.execute("SELECT priority FROM tasks WHERE id = ?", (tid,)).fetchone()[0] == 7
        assert _pin(conn, pinned) == PIN


def test_pin_write_takes_the_snapshot_before_the_write(kanban_home, monkeypatch):
    """A pin write DOES pay for the snapshot, and at pre-write state.

    The refusal is the pin guard working.  The assertion of interest is
    ``gate.pins`` holding the OLD pin at the moment the write was traced.
    """
    seen = whole_txn_probe(monkeypatch)
    snapshot_at_fire = {}

    with kbc.connect() as conn:
        tid = _task(conn, kanban_home, "pinned")
        assert kb.set_model_override(conn, tid, *PIN, source="operator")
        seen.clear()

        with pytest.raises(kb.PinEventRequired):
            with kbc.write_txn(conn) as c:
                gate = kb.active_pin_gate()
                assert not gate.fired
                c.execute(
                    "UPDATE tasks SET model_override = NULL, provider_override = NULL WHERE id = ?",
                    (tid,),
                )
                snapshot_at_fire["pins"] = gate.snapshot()

        # Pre-write state, not post-write: the snapshot is taken as the pin
        # statement is traced, before it executes.
        assert snapshot_at_fire["pins"] == {tid: PIN}
        assert any("from tasks" in s.lower() for s in seen), "a pin write still has to scan"
        assert _pin(conn, tid) == PIN, "the refused clear left the pin changed"


def test_pin_clear_through_a_cursor_is_still_refused(kanban_home):
    """A pin write issued through a cursor (not ``conn.execute``) is still traced.

    A gate that only saw ``conn.execute`` would read as a no-op here and let the
    clear commit — the exact silent-reset defect the guard exists to stop.
    """
    with kbc.connect() as conn:
        tid = _task(conn, kanban_home, "pinned")
        assert kb.set_model_override(conn, tid, *PIN, source="operator")
        with pytest.raises(kb.PinEventRequired):
            with kbc.write_txn(conn):
                conn.cursor().execute(
                    "UPDATE tasks SET model_override = NULL, provider_override = NULL WHERE id = ?",
                    (tid,),
                )
        assert _pin(conn, tid) == PIN


def test_pin_clear_through_executemany_is_still_refused(kanban_home):
    """Same, for ``executemany`` — the other API that never calls ``execute``."""
    with kbc.connect() as conn:
        tid = _task(conn, kanban_home, "pinned")
        assert kb.set_model_override(conn, tid, *PIN, source="operator")
        with pytest.raises(kb.PinEventRequired):
            with kbc.write_txn(conn):
                conn.cursor().executemany(
                    "UPDATE tasks SET model_override = ? WHERE id = ?",
                    [(None, tid), (None, tid)],
                )
        assert _pin(conn, tid) == PIN


class _NoTraceConn:
    """Connection wrapper whose driver exposes no trace hook (test-double shape)."""

    def __init__(self, conn):
        self._conn = conn

    def __getattr__(self, name):
        if name == "set_trace_callback":
            raise AttributeError(name)
        return getattr(self._conn, name)


def test_connection_without_trace_hook_falls_back_to_the_eager_snapshot(kanban_home):
    """No trace hook ⇒ today's eager snapshot, never a silently disabled guard."""
    with kbc.connect() as conn:
        tid = _task(conn, kanban_home, "pinned")
        assert kb.set_model_override(conn, tid, *PIN, source="operator")
        wrapped = _NoTraceConn(conn)
        with pytest.raises(kb.PinEventRequired):
            with kbc.write_txn(wrapped):
                assert kb.active_pin_gate() is None
                wrapped.execute(
                    "UPDATE tasks SET model_override = NULL, provider_override = NULL WHERE id = ?",
                    (tid,),
                )
        assert _pin(conn, tid) == PIN


def test_gate_callback_is_removed_after_the_transaction(kanban_home):
    """The trace hook must not outlive the transaction on the shared connection."""
    with kbc.connect() as conn:
        tid = _task(conn, kanban_home, "plain")
        with kbc.write_txn(conn):
            gate = kb.active_pin_gate()
            assert gate is not None
        assert kb.active_pin_gate() is None
        recorded = list(gate.statements)
        conn.execute("UPDATE tasks SET priority = 9 WHERE id = ?", (tid,))
        conn.commit()
        assert gate.statements == recorded, (
            "the pin gate's trace callback was left installed on the connection"
        )
        assert conn.execute("SELECT priority FROM tasks WHERE id = ?", (tid,)).fetchone()[0] == 9
