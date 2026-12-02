"""The change watcher must not re-read a session store that has not been written.

``sessions.changed`` runs on the 0.5 s watch tick. Its row digest is cached behind the DB/WAL mtime,
but a read taken while that mtime is inside the racy window is cached under a sentinel no mtime
matches, so the *next* pass re-reads the rows -- and on a gateway that serves several profiles some
store is always inside that window, which turns the digest into a per-tick full table read
(~0.45 s of work per 0.5 s tick with 26 served stores: the resident 81%-of-a-core burn, SHA-5750).

The gate below is (mtime, size) of the store and its WAL: a commit appends WAL frames, so even a
rewrite inside one coarse mtime tick moves the key, and an unmoved key answers from the digest cache
the watcher already keeps.
"""

from __future__ import annotations

import sqlite3
import time

from tui_gateway import server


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
    monkeypatch.setattr(server, "_sessions_store_key_cache", {}, raising=False)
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

    after = server._sessions_sig()
    assert after != before, "a same-tick row rewrite must still move the session signature"


def test_a_wal_append_moves_the_signature_even_with_the_mtime_frozen(tmp_path, monkeypatch):
    """The (mtime, size) key: a commit appends WAL frames, so a frozen mtime alone cannot mask it."""
    home = _home(tmp_path, monkeypatch)
    # A coarse clock that does not advance: every pass sees a mtime inside the racy window.
    frozen = time.time_ns()
    monkeypatch.setattr(server, "_newest_mtime_ns", lambda _paths: frozen)
    before = server._sessions_sig()

    conn = sqlite3.connect(home / "state.db")
    conn.execute("INSERT INTO sessions(id, title, last_activity_at, message_count) VALUES ('s2', 'New', 200, 1)")
    conn.commit()
    conn.close()

    assert server._sessions_sig() != before, "a WAL append under a frozen mtime must still move the signature"
