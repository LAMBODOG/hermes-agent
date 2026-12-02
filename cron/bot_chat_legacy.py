"""``cron/bot_chat_pending``: Bot Chat outputs whose target owner was not running yet.

``defer`` parks one (a cross-profile target whose gateway is down or still starting), and
the retired CLI lane left records of the same shape behind. Each still-``queued`` record is handed,
under its own id, to the target profile's live owner through the canonical
``tools.bot_live_delivery.deliver_to_live_owner`` door (idempotent per id). Records are
never deleted: they keep their final status as evidence, exactly as the old drain did.
A ``claimed`` record was an uncertain CLI turn and is never resent.

A record's park age decides whether it is still news. This module writes ``sequence`` as a
nanosecond epoch, but the retired CLI lane used a small **ordinal** there (1, 2, 3 …), which
reads as 1970. A ``sequence`` below ``_MIN_EPOCH_NS`` is therefore not a clock: the age comes
from the record's own ``created_at`` or, failing that, the file mtime — the stamp a record
keeps until a drain rewrites it. A record whose age cannot be established is delivered, never
expired, and counted as ``unknown_age`` in the drain summary.
``python -m cron.bot_chat_legacy --dry-run`` replays the rule over a directory and writes
nothing.
"""
from __future__ import annotations

import json
import logging
import math
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from hermes_dir_acl import make_user_dir

from hermes_constants import get_hermes_home
from utils import atomic_json_write

logger = logging.getLogger(__name__)
_warned: set[Path] = set()

# A payload parked because its target was not ready is only useful while it is still news.
# Admitting it hours later presents an old alert as current: on 2026-11-01 an 08:00 sweep was
# delivered at 23:00 and a 19-hour-old MiniMax window report arrived as if fresh. Past this age
# the record is expired, not delivered — every producer runs again on its own schedule.
_MAX_PARKED_AGE_S = 1800

# ``sequence`` is a park ordinal in the retired CLI lane's records (1, 2, 3 …) and a nanosecond
# epoch in the records this module writes. Only a value at or above this floor is a clock: 1e12 ns
# is 1970-01-01T00:16:40Z, so a genuine nanosecond timestamp is nowhere near the boundary while an
# ordinal never reaches it. Anything smaller yields no age from ``sequence`` at all.
_MIN_EPOCH_NS = 10**12

# An explicit ``created_at`` may also be a seconds-resolution epoch (1e9 s is 2001-09-09). Below
# that floor it is not a clock either, and the file mtime is used instead.
_MIN_EPOCH_S = 10**9


def defer(key: str, job: dict, content: str, home: Path, *, for_failure: bool) -> None:
    """Park one never-admitted output under its delivery id; a later tick hands it to the owner."""
    root = _pending_root()
    make_user_dir(root, parents=True, exist_ok=True, mode=0o700)
    path = root / f"{key}.json"
    if not path.exists():  # an existing record (queued or already transferred) keeps its status
        atomic_json_write(path, dict(
            id=key, status="queued", job={k: job[k] for k in ("id", "name") if k in job}, content=content,
            home=str(home), for_failure=for_failure, sequence=time.time_ns()), fsync_dir=True, mode=0o600)


def _pending_root() -> Path:
    """The ``cron/bot_chat_pending`` directory of the active Hermes home."""
    return get_hermes_home().resolve() / "cron" / "bot_chat_pending"


def _queued(root: Path) -> list[tuple[Path, dict]]:
    found = []
    for path in root.glob("*.json"):
        try:
            record = json.loads(path.read_text(encoding="utf-8-sig"))
            if not isinstance(record, dict):
                raise ValueError(f"expected a JSON object, got {type(record).__name__}")
        except (OSError, ValueError) as exc:
            if path not in _warned:
                _warned.add(path)
                logger.error("Unreadable legacy Bot Chat pending record %s kept as evidence: %s", path, exc)
            continue
        if record.get("status") == "queued":
            found.append((path, record))
    return sorted(found, key=lambda item: (item[1].get("sequence", 0), item[0].name))


