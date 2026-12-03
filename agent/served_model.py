"""Per-response *served model* capture for routing proxies (#54864).

A LiteLLM-style proxy answers with the configured alias in the body's ``model`` field and puts
the deployment it really routed to in a response header (``x-litellm-model-id``, else the
upstream ``x-litellm-model-api-base``). The OpenAI SDK's parsed objects drop headers, so the
capture rides an ``httpx`` response hook on the client Hermes builds for the agent; it stores
the header onto ``agent.last_served_model`` (``None`` when the response carried none, so a
value never outlives the request that produced it). Consumers: ``agent/turn_finalizer.py``
(result ``served_model`` / ``requested_model``) and the opt-in gateway footer field
``served_model`` (``gateway/runtime_footer.py``). Fail-open everywhere.

The same module owns the per-session LEDGER of every model/provider that answered
(``record_served_model`` / ``served_models_for_session``). A Kanban worker's terminal
tool call has no agent reference — dispatch passes task/session ids only — so the turn
loop records each answered response here and ``tools/kanban_tools`` reads the worker's
own session ledger when it closes the run. That is how ``task_runs.metadata.models_served``
gains machine evidence instead of being reconstructed from an agent.log by hand.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict
from typing import Any, Optional

logger = logging.getLogger(__name__)

SERVED_MODEL_HEADERS: tuple[str, ...] = ("x-litellm-model-id", "x-litellm-model-api-base")
_HOOK_MARK = "_hermes_served_model_hook"


def served_model_from_headers(headers: Any) -> Optional[str]:
    """First non-empty served-model header, or ``None``."""
    if headers is None or not hasattr(headers, "get"):
        return None
    for name in SERVED_MODEL_HEADERS:
        value = headers.get(name)
        if value not in (None, ""):
            return str(value).strip()
    return None


def install_served_model_capture(agent: Any, client: Any) -> None:
    """Register the response hook on *client*'s ``httpx`` transport (idempotent per client)."""
    http_client = getattr(client, "_client", None)
    hooks = getattr(http_client, "event_hooks", None)
    if not isinstance(hooks, dict):
        return
    if any(getattr(h, _HOOK_MARK, False) for h in hooks.get("response", ())):
        return

    def _on_response(response: Any) -> None:
        try:
            if 200 <= int(getattr(response, "status_code", 0)) < 300:
                agent.last_served_model = served_model_from_headers(getattr(response, "headers", None))
        except Exception:
            logger.debug("served-model header capture skipped", exc_info=True)

    setattr(_on_response, _HOOK_MARK, True)
    try:
        # httpx copies on assignment; rebuild the mapping instead of mutating the live list.
        http_client.event_hooks = {**hooks, "response": [*hooks.get("response", ()), _on_response]}
    except Exception:
        logger.debug("served-model hook install skipped", exc_info=True)


def result_model_fields(agent: Any) -> dict[str, Optional[str]]:
    """``requested_model`` / ``served_model`` for the turn result: the proxy header when the
    last response carried one, else Hermes' own fallback route (primary → active model)."""
    served = getattr(agent, "last_served_model", None)
    requested = agent.model
    if not served and getattr(agent, "_fallback_activated", False):
        primary = str((getattr(agent, "_primary_runtime", None) or {}).get("model") or "").strip()
        if primary and primary != agent.model:
            requested, served = primary, agent.model
    return {"requested_model": requested, "served_model": served or None}


# --- Per-session ledger: what actually answered (SHA-5771) ---------------------
#
# ``task_runs.metadata.models_served`` is the evidence review-independence reads, but it
# is produced per API call, deep inside the turn loop, while the terminal Kanban tool has
# no agent object to ask (``model_tools._execute_tool`` passes task/session ids only). The
# loop therefore records every answered response here, keyed by the session id that
# ``agent_init_session`` also exports as ``HERMES_SESSION_ID``, and the Kanban tools read
# the worker's own session when they close the run. Bounded and fail-open: this is
# evidence plumbing, never a reason to fail a request.
#
# WHAT COUNTS AS EVIDENCE (SHA-5771 AR): only what the vendor said -- the routing-proxy
# header, else the response body's ``model``. The configured request is stored as
# ``requested_model`` beside it and never as ``model``: recording ``agent.model`` as the
# served model on a response that named nothing turns an unobserved upstream into a
# fabricated observation, which is worse than an empty field because it silences the very
# UNKNOWN-FAMILY warning the evidence exists to raise. An unobserved call is recorded
# with ``model="unknown"`` and ``source="unobserved"`` so the gap is visible in the run
# record instead of being absent from it.

LEDGER_MAX_SESSIONS = 32
LEDGER_MAX_MODELS = 16

_LEDGER: OrderedDict[str, list[dict[str, Any]]] = OrderedDict()
_LEDGER_LOCK = threading.Lock()


