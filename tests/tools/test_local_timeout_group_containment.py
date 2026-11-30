"""A tool-call timeout must signal only the spawned subtree, never the caller's group.

Regression for t_4abc50fe: the timeout kill path tore down by ``os.killpg``, so on a spawner
that did not setsid the child (the Darwin posix_spawn shim, #107029) the "group" it killed was
the CALLER's — the shape that took a gateway down and orphaned three live kanban workers (exit
130). ``_kill_process_group_posix`` may only ever signal a group the child itself leads
(``pgid == proc.pid``, what ``start_new_session=True`` guarantees); anything else is torn down
by PID.

The recorder form is deliberate: when the guard regresses, the group being signalled is the one
this test process runs in, so a live-sibling arm would take the runner — and every sibling test
file in its group — down with it. The live-sibling evidence for this card was produced
out-of-tree, in a throwaway process group, by its reproduction harness.
"""

import os
import subprocess

import pytest

from tools.environments import local as local_mod
from tools.environments.local import LocalEnvironment

pytestmark = pytest.mark.platforms("posix")


def test_timeout_signals_only_a_group_the_child_leads(tmp_path, monkeypatch):
    """Drive the real timeout path with a child that never got its own session and assert that
    every group signal it emits is aimed at a group the child itself leads."""
    killpg_calls = []
    real_killpg = os.killpg
    spawned = {}

    def recording_killpg(pgid, sig):
        if sig != 0:  # signal 0 is the liveness probe, not a signal
            killpg_calls.append((pgid, sig))
        return real_killpg(pgid, sig)

    monkeypatch.setattr(os, "killpg", recording_killpg)

    class _ShimDropSetsidPopen(subprocess.Popen):
        """A spawner that ignores start_new_session — the Darwin shim, #107029."""

        def __init__(self, *a, **kw):
            kw.pop("start_new_session", None)
            super().__init__(*a, **kw)
            spawned["pid"] = self.pid
            spawned["pgid"] = os.getpgid(self.pid)

    monkeypatch.setattr(local_mod.subprocess, "Popen", _ShimDropSetsidPopen)

    env = LocalEnvironment(cwd=str(tmp_path), timeout=1)
    result = env.execute("sleep 30", timeout=1)

    assert spawned, "the tool call did not spawn through the shim"
    assert result["hermes_timed_out"] is True, result
    assert result["returncode"] == 124, result
    # The child shares OUR group (the shim dropped setsid), so the only legal teardown is by
    # PID: any group signal here would hit this test process and everything beside it.
    assert spawned["pgid"] == os.getpgrp(), "fixture precondition: child shares our group"
    assert killpg_calls == [], f"timeout signalled a group the child does not lead: {killpg_calls}"
    with pytest.raises(ProcessLookupError):
        os.kill(spawned["pid"], 0)
    env.cleanup()
