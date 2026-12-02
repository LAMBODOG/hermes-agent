"""Completing a card must archive its scratch workspace before deleting it.

Measured defect (board bank-readiness, 2026-11-26): ``complete_task`` rmtree'd the
scratch workspace and nothing archived the deliverable first (t_1e101e29 lost a
finished 143-test suite). The guardrail must not depend on the worker remembering to
copy files out, and a failed copy must refuse loudly instead of discarding.
"""
import hashlib
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_workspace as kbw


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(tmp_path / ".hermes"))
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / ".hermes"))
    monkeypatch.delenv("HERMES_KANBAN_WORKSPACES_ROOT", raising=False)
    monkeypatch.delenv("HERMES_KANBAN_DB", raising=False)
    monkeypatch.delenv("HERMES_KANBAN_BOARD", raising=False)
    return tmp_path / ".hermes"


def _card(conn, *, files, assignee="cc"):
    tid = kb.create_task(conn, title="fixture card", assignee=assignee)
    with kb.write_txn(conn):
        conn.execute("UPDATE tasks SET workspace_kind='scratch' WHERE id=?", (tid,))
    ws = kb.workspaces_root() / tid
    for rel, data in files.items():
        p = ws / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    with kb.write_txn(conn):
        conn.execute("UPDATE tasks SET workspace_path=? WHERE id=?", (str(ws), tid))
    return tid, ws


def _tree(root: Path):
    return sorted(str(p.relative_to(root)) for p in root.rglob("*"))


FIXTURE = {
    "deliverable/test_suite.py": b"def test_143():\n    assert True\n",
    "notes.md": b"hello\n",
    "pkg/__pycache__/mod.cpython-314.pyc": b"\x00bytecache",
    "node_modules/dep/index.js": b"x",
    ".git/HEAD": b"ref: refs/heads/x\n",
}


def test_completion_archives_deliverable_and_skips_caches(home):
    with kbc.connect_closing() as conn:
        tid, ws = _card(conn, files=FIXTURE)
        before = _tree(ws)
        assert kb.complete_task(conn, tid, result="done")
    arch = home / "patches" / f"{time.strftime('%Y%m%d')}-{tid}"
    after = _tree(arch)
    print("BEFORE (workspace):", *before, sep="\n  ")
    print("AFTER  (archive):", *after, sep="\n  ")
    assert not ws.exists(), "workspace is still removed after a successful archive"
    assert (arch / "deliverable/test_suite.py").read_bytes() == FIXTURE["deliverable/test_suite.py"]
    assert (arch / "notes.md").is_file()
    assert not any(
        part in ("__pycache__", "node_modules", ".git") for p in after for part in Path(p).parts
    )
    shas = (arch / "SHAS.txt").read_text()
    want = {f"{hashlib.sha256(FIXTURE[r]).hexdigest()}  {r}" for r in
            ("deliverable/test_suite.py", "notes.md")}
    assert set(shas.splitlines()) == want
    if shutil.which("shasum"):
        out = subprocess.run(["shasum", "-a", "256", "-c", "SHAS.txt"], cwd=arch,
                             capture_output=True, text=True)
        print(out.stdout)
        assert out.returncode == 0, out.stdout + out.stderr
    manifest = (arch / "MANIFEST.txt").read_text()
    assert manifest.count("\n") == 1
    assert f"card={tid}" in manifest and "assignee=cc" in manifest and "completed_at=" in manifest


def test_unwritable_archive_root_refuses_completion_and_keeps_workspace(home):
    if os.geteuid() == 0:
        pytest.skip("root ignores directory modes")
    patches = home / "patches"
    patches.mkdir(parents=True)
    patches.chmod(0o555)
    try:
        with kbc.connect_closing() as conn:
            tid, ws = _card(conn, files=FIXTURE)
            with pytest.raises(kb.WorkspaceArchiveError) as ei:
                kb.complete_task(conn, tid, result="done")
            print("REFUSED:", ei.value)
            assert isinstance(ei.value, kb.ArtifactPreservationError)  # tool layer already handles it
            assert kb.get_task(conn, tid).status != "done"
            assert (ws / "deliverable/test_suite.py").is_file()
            assert not list(patches.iterdir())
    finally:
        patches.chmod(0o755)


def test_removal_site_keeps_workspace_when_archive_fails(home):
    """Archive/gc/deferred paths reach the rmtree through the same helper."""
    if os.geteuid() == 0:
        pytest.skip("root ignores directory modes")
    patches = home / "patches"
    patches.mkdir(parents=True)
    patches.chmod(0o555)
    try:
        with kbc.connect_closing() as conn:
            tid, ws = _card(conn, files=FIXTURE)
            assert kb.archive_task(conn, tid)
            assert (ws / "deliverable/test_suite.py").is_file(), "unarchived workspace was deleted"
            kinds = [r["kind"] for r in conn.execute(
                "SELECT kind FROM task_events WHERE task_id=?", (tid,))]
            assert "workspace_archive_failed" in kinds
    finally:
        patches.chmod(0o755)
    with kbc.connect_closing() as conn:  # a later cleanup with a writable target archives then removes
        kb._cleanup_workspace(conn, tid)
    assert not ws.exists()
    assert (next(patches.glob(f"*-{tid}")) / "deliverable/test_suite.py").is_file()


def test_recompletion_is_idempotent_and_changed_content_never_overwrites(home):
    with kbc.connect_closing() as conn:
        tid, ws = _card(conn, files={"a.txt": b"one\n"})
        first = kbw._archive_workspace_row(conn, tid, ws)
        assert kbw._archive_workspace_row(conn, tid, ws) == first  # identical -> reused
        (ws / "a.txt").write_bytes(b"two\n")
        second = kbw._archive_workspace_row(conn, tid, ws)
    assert second != first and second.name.endswith("-r2")
    assert (first / "a.txt").read_bytes() == b"one\n"
    assert (second / "a.txt").read_bytes() == b"two\n"


def test_workspace_with_only_caches_is_removed_without_an_archive(home):
    with kbc.connect_closing() as conn:
        tid, ws = _card(conn, files={"__pycache__/x.pyc": b"x"})
        assert kb.complete_task(conn, tid, result="done")
    assert not ws.exists()
    assert not (home / "patches").exists()
