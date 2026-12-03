#!/usr/bin/env python3
"""Measure the resident change watcher's idle CPU and its busy-path duties, for real.

``tui_gateway/change_watcher.py`` runs one daemon thread (``hermes-change-watcher``) that ticks
every 0.5 s and calls :func:`_broadcast_watched_changes`; each event in ``_CHANGE_WATCHES`` is
re-signatured on its own interval (``skills.changed`` 2.0 s, ``sessions.changed`` 0.5 s, ...).
That thread is resident: it runs whether or not anybody works, which is why its cost is a duty
cycle (CPU seconds over wall seconds) and not a latency.

The bug this measures (SHA-5750): ``skills.changed`` scandir'ed every skill directory of every
served scope once per 2 s, and ``sessions.changed`` re-read a full sessions table off a coarse
mtime window, so an idle gateway burned ~4/5 of a core for two days.

Run from a checkout root, with the checkout first on ``PYTHONPATH``::

    PYTHONPATH=. python scripts/measure_change_watcher_idle_cpu.py idle 600
    PYTHONPATH=. python scripts/measure_change_watcher_idle_cpu.py busy

``idle`` drives the production function on the production cadence for N seconds and reports the
whole PROCESS's CPU (``getrusage(RUSAGE_SELF)``: user+sys, every thread in this process) plus
five ``ps -p <pid> -o %cpu`` samples across the window.

``busy`` proves the duties the fix must not break, each one through the production code path:
tool-activity heartbeats on a real silent tool call, terminal deadline cancellation latency,
and a real sqlite commit seen by the sessions digest on the next tick.

Nothing is written outside a temp dir, no gateway is restarted, and nothing calls a model.
"""

from __future__ import annotations

import itertools
import json
import os
import resource
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, os.getcwd())  # run from the checkout root (see the docstring)

HERMES = Path(os.environ.get("HERMES_HOME", Path.home() / ".hermes"))
TICK_S = 0.5  # _ensure_skin_watcher's loop
REPORT_SAMPLES = 5


def _cpu_seconds() -> float:
    usage = resource.getrusage(resource.RUSAGE_SELF)
    return usage.ru_utime + usage.ru_stime


def _ps_cpu(pid: int) -> float:
    out = subprocess.run(["ps", "-p", str(pid), "-o", "%cpu="], capture_output=True, text=True, check=False)
    try:
        return float(out.stdout.strip())
    except ValueError:
        return float("nan")


def scopes() -> list[Path]:
    """The profile homes a gateway serving every profile resolves commands in."""
    homes = [HERMES]
    root = HERMES / "profiles"
    if root.is_dir():
        homes += sorted(p for p in root.iterdir() if p.is_dir() and (p / "skills").is_dir())
    return homes


def _seed_scopes(server, sc) -> int:
    """Bind the served-scope registry the watcher reads (``published_scopes_signature``)."""
    sc._skill_commands_by_key = {("tui", str(h), None): {} for h in scopes()}
    server._broadcast_watched_changes()  # first sighting seeds silently: no broadcast storm at boot
    return len(sc._skill_commands_by_key)


def _event_duty(server) -> dict:
    """Per-event signature cost against its own interval (the budget the watcher spends)."""
    rows = {}
    for event, (interval, sig_fn, *_rest) in server._CHANGE_WATCHES.items():
        sig_fn()  # warm: first sighting pays the store read / directory walk
        wall, cpu = [], []
        for _ in range(5):
            wall0, cpu0 = time.perf_counter(), time.process_time()
            sig_fn()
            wall.append((time.perf_counter() - wall0) * 1000.0)
            cpu.append((time.process_time() - cpu0) * 1000.0)
        median_ms = statistics.median(cpu)
        rows[event] = {"interval_s": interval, "median_cpu_ms": round(median_ms, 2),
                       "median_wall_ms": round(statistics.median(wall), 2),
                       "duty_pct": round(100.0 * median_ms / 1000.0 / interval, 3)}
    return rows


def _store_key(server, path: Path):
    """(mtime_ns, size) of the store and its WAL; the fix exports this, older trees only have mtimes."""
    probe = getattr(server, "_store_change_key", None)
    if probe is not None:
        return probe(path)
    key = []
    for candidate in (path, path.with_name(f"{path.name}-wal")):
        try:
            stat = candidate.stat()
        except OSError:
            key.append(None)
        else:
            key.append((stat.st_mtime_ns, stat.st_size))
    return tuple(key)


