"""A tool timeout must signal only a group the spawned child itself leads.

Regression for t_4abc50fe (findings C/E of t_0ad6ce2c): the timeout kill path tore down by
``os.killpg``, so wherever the child did not lead the group it ran in, the group that died
belonged to somebody else.  That layout is reachable on POSIX with a same-session
``setpgid`` — a spawner or wrapper that joins an existing group — and this test builds it
for real: a bystander leads a group of its own, the child joins that group, and the
teardown must therefore kill the child BY PID and leave the group (and the live bystander
leading it) alone.

The spawn in this scenario captured no start-time baseline (``_hermes_pgid_start is
None`` — the documented best-effort branch of ``_leader_is_ours``); that is the state in
which the pre-fix guard reached ``os.killpg`` on a group the child does not lead, so it is
the state pinned red-then-green here.  Start-time drift and PID recycling are
``test_pgid_starttime_drift.py``'s subject, not this file's.

``_kill_process`` is the entry point the terminal's timeout/interrupt teardown calls
(``tools/environments/base.py``: ``_kill_and_join`` -> ``self._kill_process(proc)``); on
POSIX it dispatches to ``_kill_process_group_posix``.  Driving that entry point directly
keeps the test off the session/home machinery, and the group a regressed guard signals is
the bystander's rather than the pytest process's, so the arm cannot take the runner down.

Red baseline (AR t_8a6d5d02): this witness is RED on ``a9e2e00822`` — the pre-guard
``local.py`` whose teardown signals the bystander's group — and GREEN on ``302141d0a1`` and
later, because the guard at ``tools/environments/local.py:1101`` already takes the PID path
when ``pgid != proc.pid``.  ``a9e2e00822`` is ``302141d0a1^``: the guard commit cannot be the
red arm of its own guard, so the red is measured against its parent.
"""

import os
import signal
import subprocess
import sys
from types import SimpleNamespace

import pytest

from tools.environments.local import LocalEnvironment

pytestmark = pytest.mark.platforms("posix")


def _blocking_stand_in(*, join_group: int = 0) -> subprocess.Popen:
    """A real child that blocks on stdin until it is killed.

    ``join_group=0`` makes it lead a brand-new group of its own (``process_group``);
    a pid makes it join that existing group instead — the same-session ``setpgid``
    POSIX allows and the spawner shim of #107029 does not.
    """
    return subprocess.Popen(
        [sys.executable, "-c", "import sys; sys.stdin.read()"],
        stdin=subprocess.PIPE,
        process_group=join_group,
    )


def test_timeout_declines_a_group_the_child_does_not_lead(monkeypatch):
    """The child runs in a group it does not lead: teardown kills it by PID, nothing else."""
    killpg_calls = []
    real_killpg = os.killpg

    def recording_killpg(pgid, sig):
        if sig != 0:  # signal 0 is the liveness probe, not a signal
            killpg_calls.append((pgid, sig))
        return real_killpg(pgid, sig)

    monkeypatch.setattr(os, "killpg", recording_killpg)
    bystander = _blocking_stand_in()
    child = _blocking_stand_in(join_group=bystander.pid)
    # What the spawner records at spawn time (local.py: ``_hermes_pgid = proc.pid``), plus
    # no start-time baseline: the group is signalled only while the child leads it.
    proc = SimpleNamespace(
        pid=child.pid,
        _hermes_pgid=child.pid,
        _hermes_pgid_start=None,
        poll=child.poll,
        wait=child.wait,
        kill=child.kill,
    )
    try:
        pgid = os.getpgid(child.pid)
        print(
            f"\nchild pid={child.pid} pgid={pgid} "
            f"(bystander, group leader, pid={bystander.pid}) pytest pgrp={os.getpgrp()}"
        )
        assert pgid == bystander.pid, "precondition: child joined the bystander's group"
        assert pgid != proc.pid, "precondition: the child does NOT lead its group"
        assert pgid != os.getpgrp(), "precondition: the group is not the runner's"

        LocalEnvironment.__new__(LocalEnvironment)._kill_process(proc)

        assert killpg_calls == [], (
            f"the teardown signalled a group the child does not lead: {killpg_calls}"
        )
        assert bystander.poll() is None, "the bystander's process group was torn down"
        assert child.wait(timeout=5) == -signal.SIGKILL, "the child was not killed by PID"
    finally:
        for stand_in in (child, bystander):
            if stand_in.poll() is None:
                stand_in.kill()
            stand_in.wait(timeout=5)
