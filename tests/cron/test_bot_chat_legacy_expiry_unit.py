"""A legacy park ``sequence`` is an ordinal, not a nanosecond epoch.

The retired CLI lane wrote ``sequence`` as a small ordinal (1, 2, 3 …), so the park-age rule read
every one of those records as 1970 and expired it on sight. The age must instead come from the
record's own ``created_at`` or, failing that, the file mtime; a genuine nanosecond epoch keeps the
30-minute rule unchanged; and a record whose age cannot be established at all is delivered rather
than expired and counted as ``unknown_age`` in the drain summary.
"""
import json
import os
import re
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from cron import bot_chat_legacy as legacy

NOW_NS = 1_800_000_000_000_000_000  # a fixed clock, so every case below is deterministic
NOW_S = NOW_NS / 1e9


@pytest.fixture
def door(tmp_path, monkeypatch):
    """A reachable live owner whose door records the delivery ids it was handed."""
    home = tmp_path / "home"
    home.mkdir()
    (home / "state.db").write_text("")
    from tools import bot_live_delivery as mailbox

    delivered: list[str] = []

    def deliver(home, owner, message, *, delivery_id, notification_category="result"):
        delivered.append(delivery_id)
        return {"status": "queued"}

    monkeypatch.setattr(mailbox, "find_canonical_live_owner", lambda home: {"session_id": "bot"})
    monkeypatch.setattr(mailbox, "deliver_to_live_owner", deliver)
    return {"home": home, "delivered": delivered}


def _record(home, **over):
    record = {"id": "legacy-1", "status": "queued", "job": {"id": "j1", "name": "J"},
              "content": "the report", "home": str(home), "for_failure": False}
    record.update(over)
    return record


def _write_pending(directory: Path, record: dict, *, age_s: float, name: str | None = None,
                   clock: float = NOW_S) -> Path:
    """Write *record* and stamp its mtime *age_s* seconds before *clock*.

    The unit cases pass the fixed clock (they hand ``now_ns`` to ``_dispose``); anything that
    goes through ``drain_legacy_pending``/``expiry_projection`` must use ``time.time()``, because
    those read the real clock themselves.
    """
    path = directory / (name or f"{record['id']}.json")
    path.write_text(json.dumps(record), encoding="utf-8")
    stamp = clock - age_s
    os.utime(path, (stamp, stamp))
    return path


