"""SHA-5771: the per-session served-model ledger the run record is built from.

``agent.served_model`` used to capture the served model for the *current* response only
(``agent.last_served_model``). The terminal Kanban tool has no agent object, so the fact
died before it reached ``task_runs``. The ledger keeps it, keyed by the session id the
agent loop exports as ``HERMES_SESSION_ID``, and the tool reads it back out.

Bounded on purpose: a session may answer from several models (fallbacks, MoA), and a
long-lived gateway process serves many sessions, so both levels are capped. Every failure
path is silent-by-design (a memory aid must never break an API call) -- the loud failure
belongs at run completion, not here.
"""

from __future__ import annotations

import types

from agent import served_model as sm


def setup_function(_fn=None):
    sm._reset_ledger_for_tests()


def test_records_and_dedupes_by_model_and_provider():
    sm.record_served_model("s1", model="grok-4.7", provider="xai-oauth")
    sm.record_served_model("s1", model="grok-4.7", provider="xai-oauth")
    entries = sm.served_models_for_session("s1")
    assert len(entries) == 1
    assert entries[0]["model"] == "grok-4.7"
    assert entries[0]["provider"] == "xai-oauth"
    assert entries[0]["calls"] == 2
    assert entries[0]["source"] == "api-call"


def test_sessions_are_isolated_and_unknown_when_cold():
    sm.record_served_model("s1", model="grok-4.7", provider="xai-oauth")
    assert sm.served_models_for_session("s2") == []
    assert sm.served_models_for_session(None) == []
    assert sm.served_models_for_session("") == []


def test_keeps_requested_model_when_it_differs_from_served():
    sm.record_served_model(
        "s1", model="deepseek/deepseek-v4.1-flash", provider="nous",
        requested_model="deepseek/deepseek-v4.1-flash-1017",
    )
    entry = sm.served_models_for_session("s1")[0]
    assert entry["requested_model"] == "deepseek/deepseek-v4.1-flash-1017"


def test_provider_falls_back_to_unknown_and_missing_model_is_skipped():
    sm.record_served_model("s1", model="grok-4.7")
    assert sm.served_models_for_session("s1")[0]["provider"] == "unknown"
    sm.record_served_model("s2", model=None, provider="nous")
    assert sm.served_models_for_session("s2") == []


def test_per_session_cap_keeps_the_newest_entries():
    for i in range(sm.LEDGER_MAX_MODELS + 4):
        sm.record_served_model("s1", model=f"m{i}", provider="p")
    entries = sm.served_models_for_session("s1")
    assert len(entries) == sm.LEDGER_MAX_MODELS
    assert entries[-1]["model"] == f"m{sm.LEDGER_MAX_MODELS + 3}"


def test_session_cap_evicts_the_oldest_session():
    total = sm.LEDGER_MAX_SESSIONS + 2
    for i in range(total):
        sm.record_served_model(f"s{i}", model="grok-4.7", provider="xai-oauth")
    assert len(sm._LEDGER) == sm.LEDGER_MAX_SESSIONS
    assert sm.served_models_for_session("s0") == []
    assert sm.served_models_for_session(f"s{total - 1}") != []


def test_returned_entries_are_copies():
    sm.record_served_model("s1", model="grok-4.7", provider="xai-oauth")
    sm.served_models_for_session("s1")[0]["model"] = "tampered"
    assert sm.served_models_for_session("s1")[0]["model"] == "grok-4.7"


def test_record_response_usage_writes_the_ledger():
    """The loop's own per-call hook is the writer -- not a reconstructor."""
    from agent.turn_usage import record_response_usage

    agent = types.SimpleNamespace(
        session_id="sess-loop",
        model="deepseek/deepseek-v4.1-flash",
        provider="nous",
        api_mode="chat",
        session_api_calls=0,
        last_served_model="deepseek/deepseek-v4.1-flash",
        context_compressor=types.SimpleNamespace(
            awaiting_real_usage_after_compression=False,
            note_usage_less_response=lambda: None,
        ),
    )
    response = types.SimpleNamespace()  # no .usage -> the early, usage-less path

    record_response_usage(
        agent, response, messages=[], api_call_count=1, api_duration=0.5,
        compression_attempts=0, max_compression_attempts=0,
    )

    entries = sm.served_models_for_session("sess-loop")
    assert entries and entries[0]["model"] == "deepseek/deepseek-v4.1-flash"
    assert entries[0]["provider"] == "nous"
    assert entries[0]["source"] == "served-header"
    assert agent.session_api_calls == 1


def _loop_agent(**over):
    import types

    base = dict(
        session_id="sess-probe",
        model="configured/requested-alias",
        provider="configured-provider",
        api_mode="chat",
        session_api_calls=0,
        last_served_model=None,
        context_compressor=types.SimpleNamespace(
            awaiting_real_usage_after_compression=False,
            note_usage_less_response=lambda: None,
        ),
    )
    base.update(over)
    return types.SimpleNamespace(**base)


def test_the_configured_alias_is_never_recorded_as_served_evidence():
    """AR finding: an unobserved upstream must read ``unknown``, not what we asked for.

    Response body names ``actual/upstream-model`` and no proxy header was sent, so the
    body is the only observation; the configured alias stays on ``requested_model``.
    """
    import types

    from agent.turn_usage import record_response_usage

    agent = _loop_agent()
    response = types.SimpleNamespace(model="actual/upstream-model")
    record_response_usage(
        agent, response, messages=[], api_call_count=1, api_duration=0.5,
        compression_attempts=0, max_compression_attempts=0,
    )

    entry = sm.served_models_for_session("sess-probe")[0]
    assert entry["model"] == "actual/upstream-model"
    assert entry["source"] == "response-model"
    assert entry["requested_model"] == "configured/requested-alias"
    assert entry["model"] != agent.model


def test_a_response_that_names_nothing_is_recorded_as_unobserved():
    """No header and no body model: record the gap, never the configured request."""
    import types

    from agent.turn_usage import record_response_usage

    agent = _loop_agent()
    record_response_usage(
        agent, types.SimpleNamespace(), messages=[], api_call_count=1, api_duration=0.5,
        compression_attempts=0, max_compression_attempts=0,
    )

    entry = sm.served_models_for_session("sess-probe")[0]
    assert entry["model"] == "unknown"
    assert entry["provider"] == "unknown"
    assert entry["source"] == "unobserved"
    assert entry["requested_model"] == "configured/requested-alias"


def test_the_proxy_header_outranks_the_body_model():
    import types

    from agent.turn_usage import record_response_usage

    agent = _loop_agent(last_served_model="proxy/deployment-7")
    record_response_usage(
        agent, types.SimpleNamespace(model="alias-in-body"), messages=[], api_call_count=1,
        api_duration=0.5, compression_attempts=0, max_compression_attempts=0,
    )

    entry = sm.served_models_for_session("sess-probe")[0]
    assert entry["model"] == "proxy/deployment-7"
    assert entry["source"] == "served-header"