def idle(seconds: float) -> int:
    from agent import skill_commands as sc
    from tui_gateway import server

    served = _seed_scopes(server, sc)
    duty = _event_duty(server)
    pid = os.getpid()
    samples: list[float] = []
    store = HERMES / "state.db"
    key = _store_key(server, store)
    key_moves = 0
    cpu0, wall0 = _cpu_seconds(), time.perf_counter()
    next_sample_at = max(60.0, seconds / 10.0)  # ps %cpu is a ~1 min decaying average: skip the warm-up
    passes = 0
    while (elapsed := time.perf_counter() - wall0) < seconds:
        if elapsed >= next_sample_at:
            samples.append(_ps_cpu(pid))
            next_sample_at = elapsed + seconds / REPORT_SAMPLES
        moved = _store_key(server, store)
        if moved != key:
            key_moves += 1
            key = moved
        started = time.perf_counter()
        server._broadcast_watched_changes()  # the production call the watcher thread makes
        passes += 1
        time.sleep(max(0.0, TICK_S - (time.perf_counter() - started)))
    wall = time.perf_counter() - wall0
    cpu = _cpu_seconds() - cpu0
    print(json.dumps({
        "mode": "idle",
        "scopes": served,
        "interval_s": TICK_S,
        "wall_s": round(wall, 1),
        "cpu_s": round(cpu, 3),
        "duty_pct_of_one_core": round(100.0 * cpu / wall, 2),
        "state_db_key_moves": key_moves,
        "ps_pct_cpu_samples": [round(s, 2) for s in samples],
        "ps_pct_cpu_max": round(max(samples, default=float("nan")), 2),
        "passes": passes,
        "event_duty": duty,
        "event_duty_total_pct": round(sum(row["duty_pct"] for row in duty.values()), 3),
    }))
    ok = max(samples, default=0.0) < 5.0 and cpu < 30.0
    print("IDLE CPU TARGET:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


def _heartbeats() -> dict:
    """The production heartbeat wrapper around a real silent tool call."""
    from agent import tool_executor as te

    beats: list[float] = []
    start = time.monotonic()

    class _Agent:
        def _touch_activity(self, label):
            beats.append(time.monotonic() - start)

    real_interval = te._TOOL_ACTIVITY_HEARTBEAT_INTERVAL_S
    te._TOOL_ACTIVITY_HEARTBEAT_INTERVAL_S = 2.0
    try:
        te._run_with_activity_heartbeat(_Agent(), "terminal", lambda: time.sleep(7.0))
    finally:
        te._TOOL_ACTIVITY_HEARTBEAT_INTERVAL_S = real_interval
    gaps = [round(b - a, 2) for a, b in itertools.pairwise(beats)]
    return {"beats": len(beats), "at_s": [round(b, 2) for b in beats], "gaps_s": gaps,
            "on_schedule": len(beats) >= 3 and all(1.5 <= g <= 2.5 for g in gaps)}


def _deadline_latency() -> dict:
    """``run_bounded_sync`` cancellation: a real 5 s sleep behind a 0.5 s deadline."""
    from agent.deadline import run_bounded_sync

    measured = []
    for _ in range(3):
        started = time.monotonic()
        result = run_bounded_sync(lambda: time.sleep(5.0), 0.5, label="terminal.wait:LocalEnvironment")
        elapsed = time.monotonic() - started
        measured.append(elapsed - 0.5)
    return {"timed_out": bool(getattr(result, "timed_out", False)),
            "overshoot_ms": [round(m * 1000.0, 1) for m in measured],
            "median_overshoot_ms": round(statistics.median(measured) * 1000.0, 1)}


def _sessions_digest() -> dict:
    """A real sqlite commit must move the sessions digest on the next tick; an idle store must not."""
    import sqlite3

    from tui_gateway import server

    with tempfile.TemporaryDirectory(prefix="sha5750-digest-") as tmp:
        db = Path(tmp) / "state.db"
        con = sqlite3.connect(db)
        con.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, title TEXT, updated_at REAL)")
        con.execute("INSERT INTO sessions VALUES ('s1', 'first', 1.0)")
        con.commit()
        con.close()

        first = server._session_db_content_sig(db, probe=server._store_change_key)
        idle_again = server._session_db_content_sig(db, probe=server._store_change_key)

        con = sqlite3.connect(db)
        con.execute("UPDATE sessions SET title='second' WHERE id='s1'")
        con.commit()
        con.close()

        after = server._session_db_content_sig(db, probe=server._store_change_key)
        return {"idle_store_holds_digest": first == idle_again, "commit_moves_digest": first != after}


def busy() -> int:
    heartbeat = _heartbeats()
    deadline = _deadline_latency()
    digest = _sessions_digest()
    print(json.dumps({"mode": "busy", "tool_activity_heartbeat": heartbeat,
                      "terminal_deadline": deadline, "sessions_digest": digest}))
    ok = (heartbeat["on_schedule"] and deadline["timed_out"]
          and deadline["median_overshoot_ms"] < 100.0
          and digest["idle_store_holds_digest"] and digest["commit_moves_digest"])
    print("BUSY PATH:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


def main(argv: list[str]) -> int:
    mode = argv[1] if len(argv) > 1 else "idle"
    if mode == "busy":
        return busy()
    return idle(float(argv[2]) if len(argv) > 2 else 600.0)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