def _epoch_ns(value: Any, *, field: str) -> int | None:
    """*value* as a nanosecond epoch, or None when it is not a trustworthy timestamp.

    ``sequence`` is an ordinal in the retired CLI lane's records, so only a value at or above
    ``_MIN_EPOCH_NS`` is read as a clock there. A named ``created_at`` may also be a
    seconds-resolution epoch or an ISO-8601 string.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    if isinstance(value, str):
        if field == "sequence":
            return None
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
        parsed = parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
        return int(parsed.timestamp() * 1e9)
    if not math.isfinite(value):
        return None
    if value >= _MIN_EPOCH_NS:
        return int(value)
    if field != "sequence" and value >= _MIN_EPOCH_S:
        return int(value * 1e9)
    return None


def _age_seconds(record: dict, path: Path, now_ns: int) -> tuple[float, str] | None:
    """``(age_seconds, source)`` for *record*, or None when no age signal is trustworthy.

    ``source`` names where the age came from — ``sequence``, ``created_at`` or the file
    ``mtime`` — so the drain summary can show which records fell back to the file's own stamp.
    A record no drain has rewritten keeps the mtime it was parked with.
    """
    for source in ("sequence", "created_at"):
        parked_ns = _epoch_ns(record.get(source), field=source)
        if parked_ns is not None:
            return max(0.0, (now_ns - parked_ns) / 1e9), source
    try:
        return max(0.0, (now_ns - path.stat().st_mtime_ns) / 1e9), "mtime"
    except OSError:
        return None


def _malformed(record: dict) -> str:
    """Why *record* can never be handed off (empty when its required fields are usable)."""
    missing = [key for key in ("id", "home", "content")
               if not isinstance(record.get(key), str) or not record.get(key)]
    if missing:
        return f"malformed legacy bot-chat record (missing {', '.join(missing)}); not delivered"
    if not isinstance(record.get("job") or {}, dict):
        return "malformed legacy bot-chat record (job is not an object); not delivered"
    return ""


def _dispose(path: Path, record: dict, *, now_ns: int) -> tuple[str | None, str]:
    """Decide one queued record in place: ``(status, age_source)``.

    ``status`` is the disposition recorded (``None`` leaves the record queued for a later tick)
    and ``age_source`` names how its park age was established — ``"unknown"`` when no signal
    could be trusted, in which case the record is delivered, never expired.
    """
    from cron.scheduler_delivery import BOT_CHAT_POLICY_PLATFORM, bot_chat_message
    from gateway.warning_notifications import warning_notifications_enabled
    from hermes_cli.config_effective import load_user_config_effective
    from tools.bot_live_delivery import deliver_to_live_owner, find_canonical_live_owner

    age = _age_seconds(record, path, now_ns)
    source = age[1] if age is not None else "unknown"
    if reason := _malformed(record):
        record.update(status="ambiguous", error=reason)
        return "ambiguous", source
    if age is not None and age[0] > _MAX_PARKED_AGE_S:
        record.update(
            status="expired",
            error=f"parked {age[0] / 60:.0f} min before its target was ready; not delivered")
        return "expired", source
    home = Path(record["home"]).resolve()
    for_failure = bool(record.get("for_failure"))
    if not (home / "state.db").is_file():
        record.update(
            status="ambiguous",
            error=f"bot-chat delivery target no longer exists: {home}")
        return "ambiguous", source
    if for_failure and not warning_notifications_enabled(
            BOT_CHAT_POLICY_PLATFORM, load_user_config_effective(home / "config.yaml")):
        record.update(status="suppressed", error=None)
        return "suppressed", source
    try:
        owner = find_canonical_live_owner(home)
    except ValueError:
        return None, source  # Owner not ready: discovery uncertainty is not a disposition.
    if owner is None:
        return None, source
    try:
        receipt = deliver_to_live_owner(
            home, owner, bot_chat_message(record.get("job") or {}, record["content"]),
            delivery_id=record["id"],
            notification_category="diagnostic" if for_failure else "result")
    except Exception as exc:
        # The door is idempotent per id (a replay returns the existing receipt), so the
        # record stays queued for the next tick; log loudly once, quietly after.
        logger.log(logging.DEBUG if path in _warned else logging.WARNING,
                   "Legacy Bot Chat pending record %s not handed off yet: %s",
                   path, exc, exc_info=True)
        _warned.add(path)
        return None, source
    receipt_status = receipt.get("status") if isinstance(receipt, dict) else None
    record.update(status="transferred", error=None, receipt_status=receipt_status)
    return "transferred", source


def _left_queued(path: Path, exc: Exception) -> None:
    """A record that stays queued for a later tick: loud once, quiet after."""
    logger.log(logging.DEBUG if path in _warned else logging.WARNING,
               "Legacy Bot Chat pending record %s left queued: %s", path, exc, exc_info=True)
    _warned.add(path)


def drain_legacy_pending() -> dict[str, Any]:
    """Admit queued legacy records to their live owner; an absent owner leaves them for a later tick.

    Each record is isolated: a malformed one is kept as ``ambiguous`` evidence and an
    unexpected failure leaves only that record queued, so one bad file never stops cron.
    Returns this tick's summary — ``by_status``, ``by_age_source``, ``expired`` and
    ``unknown_age``, the records whose park age could not be established and were therefore
    delivered rather than expired.
    """
    root = _pending_root()
    summary: dict[str, Any] = {
        "files": 0, "by_status": {}, "by_age_source": {}, "expired": 0, "unknown_age": 0}
    if not root.is_dir():
        return summary
    now_ns = time.time_ns()
    for path, record in _queued(root):
        summary["files"] += 1
        try:
            status, age_source = _dispose(path, record, now_ns=now_ns)
            if status is not None:
                atomic_json_write(path, record, fsync_dir=True, mode=0o600)
        except Exception as exc:
            _left_queued(path, exc)
            continue
        summary["by_age_source"][age_source] = summary["by_age_source"].get(age_source, 0) + 1
        if age_source == "unknown":
            summary["unknown_age"] += 1
        if status is None:
            continue
        summary["by_status"][status] = summary["by_status"].get(status, 0) + 1
        if status == "expired":
            summary["expired"] += 1
        logger.info("Legacy Bot Chat pending record %s -> %s", path.name, record["status"])
    if summary["unknown_age"]:
        logger.warning(
            "Legacy Bot Chat pending: %d of %d record(s) had no trustworthy park age and were "
            "delivered rather than expired (root %s)",
            summary["unknown_age"], summary["files"], root)
    elif summary["files"]:
        logger.info("Legacy Bot Chat pending drain summary: %s", summary)
    return summary


def expiry_projection(root: Path | None = None) -> dict[str, Any]:
    """Read-only replay of the park-expiry rule over every readable record in *root*.

    Writes nothing, delivers nothing and ignores a record's current status: it reports what the
    age rule says about each record in a directory, which is what lets an operator judge a
    backlog of legacy records without mutating it.
    """
    target = root if root is not None else _pending_root()
    summary: dict[str, Any] = {
        "root": str(target), "files": 0, "unreadable": 0, "status": {}, "queued": 0,
        "queued_expired": 0, "malformed": 0, "age_source": {}, "expired": 0, "fresh": 0,
        "unknown_age": 0, "oldest_age_minutes": None, "newest_age_minutes": None}
    if not target.is_dir():
        return summary
    now_ns = time.time_ns()
    ages: list[float] = []
    for path in sorted(target.glob("*.json")):
        summary["files"] += 1
        try:
            record = json.loads(path.read_text(encoding="utf-8-sig"))
            if not isinstance(record, dict):
                raise ValueError(f"expected a JSON object, got {type(record).__name__}")
        except (OSError, ValueError):
            summary["unreadable"] += 1
            continue
        status = record.get("status")
        summary["status"][status] = summary["status"].get(status, 0) + 1
        if status == "queued":
            summary["queued"] += 1
        malformed = bool(_malformed(record))
        if malformed:
            summary["malformed"] += 1
        age = _age_seconds(record, path, now_ns)
        if age is None:
            summary["unknown_age"] += 1
            continue
        summary["age_source"][age[1]] = summary["age_source"].get(age[1], 0) + 1
        ages.append(age[0])
        if malformed:
            continue
        if age[0] > _MAX_PARKED_AGE_S:
            summary["expired"] += 1
            if status == "queued":
                summary["queued_expired"] += 1
        else:
            summary["fresh"] += 1
    if ages:
        summary["oldest_age_minutes"] = round(max(ages) / 60, 1)
        summary["newest_age_minutes"] = round(min(ages) / 60, 1)
    return summary


def main(argv: list[str] | None = None) -> int:
    """``python -m cron.bot_chat_legacy --dry-run``: print the park-expiry counts, write nothing."""
    import argparse

    parser = argparse.ArgumentParser(
        prog="python -m cron.bot_chat_legacy",
        description="Replay the park-expiry rule over cron/bot_chat_pending (read-only).")
    parser.add_argument("--dry-run", action="store_true",
                        help="required: report counts only and mutate nothing")
    parser.add_argument("--root", type=Path, default=None,
                        help="pending directory (default: $HERMES_HOME/cron/bot_chat_pending)")
    args = parser.parse_args(argv)
    if not args.dry_run:
        parser.error("refusing to run without --dry-run: only drain_legacy_pending may mutate")
    print(json.dumps(expiry_projection(args.root), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
