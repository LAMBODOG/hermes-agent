"""Build a scratch kanban board that reproduces SHA-5771's three run-record states.

Writes <fixture>/.hermes/kanban.db (root/default board, what review-pin-guard reads with
root_default=True) plus a minimal config.yaml so profile_family() resolves redcell/grok.

Cards:
  t_fix_live    reviewer run LIVE, no evidence      -> pending  (a gate must WAIT)
  t_fix_done    reviewer run FINISHED, no evidence  -> missing  (a gate must REPORT)
  t_fix_built   builder run recorded deepseek/nous  -> recorded (independence decidable)
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import time
from pathlib import Path

FIXTURE = Path(__file__).resolve().parent / "fixture"
HOME = FIXTURE
HERMES = HOME / ".hermes"
HERMES.mkdir(parents=True, exist_ok=True)

os.environ["HOME"] = str(HOME)
os.environ["HERMES_HOME"] = str(HERMES)
os.environ["HERMES_KANBAN_DB"] = str(HERMES / "kanban.db")

(HERMES / "config.yaml").write_text(
    "model:\n  default: grok-4.7\n  provider: xai-oauth\n", encoding="utf-8"
)

from hermes_cli import kanban_db as kb  # noqa: E402
from hermes_cli import kanban_db_connect as kbc  # noqa: E402

kb.init_db()
conn = kbc.connect()


def run_sql(sql, params):
    conn.execute(sql, params)
    conn.commit()


NOW = int(time.time())

# --- card A: reviewer run still live, no evidence -----------------------------
live = kb.create_task(conn, title="AR review: sha-5771 live run", assignee="adversary",
                      body="review the artifact")
assert kb.claim_task(conn, live) is not None
run_sql("UPDATE task_runs SET metadata=NULL WHERE task_id=?", (live,))
run_sql("UPDATE tasks SET status='running', claim_lock=NULL WHERE id=?", (live,))

# --- card B: reviewer run FINISHED, no evidence (the defect) ------------------
done = kb.create_task(conn, title="AR review: sha-5771 finished run", assignee="adversary",
                      body="review the artifact")
assert kb.claim_task(conn, done) is not None
run_sql(
    "UPDATE task_runs SET status='done', ended_at=?, outcome='blocked', metadata=NULL "
    "WHERE task_id=?",
    (NOW, done),
)
run_sql("UPDATE tasks SET status='blocked', claim_lock=NULL WHERE id=?", (done,))

# --- card C: builder run recorded what answered ------------------------------
built = kb.create_task(conn, title="AR review: sha-5771 recorded builder", assignee="redcell",
                       body="review the artifact")
run_sql(
    "INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome, summary, metadata) "
    "VALUES (?,?,?,?,?,?,?,?)",
    (
        built, "cc", "done", NOW - 600, NOW - 60, "review_requested", "",
        json.dumps({
            "worker_session_id": "sess-cc-5771",
            "models_served": [{
                "model": "deepseek/deepseek-v4.1-flash",
                "provider": "nous",
                "source": "response-model",
                "calls": 4,
            }],
        }),
    ),
)
run_sql("UPDATE tasks SET status='review', claim_lock=NULL WHERE id=?", (built,))

# --- read-back: what a gate sees --------------------------------------------
rows = conn.execute(
    "SELECT id, status, assignee FROM tasks WHERE id IN (?,?,?)", (live, done, built)
).fetchall()
for row in rows:
    state, entries = kb.served_model_evidence(conn, row["id"])
    print(f"{row['id']} status={row['status']} assignee={row['assignee']} "
          f"served_state={state} entries={json.dumps(entries)}")

print("db:", HERMES / "kanban.db", "size:", (HERMES / "kanban.db").stat().st_size)
conn.close()
sys.exit(0)
