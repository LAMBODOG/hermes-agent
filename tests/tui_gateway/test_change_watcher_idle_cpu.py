"""The resident change watcher must not burn a core walking skill trees nobody touched.

``skills.changed`` runs on the watcher's 2.0 s interval (``_CHANGE_WATCHES``), and its signature
(``agent.skill_commands.published_scopes_signature`` -> ``tools.skills_tool._skills_scan_signature``)
recursively walked every skill root of every scope it served. Measured on the resident gateway
(``sample 6641``, thread ``hermes-change-watcher``, 140/140 samples in ``list(os.scandir(...))`` /
``os_stat``): one pass over this install's 26 scopes cost ~1 s, every 2 s, for two days at idle
(SHA-5750).

The fix is two-fold and both halves are tested here:

* a directory's child names are cached behind its mtime, and only a settled, unseen or just-written
  directory is scanned -- an idle tree therefore costs one ``stat`` per directory, not a ``scandir``;
* one walk serves every scope that shares a root (the shared/vendor skill dirs are served to every
  profile).

The session-row digest half of the same burn is covered at the bottom: a store nobody wrote costs
stats, never a table read, and a failed read must not pin the pre-write digest behind a new key.
"""

from __future__ import annotations

import os
import sqlite3
import time

from agent import skill_commands
from tools import skills_tool
from tui_gateway import server


# --- helpers ---------------------------------------------------------------

def _skill_tree(root, categories=("alpha", "beta", "gamma"), per_category=3):
    """``root/<category>/<skill>/{SKILL.md,references/}`` -- the shape the catalog walks."""
    for category in categories:
        for n in range(per_category):
            skill = root / category / f"skill-{n}"
            (skill / "references").mkdir(parents=True)
            (skill / "SKILL.md").write_text(f"---\nname: {category}-{n}\n---\nbody\n")
    return root


def _age(path, seconds=60):
    """Back-date *path* out of ``utils.RACY_MTIME_WINDOW_NS`` so it counts as settled."""
    then = time.time_ns() - seconds * 1_000_000_000
    os.utime(path, ns=(then, then))


def _settle_tree(root):
    for current, dirs, _files in os.walk(root):
        _age(current)
        for name in dirs:
            _age(os.path.join(current, name))


def _count_scandir(monkeypatch):
    """Every ``os.scandir`` call the signature makes, kept callable."""
    calls = []
    real = os.scandir

    def counted(path=".", *args, **kwargs):
        calls.append(str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "scandir", counted)
    return calls


# --- the measured signature: an idle tree is stat-only ----------------------

def test_an_idle_skill_tree_is_not_rescanned_on_every_watch_pass(tmp_path, monkeypatch):
    """Five passes over a settled tree scan it once; today they scan it five times."""
    root = _skill_tree(tmp_path / "skills")
    _settle_tree(root)
    monkeypatch.setattr(skills_tool, "_DIR_CHILDREN_CACHE", {}, raising=False)
    calls = _count_scandir(monkeypatch)

    signatures = [skills_tool._skills_scan_signature([root], set()) for _ in range(5)]

    assert len(set(signatures)) == 1, "a tree nobody wrote keeps one signature"
    assert len(calls) == 13, (
        f"the walk scanned {len(calls)} directories over 5 passes of an idle tree "
        f"(1 root + 3 categories + 9 skills = 13 directories, once)")


def test_a_skill_installed_after_the_tree_settled_moves_the_signature(tmp_path, monkeypatch):
    """The cache must not hide a new skill: a written directory is rescanned while it is racy."""
    root = _skill_tree(tmp_path / "skills")
    _settle_tree(root)
    monkeypatch.setattr(skills_tool, "_DIR_CHILDREN_CACHE", {}, raising=False)

    before = skills_tool._skills_scan_signature([root], set())
    (root / "delta" / "skill-0").mkdir(parents=True)
    (root / "delta" / "skill-0" / "SKILL.md").write_text("---\nname: delta\n---\n")

    assert skills_tool._skills_scan_signature([root], set()) != before


def test_a_root_shared_by_several_scopes_is_walked_once_per_pass(tmp_path, monkeypatch):
    """Two served profiles resolving the same skill roots must not double the walk."""
    root = _skill_tree(tmp_path / "skills")
    _settle_tree(root)
    monkeypatch.setattr(skills_tool, "_DIR_CHILDREN_CACHE", {}, raising=False)
    monkeypatch.setattr(skills_tool, "skill_search_dirs", lambda: ([(0, root)], root))
    monkeypatch.setattr(skills_tool, "_get_disabled_skill_names", lambda: set())
    monkeypatch.setattr(skill_commands, "_skill_commands_by_key",
                        {("tui", str(tmp_path / "home-a"), None): {},
                         ("tui", str(tmp_path / "home-b"), None): {}})
    calls = _count_scandir(monkeypatch)

    rows = skill_commands.published_scopes_signature()

    assert len(rows) == 3, "ambient + both published scopes"
    assert len(calls) == 13, (
        f"one pass scanned {len(calls)} directories for one shared 13-directory tree "
        f"-- every scope re-walked it")