def _pending_home(tmp_path, monkeypatch) -> Path:
    """A throwaway ``$HERMES_HOME`` whose ``cron/bot_chat_pending`` is the drain's root."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    root = tmp_path / "cron" / "bot_chat_pending"
    root.mkdir(parents=True, exist_ok=True)
    return root


def test_stale_ordinal_record_expires_on_its_real_mtime_age(tmp_path, door):
    """An ordinal ``sequence`` is not a clock: a 45-minute-old file expires at 45 minutes."""
    record = _record(door["home"], sequence=137)
    path = _write_pending(tmp_path, record, age_s=45 * 60)

    status, source = legacy._dispose(path, record, now_ns=NOW_NS)

    assert (status, source) == ("expired", "mtime")
    assert record["error"] == "parked 45 min before its target was ready; not delivered"
    assert door["delivered"] == []


def test_fresh_ordinal_record_survives_and_is_delivered(tmp_path, door):
    """The same ordinal record, one minute old, reaches its owner instead of expiring."""
    record = _record(door["home"], sequence=137)
    path = _write_pending(tmp_path, record, age_s=60)

    status, source = legacy._dispose(path, record, now_ns=NOW_NS)

    assert (status, source) == ("transferred", "mtime")
    assert record.get("error") is None
    assert door["delivered"] == ["legacy-1"]


def test_stale_nanosecond_epoch_record_keeps_the_30_minute_rule(tmp_path, door):
    """A genuine nanosecond epoch is still read as a clock."""
    record = _record(door["home"], sequence=NOW_NS - int(45 * 60 * 1e9))
    path = _write_pending(tmp_path, record, age_s=10)  # a fresh mtime must not save it

    status, source = legacy._dispose(path, record, now_ns=NOW_NS)

    assert (status, source) == ("expired", "sequence")
    assert record["error"] == "parked 45 min before its target was ready; not delivered"


def test_fresh_nanosecond_epoch_record_is_delivered(tmp_path, door):
    """A fresh nanosecond epoch is delivered, as it is today."""
    record = _record(door["home"], sequence=NOW_NS - int(60 * 1e9))
    path = _write_pending(tmp_path, record, age_s=45 * 60)  # a stale mtime must not expire it

    status, source = legacy._dispose(path, record, now_ns=NOW_NS)

    assert (status, source) == ("transferred", "sequence")
    assert door["delivered"] == ["legacy-1"]


def test_record_without_any_age_signal_is_unknown_age_and_not_expired(tmp_path, door):
    """No sequence, no created_at and no readable file: deliver, never expire."""
    record = _record(door["home"])
    gone = tmp_path / "not-there.json"

    assert legacy._age_seconds(record, gone, NOW_NS) is None
    status, source = legacy._dispose(gone, record, now_ns=NOW_NS)

    assert (status, source) == ("transferred", "unknown")
    assert record.get("error") is None
    assert door["delivered"] == ["legacy-1"]


def test_drain_summary_reports_unknown_age_and_does_not_expire(tmp_path, door, monkeypatch):
    """``unknown_age`` is surfaced in the drain summary, and that record is still delivered."""
    root = tmp_path / "pending"
    root.mkdir()
    record = _record(door["home"])
    monkeypatch.setattr(legacy, "_pending_root", lambda: root)
    monkeypatch.setattr(legacy, "_queued", lambda root: [(tmp_path / "gone.json", record)])

    summary = legacy.drain_legacy_pending()

    assert summary["unknown_age"] == 1
    assert summary["expired"] == 0
    assert summary["by_age_source"] == {"unknown": 1}
    assert summary["by_status"] == {"transferred": 1}
    assert record["status"] == "transferred"


def test_created_at_is_used_before_the_file_mtime(tmp_path, door):
    """A record's own creation field wins over the file's stamp."""
    stamped = datetime.fromtimestamp(NOW_S - 45 * 60, tz=UTC).isoformat()
    record = _record(door["home"], created_at=stamped)
    path = _write_pending(tmp_path, record, age_s=5)

    status, source = legacy._dispose(path, record, now_ns=NOW_NS)

    assert (status, source) == ("expired", "created_at")


def test_epoch_floor_boundary_is_never_read_as_a_timestamp(tmp_path, door):
    """Just below the floor is still an ordinal; a real nanosecond epoch is 1e18-ish."""
    ordinal = _record(door["home"], sequence=10**12 - 1)
    age, source = legacy._age_seconds(
        ordinal, _write_pending(tmp_path, ordinal, age_s=60, name="ordinal.json"), NOW_NS)
    assert source == "mtime" and age == pytest.approx(60, abs=0.01)

    epoch = _record(door["home"], sequence=NOW_NS - int(60 * 1e9))
    age, source = legacy._age_seconds(
        epoch, _write_pending(tmp_path, epoch, age_s=99999, name="epoch.json"), NOW_NS)
    assert source == "sequence" and age == pytest.approx(60, abs=0.01)


def test_drain_delivers_a_fresh_ordinal_record_end_to_end(tmp_path, door, monkeypatch):
    """The defect, end to end: a fresh legacy record is handed to the owner, not expired."""
    root = _pending_home(tmp_path, monkeypatch)
    record = _record(door["home"], sequence=137)
    _write_pending(root, record, age_s=60, clock=time.time())

    summary = legacy.drain_legacy_pending()

    assert summary["expired"] == 0
    assert summary["by_status"] == {"transferred": 1}
    written = json.loads((root / "legacy-1.json").read_text(encoding="utf-8"))
    assert written["status"] == "transferred" and written["error"] is None
    assert door["delivered"] == ["legacy-1"]


def test_drain_expires_a_stale_ordinal_record_on_a_real_age(tmp_path, door, monkeypatch):
    """A 45-minute-old legacy record still expires — on its true age, not a 1970 misread."""
    root = _pending_home(tmp_path, monkeypatch)
    record = _record(door["home"], sequence=137)
    _write_pending(root, record, age_s=45 * 60, clock=time.time())

    summary = legacy.drain_legacy_pending()

    assert summary["expired"] == 1
    written = json.loads((root / "legacy-1.json").read_text(encoding="utf-8"))
    assert written["status"] == "expired"
    parked = re.match(r"parked (\d+) min before its target was ready; not delivered$",
                      written["error"])
    assert parked is not None and 44 <= int(parked.group(1)) <= 46
    assert door["delivered"] == []


def test_dry_run_reports_counts_only_and_leaves_every_file_byte_identical(tmp_path, door):
    """``--dry-run`` over a real directory: counts, and not one byte or mtime changed."""
    root = tmp_path / "pending"
    root.mkdir()
    now = time.time()
    _write_pending(root, _record(door["home"], id="a", sequence=137, content="SECRET-ONE"),
                   age_s=45 * 60, name="a.json", clock=now)
    _write_pending(root, _record(door["home"], id="b",
                                 sequence=int(now * 1e9) - int(45 * 60 * 1e9)),
                   age_s=10, name="b.json", clock=now)
    _write_pending(root, _record(door["home"], id="c", sequence=207, content="SECRET-TWO"),
                   age_s=60, name="c.json", clock=now)
    before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in sorted(root.glob("*.json"))}

    summary = legacy.expiry_projection(root)

    after = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in sorted(root.glob("*.json"))}
    assert after == before
    assert summary["files"] == 3 and summary["unreadable"] == 0
    assert (summary["expired"], summary["fresh"], summary["unknown_age"]) == (2, 1, 0)
    assert summary["age_source"] == {"mtime": 2, "sequence": 1}
    assert summary["queued"] == 3 and summary["queued_expired"] == 2
    assert summary["oldest_age_minutes"] == pytest.approx(45, abs=0.1)


def test_cli_dry_run_prints_counts_and_refuses_without_the_flag(tmp_path, door, capsys):
    """``python -m cron.bot_chat_legacy --dry-run`` prints counts only, and is not optional."""
    root = tmp_path / "pending"
    root.mkdir()
    _write_pending(root, _record(door["home"], id="a", sequence=137, content="SECRET-ONE"),
                   age_s=45 * 60, name="a.json", clock=time.time())

    assert legacy.main(["--dry-run", "--root", str(root)]) == 0
    printed = capsys.readouterr().out

    assert json.loads(printed)["expired"] == 1
    assert json.loads(printed)["queued_expired"] == 1
    assert "SECRET-ONE" not in printed and str(root) in printed

    with pytest.raises(SystemExit) as exit_info:
        legacy.main([])
    assert exit_info.value.code == 2
    assert "--dry-run" in capsys.readouterr().err