def record_served_model(
    session_id: Optional[str],
    *,
    model: Optional[str] = None,
    provider: Optional[str] = None,
    requested_model: Optional[str] = None,
    source: str = "api-call",
) -> None:
    """Remember one answered response for ``session_id`` (unique model+provider, bounded)."""
    sid = str(session_id or "").strip()
    served = str(model or "").strip() or str(requested_model or "").strip()
    if not sid or not served:
        return
    entry: dict[str, Any] = {
        "model": served,
        "provider": str(provider or "").strip() or "unknown",
        "source": source,
        "calls": 1,
    }
    requested = str(requested_model or "").strip()
    if requested and requested != served:
        # A proxy header names the deployment that really answered; keep the alias we asked
        # for beside it so a reader can tell a routing hop from a fallback.
        entry["requested_model"] = requested
    try:
        with _LEDGER_LOCK:
            entries = _LEDGER.get(sid)
            if entries is None:
                entries = []
                _LEDGER[sid] = entries
            for existing in entries:
                if existing.get("model") == entry["model"] and existing.get("provider") == entry["provider"]:
                    existing["calls"] = int(existing.get("calls") or 1) + 1
                    _LEDGER.move_to_end(sid)
                    return
            entries.append(entry)
            del entries[:-LEDGER_MAX_MODELS]
            _LEDGER.move_to_end(sid)
            while len(_LEDGER) > LEDGER_MAX_SESSIONS:
                _LEDGER.popitem(last=False)
    except Exception:  # pragma: no cover - evidence plumbing must never break a request
        logger.debug("served-model ledger write skipped", exc_info=True)


def served_models_for_session(session_id: Optional[str]) -> list[dict[str, Any]]:
    """Copy of the models that answered in ``session_id`` (empty when nothing is known)."""
    sid = str(session_id or "").strip()
    if not sid:
        return []
    with _LEDGER_LOCK:
        return [dict(entry) for entry in _LEDGER.get(sid, ())]


def _reset_ledger_for_tests() -> None:
    """Test hook: drop every session's ledger."""
    with _LEDGER_LOCK:
        _LEDGER.clear()


# --- Provenance stamp + durable mirror (SHA-5771 AR) --------------------------
#
# ``models_served`` is evidence only if a reader can tell WHO wrote it. task_runs.metadata
# is worker-writable, so a value a worker typed is a CLAIM; the value the loop derived from
# the responses it received is a RECORD. The writer therefore stamps provenance beside the
# entries and mirrors them under a key the host recorder does not own:
#
#   served_source           "agent-loop"   written only by this loop's own ledger path
#   served_verified         true|false     every entry names a model the VENDOR reported for
#                                          that response (routing header or response body) --
#                                          NOT a claim about agent.log corroboration, which the
#                                          host recorder re-derives and re-stamps itself
#   served_at               <epoch>
#   served_model_evidence   {"source", "verified", "session_id", "entries"}
#
# The mirror is what keeps the evidence alive. The host recorder
# (``~/.hermes/scripts/record-served-engine.py``) owns ``models_served``: any value it cannot
# corroborate from the profile's agent.log is quarantined to ``models_served_claim`` and the
# primary column is emptied -- 66 of 250 live rows sat in that state on 2026-12-02, and the
# sweep runs every 30 minutes, so a freshly completed run is inside its window. The mirror is
# not one of the recorder's keys, so the machine record survives that pass and the gate
# patches read it as the fallback. Both the primary and the mirror are stripped from anything
# a caller passes into ``kanban_complete`` (tools/kanban_tools._stamp_worker_session_metadata):
# a run cannot attest its own served engine any more than it can attest its own role.

SERVED_MODEL_EVIDENCE_KEY = "served_model_evidence"
SERVED_SOURCE_AGENT_LOOP = "agent-loop"
VENDOR_REPORTED_SOURCES: tuple[str, ...] = ("served-header", "response-model")


def vendor_observed(entries: Any) -> bool:
    """True when EVERY entry names a model the vendor itself reported for that response.

    An entry recorded as ``unknown`` / ``source="unobserved"`` is a call whose upstream named
    nothing, so the set as a whole cannot be called vendor-observed. ``api-call`` (the generic
    label older callers used) is not a vendor statement either.
    """
    clean = [e for e in (entries or []) if isinstance(e, dict)]
    if not clean:
        return False
    for entry in clean:
        model = str(entry.get("model") or "").strip().lower()
        if not model or model == "unknown":
            return False
        if str(entry.get("source") or "").strip() not in VENDOR_REPORTED_SOURCES:
            return False
    return True


def served_evidence_fields(
    entries: Any, *, session_id: Optional[str] = None,
    source: str = SERVED_SOURCE_AGENT_LOOP,
) -> dict[str, Any]:
    """Provenance stamp + durable mirror to write beside a ``models_served`` value."""
    copied = [dict(entry) for entry in (entries or []) if isinstance(entry, dict)]
    verified = vendor_observed(copied)
    mirror: dict[str, Any] = {"source": source, "verified": verified, "entries": copied}
    if session_id:
        mirror["session_id"] = str(session_id)
    return {
        "served_source": source,
        "served_verified": verified,
        "served_at": int(time.time()),
        SERVED_MODEL_EVIDENCE_KEY: mirror,
    }