# --- the session digest: stats, never a table read, and never a pinned answer

def _seed_store(path):
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        PRAGMA journal_mode=WAL;
        CREATE TABLE sessions (
            id TEXT PRIMARY KEY,
            title TEXT,
            last_activity_at REAL,
            message_count INTEGER,
            archived INTEGER DEFAULT 0,
            pinned INTEGER DEFAULT 0
        );
        CREATE TABLE gateway_heartbeats (
            backend_id TEXT PRIMARY KEY,
            last_heartbeat REAL
        );
        INSERT INTO sessions(id, title, last_activity_at, message_count)
        VALUES ('session-1', 'Original', 100, 1);
        """
    )
    conn.commit()
    conn.close()


def _home(tmp_path, monkeypatch):
    """A watcher home with one store, wired the way the gateway serves it."""
    home = tmp_path / "home"
    home.mkdir()
    _seed_store(home / "state.db")
    monkeypatch.setattr(server, "_watcher_home", lambda: home)
    monkeypatch.setattr(server, "_served_profile_homes", [])
    monkeypatch.setattr(server, "_sessions_db_sig_cache", {})
    return home


def _count_reads(monkeypatch):
    reads = []
    real = server._session_rows_sig

    def counted(db_path, mtime):
        reads.append(str(db_path))
        return real(db_path, mtime)

    monkeypatch.setattr(server, "_session_rows_sig", counted)
    return reads


def test_an_idle_store_costs_no_digest_read_per_watch_pass(tmp_path, monkeypatch):
    """Once a store has settled (its -wal exists), further passes cost stats, never a table read."""
    _home(tmp_path, monkeypatch)
    reads = _count_reads(monkeypatch)

    server._sessions_sig()  # settles: the first read creates the -wal, so the key moves under it
    server._sessions_sig()
    reads.clear()

    signatures = [server._sessions_sig() for _ in range(5)]

    assert len(set(signatures)) == 1, "an unwritten store keeps one signature"
    assert reads == [], f"the digest ran {len(reads)}x for a store nobody wrote: {reads}"


def test_a_commit_inside_one_mtime_tick_still_moves_the_signature(tmp_path, monkeypatch):
    """The gate must not hide a commit that lands in the same coarse mtime tick as a read."""
    home = _home(tmp_path, monkeypatch)
    # A coarse clock that does not advance: every pass sees a mtime inside the racy window.
    frozen = time.time_ns()
    monkeypatch.setattr(server, "_newest_mtime_ns", lambda _paths: frozen)

    before = server._sessions_sig()

    conn = sqlite3.connect(home / "state.db")
    conn.execute("UPDATE sessions SET title = 'Renamed', message_count = 2 WHERE id = 'session-1'")
    conn.commit()
    conn.close()

    assert server._sessions_sig() != before, "a same-tick row rewrite must still move the session signature"


def test_a_wal_append_moves_the_signature_even_with_the_mtime_frozen(tmp_path, monkeypatch):
    """The (mtime, size) probe: a commit appends WAL frames, so a frozen mtime alone cannot mask it."""
    home = _home(tmp_path, monkeypatch)
    frozen = time.time_ns()
    monkeypatch.setattr(server, "_newest_mtime_ns", lambda _paths: frozen)
    before = server._sessions_sig()

    conn = sqlite3.connect(home / "state.db")
    conn.execute("INSERT INTO sessions(id, title, last_activity_at, message_count) VALUES ('s2', 'New', 200, 1)")
    conn.commit()
    conn.close()

    assert server._sessions_sig() != before, "a WAL append under a frozen mtime must still move the signature"


def test_a_failed_read_does_not_pin_the_pre_write_digest(tmp_path, monkeypatch):
    """A read that fails after the store moved serves the old answer but must re-read next pass.

    Storing the new (mtime, size) key beside the pre-write digest is what pins a stale sidebar until
    some later write moves the store again.
    """
    db = tmp_path / "state.db"
    db.write_bytes(b"x")
    cache: dict = {}
    answers = iter([("good", False), RuntimeError("busy"), ("new", False)])

    def read(_db, _mtime):
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def sig():
        return server._db_content_sig(db, cache, read, probe=server._store_change_key)

    assert sig() == "good"
    db.write_bytes(b"xx")           # the store moved; the next read fails
    assert sig() == "good", "a busy read after a good answer keeps it"
    assert sig() == "new", "the answer was pinned behind the moved store's key"
