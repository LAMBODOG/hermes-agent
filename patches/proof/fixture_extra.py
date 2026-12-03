"""Add the claim-warning cards to the SHA-5771 fixture board.

  t_fix_child   review card, NO BUILDER token, parent = a card whose run recorded deepseek
  t_fix_token   review card WITH `BUILDER: deepseek` (what the operator hand-typed)
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

FIXTURE = Path(__file__).resolve().parent / "fixture"
HERMES = FIXTURE / ".hermes"
os.environ["HOME"] = str(FIXTURE)
os.environ["HERMES_HOME"] = str(HERMES)
os.environ["HERMES_KANBAN_DB"] = str(HERMES / "kanban.db")

from hermes_cli import kanban_db as kb  # noqa: E402
from hermes_cli import kanban_db_connect as kbc  # noqa: E402

conn = kbc.connect()
NOW = int(time.time())


def run_sql(sql, params):
    conn.execute(sql, params)
    conn.commit()


builder = kb.create_task(conn, title="build the served-model ledger", assignee="cc",
                         body="implementation card")
run_sql(
    "INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome, summary, metadata) "
    "VALUES (?,?,?,?,?,?,?,?)",
    (
        builder, "cc", "done", NOW - 900, NOW - 300, "review_requested", "",
        json.dumps({
            "worker_session_id": "sess-cc-5771b",
            "models_served": [{
                "model": "deepseek/deepseek-v4.1-flash",
                "provider": "nous",
                "source": "response-model",
                "calls": 6,
            }],
        }),
    ),
)
run_sql("UPDATE tasks SET status='review' WHERE id=?", (builder,))

child = kb.create_task(conn, title="AR review: SERVED-MODEL RUN RECORD PROOF",
                       assignee="redcell", body="review the artifact", parents=[builder])
run_sql("UPDATE tasks SET status='review' WHERE id=?", (child,))

token = kb.create_task(conn, title="AR review: SERVED-MODEL RUN RECORD PROOF (token)",
                       assignee="redcell",
                       body="BUILDER: deepseek\n\nreview the artifact")
run_sql("UPDATE tasks SET status='review' WHERE id=?", (token,))

print("builder_card", builder)
print("child_card", child)
print("token_card", token)
conn.close()
