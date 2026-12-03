"""Build a scratch kanban board that reproduces SHA-5771's three run-record states.

Writes <fixture>/.hermes/kanban.db (root/default board, what review-pin-guard reads with
root_default=True) plus a minimal config.yaml so profile_family() resolves redcell/grok.

Every card that is supposed to be GOOD is produced by the PRODUCTION WRITER --
``tools.kanban_tools._handle_request_review`` / ``_handle_complete`` -> ``kanban_db`` -- not by
planting rows with SQL. A fixture that plants rows only proves the READER reads what was planted:
it keeps passing after the writer's stamp is deleted entirely, so it cannot detect the regression
this issue is about (SHA-5771 AR finding 6). Only the DEFECT card is planted, because a broken
record is by definition something a working writer cannot produce; it is labelled PLANTED-DEFECT
below and asserted to stay empty.

Cards:
  t_fix_live    reviewer run LIVE, no evidence      -> pending  (a gate must WAIT)
  t_fix_done    reviewer run FINISHED, no evidence  -> missing  (PLANTED-DEFECT: gate must REPORT)
  t_fix_built   builder run recorded deepseek/nous  -> recorded (independence decidable)

The script exits non-zero when the writer stops stamping what it claims to stamp, so the fixture
fails exactly where the code would.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve()
REPO = HERE.parents[2]
FIXTURE = HERE.parent / "fixture"
HOME = FIXTURE
HERMES = HOME / ".hermes"
HERMES.mkdir(parents=True, exist_ok=True)

os.environ["HOME"] = str(HOME)
os.environ["HERMES_HOME"] = str(HERMES)
os.environ["HERMES_KANBAN_DB"] = str(HERMES / "kanban.db")
for _stale in ("HERMES_SESSION_ID", "HERMES_KANBAN_TASK", "HERMES_KANBAN_RUN_ID"):
    os.environ.pop(_stale, None)
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

(HERMES / "config.yaml").write_text(
    "model:\n  default: grok-4.7\n  provider: xai-oauth\n", encoding="utf-8"
)

from agent import served_model as sm  # noqa: E402
from hermes_cli import kanban_db as kb  # noqa: E402
from hermes_cli import kanban_db_connect as kbc  # noqa: E402
from tools import kanban_tools as kt  # noqa: E402

kb.init_db()
conn = kbc.connect()

NOW = int(time.time())
failures: list[str] = []


def run_sql(sql, params):
    conn.execute(sql, params)
    conn.commit()


def own(task_id: str, session_id: str) -> None:
    """Become the dispatcher-owned worker for *task_id*, exactly as the dispatcher does."""
    os.environ["HERMES_SESSION_ID"] = session_id
    os.environ["HERMES_KANBAN_TASK"] = task_id
    os.environ["HERMES_KANBAN_RUN_ID"] = str(kb._current_run_id(conn, task_id))


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'} {label}{(' :: ' + detail) if detail else ''}")
    if not ok:
        failures.append(label)


# --- card A: reviewer run still live, no evidence -----------------------------
# Shaped the way a live run really is: claimed, no terminal transition yet, so the writer has had
# no opportunity to stamp anything. Nothing is planted.
live = kb.create_task(conn, title="AR review: sha-5771 live run", assignee="adversary",
                      body="review the artifact")
assert kb.claim_task(conn, live) is not None

# --- card B: reviewer run FINISHED, no evidence (PLANTED-DEFECT) --------------
# A working writer cannot emit this row -- that is the point of the card. Planted deliberately:
# a finished run whose record says nothing is the defect the gates must REPORT, not wait on.
done = kb.create_task(conn, title="AR review: sha-5771 finished run", assignee="adversary",
                      body="review the artifact")
assert kb.claim_task(conn, done) is not None
run_sql(
    "UPDATE task_runs SET status='done', ended_at=?, outcome='blocked', metadata=NULL "
    "WHERE task_id=?",
    (NOW, done),
)
run_sql("UPDATE tasks SET status='blocked', claim_lock=NULL WHERE id=?", (done,))

# --- card C: builder run recorded what answered, THROUGH THE WRITER -----------
built = kb.create_task(conn, title="AR review: sha-5771 recorded builder", assignee="cc",
                       body="review the artifact")
assert kb.claim_task(conn, built) is not None
own(built, "sess-cc-5771")
sm.record_served_model("sess-cc-5771", model="deepseek/deepseek-v4.1-flash", provider="nous",
                       source="response-model")
handoff = kt._handle_request_review(
    {"summary": "implemented the served-model ledger; unit + fixture tests green",
     # A caller trying to name its own builder family: the writer must drop it.
     "metadata": {"served_families": ["anthropic"]}}
)
check("writer accepted the review handoff", '"error"' not in str(handoff), str(handoff)[:160])
run_sql("UPDATE tasks SET assignee='redcell' WHERE id=?", (built,))
for key in ("HERMES_KANBAN_TASK", "HERMES_KANBAN_RUN_ID"):
    os.environ.pop(key, None)

# --- read-back: what a gate sees --------------------------------------------
rows = conn.execute(
    "SELECT id, status, assignee FROM tasks WHERE id IN (?,?,?)", (live, done, built)
).fetchall()
print()
states: dict[str, str] = {}
for row in rows:
    state, entries = kb.served_model_evidence(conn, row["id"])
    states[row["id"]] = state
    print(f"{row['id']} status={row['status']} assignee={row['assignee']} "
          f"served_state={state} entries={json.dumps(entries)}")

print()
check("live run reads pending", states.get(live) == kb.SERVED_EVIDENCE_PENDING, states.get(live, ""))
check("planted finished run reads missing",
      states.get(done) == kb.SERVED_EVIDENCE_MISSING, states.get(done, ""))
check("writer-recorded run reads recorded",
      states.get(built) == kb.SERVED_EVIDENCE_RECORDED, states.get(built, ""))

# The regression this fixture must now catch: the writer's own stamp.
meta = json.loads(
    conn.execute("SELECT metadata FROM task_runs WHERE task_id=? AND profile='cc'",
                 (built,)).fetchone()[0] or "{}"
)
print("writer metadata keys:", sorted(meta))
check("writer stamped models_served", bool(meta.get("models_served")), json.dumps(meta)[:200])
check("writer stamped served_source == agent-loop",
      str(meta.get("served_source") or "") == sm.SERVED_SOURCE_AGENT_LOOP,
      str(meta.get("served_source")))
check("writer stamped served_verified", isinstance(meta.get("served_verified"), bool),
      str(meta.get("served_verified")))
check("writer mirrored the evidence",
      [e.get("model") for e in (meta.get(sm.SERVED_MODEL_EVIDENCE_KEY) or {}).get("entries", [])]
      == ["deepseek/deepseek-v4.1-flash"])
check("caller cannot add served_families",
      "served_families" not in meta, str(meta.get("served_families")))

print("db:", HERMES / "kanban.db", "size:", (HERMES / "kanban.db").stat().st_size)
print("live_card", live)
print("done_card", done)
print("built_card", built)
conn.close()
if failures:
    print(f"\nFIXTURE FAILED ({len(failures)}): {', '.join(failures)}")
    sys.exit(1)
print("\nFIXTURE OK")
sys.exit(0)
