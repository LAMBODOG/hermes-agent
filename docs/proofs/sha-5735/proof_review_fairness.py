#!/usr/bin/env python3
"""SHA-5735 proof: review-lane starvation on a COPY of the live board.

Runs the real dispatch code path against a copy of
``~/.hermes/kanban/boards/bank-readiness/kanban.db``:

  step 1  copy the live DB into an isolated HERMES_HOME (never touch the
          original), connect through the normal ``connect()`` path so the
          ``requeued_at`` migration runs on a legacy-schema board
  step 2  neutralise the copied ``running`` rows (status + worker pid) so this
          proof can not signal a live worker, then rebuild the measured
          sequence: a review that has waited 45 min + a card just reclaimed
          after a dead run, with exactly ONE free slot
  step 3  dispatch once -> report which card took the slot
  step 4  render ``kanban stats`` against the same copy: oldest review wait

Nothing here writes to the live board, the live dispatcher, or the live install.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = Path(os.environ.get("SHA5735_REPO", str(Path.home() / "Projects" / "sha5735-wt")))

# Isolated home: the copy is the ONLY board this process can see, so host-cap
# accounting and state lookups (respawn guard, merged-pr cache) never read the
# real installation.
PROOF_HOME = HERE / "proof-home"
BOARD = "bank-readiness"
COPY = PROOF_HOME / "kanban" / "boards" / BOARD / "kanban.db"
LIVE = Path.home() / ".hermes" / "kanban" / "boards" / "bank-readiness" / "kanban.db"

# kanban_home() deliberately ignores HERMES_HOME (boards are shared across
# profiles), so the sandbox must be pinned with HERMES_KANBAN_HOME or the
# board would resolve to the LIVE installation.
os.environ["HERMES_HOME"] = str(PROOF_HOME)
os.environ["HERMES_KANBAN_HOME"] = str(PROOF_HOME)
os.environ["HERMES_KANBAN_BOARD"] = BOARD
os.environ.pop("HERMES_KANBAN_DB", None)
sys.path.insert(0, str(REPO))


def main() -> int:
    from hermes_cli import kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli import kanban_db_dispatch as kbd

    if not LIVE.exists():
        print(f"FAIL: live board not found at {LIVE}")
        return 1

    COPY.parent.mkdir(parents=True, exist_ok=True)
    for suffix in ("", "-wal", "-shm"):
        src = Path(str(LIVE) + suffix)
        if src.exists():
            shutil.copyfile(src, Path(str(COPY) + suffix))
    live_mtime = time.ctime(LIVE.stat().st_mtime)
    print(f"step 1  copied live board -> {COPY}")
    print(f"        live board mtime (untouched by this proof): {live_mtime}")

    conn = kbc.connect(board=BOARD)
    # Instrument that cannot lie: prove which FILE this connection opened before
    # writing a single row. A copy-only sandbox is the whole safety premise.
    opened = [row[2] for row in conn.execute("PRAGMA database_list")][0]
    if os.path.realpath(opened) != os.path.realpath(COPY):
        print(f"ABORT: connected to {opened}, expected {COPY}")
        return 2
    cols = {row["name"] for row in conn.execute("PRAGMA table_info(tasks)")}
    print(f"        migration: requeued_at present = {'requeued_at' in cols}")
    before = {r["status"]: r["n"] for r in conn.execute(
        "SELECT status, COUNT(*) AS n FROM tasks GROUP BY status ORDER BY 2 DESC")}
    print(f"        rows by status: {json.dumps(before)}")

    # Safety: a copy still carries the live board's worker PIDs, and a dispatch
    # tick reaps/respawns `running` rows. Park them in the copy first so no
    # signal can reach a real worker.
    conn.execute(
        "UPDATE tasks SET status = 'archived', claim_lock = NULL, claim_expires = NULL, "
        "worker_pid = NULL WHERE status = 'running'"
    )
    # Determinism: a live board copy carries whatever cards happen to be queued
    # right now, and those compete for the single slot this proof reserves. Park
    # every other dispatchable row IN THE COPY so the measured two-card sequence
    # is the only thing dispatch can see.
    conn.execute(
        "UPDATE tasks SET status = 'archived', claim_lock = NULL, claim_expires = NULL, "
        "worker_pid = NULL "
        "WHERE status IN ('ready', 'review', 'todo', 'scheduled', 'triage')"
    )
    conn.commit()

    def _pin_id(old: str, new: str) -> str:
        """Pin a fixture row to a stable id.

        ``create_task`` mints a random ``t_<8hex>`` per run, so two writeups of
        the same measurement quoted different ids and looked like two different
        cards. A pinned id makes every run, log and report name one card.
        """
        if conn.execute("SELECT 1 FROM tasks WHERE id = ?", (new,)).fetchone():
            print(f"        WARN: fixture id {new} already taken; keeping {old}")
            return old
        for table in ("task_events", "task_runs", "task_links", "task_comments",
                      "attachments", "kanban_notify_subs"):
            cols = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
            if "task_id" in cols:
                conn.execute(f"UPDATE {table} SET task_id = ? WHERE task_id = ?", (new, old))
            if table == "task_links":
                for col in ("parent_id", "child_id"):
                    if col in cols:
                        conn.execute(
                            f"UPDATE task_links SET {col} = ? WHERE {col} = ?", (new, old))
        conn.execute("UPDATE tasks SET id = ? WHERE id = ?", (new, old))
        return new

    # step 2 -- the measured sequence, rebuilt on the copy.
    now = int(time.time())
    review_id = _pin_id(kb.create_task(
        conn, title="[SHA-5735 proof] review waited 45 min", assignee="redcell", priority=0,
    ), "t_5735a001")
    conn.execute(
        "UPDATE tasks SET status = 'review', created_at = ?, requeued_at = ?, "
        "claim_lock = 'scooby.local:99542', claim_expires = ?, worker_pid = 0 "
        "WHERE id = ?", (now - 3600, now - 2700, now - 600, review_id),
    )
    conn.commit()
    reclaimed_id = _pin_id(kb.create_task(
        conn, title="[SHA-5735 proof] dead run, just reclaimed", assignee="cc", priority=0,
    ), "t_5735a002")
    assert kb.claim_task(conn, reclaimed_id) is not None, "could not claim fixture card"
    assert kb.reclaim_task(conn, reclaimed_id, reason="proof: worker pid dead") is True
    print(f"step 2  review={review_id}   waited 2700s, expired claim")
    print(f"        reclaimed={reclaimed_id}   run ended just now (cooldown stamp = now)")

    def _stats_cli(label: str) -> dict:
        env = dict(os.environ)
        env["HERMES_KANBAN_DB"] = str(COPY)
        env["PYTHONPATH"] = str(REPO)
        # A kanban descendant opens the DB read-only, and a read-only WAL
        # reader sees only the last checkpoint — flush ours first so the child
        # process reads exactly the rows this script just wrote.
        env.pop("HERMES_KANBAN_TASK", None)
        env.pop("HERMES_KANBAN_WORKER", None)
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        proc = subprocess.run(
            [sys.executable, "-m", "hermes_cli.main", "kanban", "stats"],
            capture_output=True, text=True, env=env, cwd=str(REPO),
        )
        print(f"{label}  `hermes kanban stats` on the copy:")
        print("\n".join("          " + line for line in (proc.stdout or proc.stderr).splitlines()))
        return dict(kb.board_stats(conn))

    # step 3 -- the operator-visible starvation signal, real CLI output, taken
    # while the 45-minute review is still WAITING (dispatch has not run yet).
    waiting_stats = _stats_cli("step 3")
    print("        board_stats(): oldest_review_wait_seconds="
          f"{waiting_stats.get('oldest_review_wait_seconds')} "
          f"oldest_review_task_id={waiting_stats.get('oldest_review_task_id')}")

    spawned: list[str] = []

    def _spawn(task, workspace, board=None):
        spawned.append(task.id)
        return 4242

    res = kbd.dispatch_once(conn, spawn_fn=_spawn, max_in_progress=1, board=BOARD)
    titles = {
        row["id"]: row["title"]
        for row in conn.execute(
            "SELECT id, title FROM tasks WHERE id IN (?, ?)", (review_id, reclaimed_id))
    }
    print(f"step 4  dispatch_once(max_in_progress=1) spawned: {spawned}")
    for task_id in spawned:
        print(f"          {task_id}  {titles.get(task_id)}")
    print(f"        reclaimed this tick: {res.reclaimed}   "
          f"skipped_unassigned: {res.skipped_unassigned}")
    verdict = "PASS" if spawned == [review_id] else "FAIL"
    print(f"        verdict: {verdict} (the REVIEW takes the only free slot)")

    conn.close()
    ok = (
        verdict == "PASS"
        and (waiting_stats.get("oldest_review_wait_seconds") or 0) >= 2600
        and waiting_stats.get("oldest_review_task_id") == review_id
    )
    print(f"\nRESULT: {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
