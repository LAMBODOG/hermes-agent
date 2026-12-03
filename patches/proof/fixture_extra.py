"""Add the claim-warning cards to the SHA-5771 fixture board.

  t_fix_child   review card, NO BUILDER token, parent = a card whose run recorded deepseek
  t_fix_token   review card WITH `BUILDER: deepseek` (what the operator hand-typed)
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

FIXTURE = Path(__file__).resolve().parent / "fixture"
HERMES = FIXTURE / ".hermes"
REPO = Path(__file__).resolve().parents[2]
os.environ["HOME"] = str(FIXTURE)
os.environ["HERMES_HOME"] = str(HERMES)
os.environ["HERMES_KANBAN_DB"] = str(HERMES / "kanban.db")
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from agent import served_model as sm  # noqa: E402
from hermes_cli import kanban_db as kb  # noqa: E402
from hermes_cli import kanban_db_connect as kbc  # noqa: E402
from tools import kanban_tools as kt  # noqa: E402

conn = kbc.connect()
NOW = int(time.time())


def run_sql(sql, params):
    conn.execute(sql, params)
    conn.commit()


builder = kb.create_task(conn, title="build the served-model ledger", assignee="cc",
                         body="implementation card")
# Written by the production writer, not planted: this card is the fixture's POSITIVE case, so a
# deleted stamp must break it (SHA-5771 AR finding 6).
assert kb.claim_task(conn, builder) is not None
os.environ["HERMES_SESSION_ID"] = "sess-cc-5771b"
os.environ["HERMES_KANBAN_TASK"] = builder
os.environ["HERMES_KANBAN_RUN_ID"] = str(kb._current_run_id(conn, builder))
sm.record_served_model("sess-cc-5771b", model="deepseek/deepseek-v4.1-flash", provider="nous",
                       source="response-model")
kt._handle_request_review({"summary": "implemented the served-model ledger"})
for _k in ("HERMES_KANBAN_TASK", "HERMES_KANBAN_RUN_ID"):
    os.environ.pop(_k, None)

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
