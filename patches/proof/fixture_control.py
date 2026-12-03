"""Add the control card for the claim-warning proof (no links, no records)."""

from __future__ import annotations

import os
from pathlib import Path

FIXTURE = Path(__file__).resolve().parent / "fixture"
HERMES = FIXTURE / ".hermes"
os.environ["HOME"] = str(FIXTURE)
os.environ["HERMES_HOME"] = str(HERMES)
os.environ["HERMES_KANBAN_DB"] = str(HERMES / "kanban.db")

from hermes_cli import kanban_db as kb  # noqa: E402
from hermes_cli import kanban_db_connect as kbc  # noqa: E402

conn = kbc.connect()
control = kb.create_task(conn, title="AR review: run record control (no evidence anywhere)",
                         assignee="redcell", body="review the artifact")
conn.execute("UPDATE tasks SET status='review' WHERE id=?", (control,))
conn.commit()
print("control_card", control)
conn.close()
