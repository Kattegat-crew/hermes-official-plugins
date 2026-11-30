from __future__ import annotations

import importlib
from concurrent.futures import ThreadPoolExecutor
import threading
import time
from types import SimpleNamespace

import pytest


def _legacy_module():
    return importlib.import_module("langfuse_fleet_plugin.legacy_ingestion")


class _Ingestion:
    def __init__(self):
        self.batches = []
        self.called = threading.Event()

    def batch(self, *, batch, request_options=None):
        self.batches.append(list(batch))
        self.called.set()
        return type("Response", (), {"errors": []})()


class _API:
    def __init__(self):
        self.ingestion = _Ingestion()


def _events(api):
    return [event for batch in api.ingestion.batches for event in batch]


def _wait_for_batches(api, count, timeout=2.0):
    deadline = time.monotonic() + timeout
    while len(api.ingestion.batches) < count:
        remaining = deadline - time.monotonic()
        assert remaining > 0, f"expected {count} batches, observed {len(api.ingestion.batches)}"
        if not api.ingestion.called.wait(remaining):
            raise AssertionError(f"expected {count} batches, observed {len(api.ingestion.batches)}")
        api.ingestion.called.clear()


def test_legacy_facade_emits_metadata_only_v2_events_with_parentage(monkeypatch):
    legacy = _legacy_module()
    api = _API()
    client = legacy.LegacyIngestionClient(api)

    trace_id = client.create_trace_id(seed="session-token::turn-token")
    root = client.start_observation(
        trace_context={"trace_id": trace_id, "session_id": "session-token"},
        name="Hermes turn", as_type="chain",
        input={"role": "user", "content": "private prompt"},
        metadata={"platform": "telegram", "provider": "openai", "model": "gpt-4.1",
                  "api_request_id": "request-token", "profile": "ghp_secret-value",
                  "unsafe": "private metadata"},
    )
    root.set_trace_io(input="private trace input")
    generation = root.start_observation(
        name="LLM call private name", as_type="generation", input="private messages",
        metadata={"finish_reason": "private finish reason"}, model="gpt-4.1",
        model_parameters={"temperature": 0.7, "api_key": "sk-lf-private"},
    )
    generation.update(output="private completion", usage_details={"input": 13, "output": 5},
                      cost_details={"input": 0.01}, level="ERROR",
                      status_message="private error details")
    generation.end()
    root.update(output="private final output")
    root.end()
    client.flush()
    _wait_for_batches(api, 1)

    events = _events(api)
    assert [event["type"] for event in events] == [
        "trace-create", "span-create", "generation-create", "generation-update", "span-update",
    ]
    trace = events[0]["body"]
    root_span = events[1]["body"]
    gen_create, gen_update = events[2]["body"], events[3]["body"]
    assert trace["id"] == trace_id and trace["sessionId"] == "session-token"
    assert "createdAt" not in trace and "timestamp" in trace
    assert "profile" not in trace["metadata"]
    assert gen_create["traceId"] == trace_id and gen_create["parentObservationId"] == root_span["id"]
    assert gen_update["id"] == gen_create["id"]
    assert gen_update["usage"] == {"input": 13, "output": 5, "total": 18}
    assert gen_update["level"] == "ERROR"
    assert gen_create["modelParameters"] == {"temperature": 0.7}
    serialized = repr(events)
    for private in ("private prompt", "private trace input", "private messages", "private completion",
                    "private final output", "private metadata", "private finish reason", "private error details",
                    "sk-lf-private"):
        assert private not in serialized
    assert all("id" in event and "timestamp" in event for event in events)
    assert len({event["id"] for event in events}) == len(events)


@pytest.mark.parametrize("capture_mode", ["sanitized", "full"])
def test_legacy_facade_sanitizes_and_bounds_content_before_spool(monkeypatch, tmp_path, capture_mode):
    plugin = importlib.import_module("langfuse_fleet_plugin")
    legacy = _legacy_module()
    monkeypatch.setenv("HERMES_LANGFUSE_TRANSPORT", "legacy")
    monkeypatch.setenv("HERMES_LANGFUSE_CAPTURE", capture_mode)
    monkeypatch.setenv("HERMES_LANGFUSE_MAX_CHARS", "64")
    monkeypatch.setattr(legacy._DELIVERY_WORKER, "register", lambda client: None)
    monkeypatch.setattr(legacy._DELIVERY_WORKER, "notify", lambda client: None)
    spool = legacy.FleetSpool(tmp_path / "sanitized-content.db")
    client = legacy.LegacyIngestionClient(_API(), spool=spool)
    credential = "sk-" + "b" * 40
    prompt = "keep this ordinary prompt " + credential + " tail " + "x" * 100

    root = client.start_observation(
        trace_context={}, name="Hermes turn", as_type="chain",
        input={"role": "user", "content": prompt, "access_token": credential}, metadata={},
    )
    generation = root.start_observation(
        name="LLM call 1", as_type="generation",
        input={"system": "keep system instructions", "password": credential},
    )
    generation.update(output={"content": "keep the assistant answer", "api_key": credential})
    generation.end()
    root.end()

    events = spool.claim_batch()
    serialized = repr(events)

    assert "keep this ordinary prompt" in serialized
    assert "keep system instructions" in serialized
    assert "keep the assistant answer" in serialized
    assert "[REDACTED]" in serialized
    assert credential not in serialized
    assert "[truncated" in serialized


@pytest.mark.parametrize("capture_mode", ["sanitized", "full"])
def test_legacy_redacts_nested_secret_containers_before_spool(monkeypatch, tmp_path, capture_mode):
    legacy = _legacy_module()
    monkeypatch.setenv("HERMES_LANGFUSE_TRANSPORT", "legacy")
    monkeypatch.setenv("HERMES_LANGFUSE_CAPTURE", capture_mode)
    monkeypatch.setattr(legacy._DELIVERY_WORKER, "register", lambda client: None)
    monkeypatch.setattr(legacy._DELIVERY_WORKER, "notify", lambda client: None)
    spool = legacy.FleetSpool(tmp_path / "nested-secret-containers.db")
    client = legacy.LegacyIngestionClient(_API(), spool=spool)
    marker = "opaque-synthetic-redaction-marker"

    root = client.start_observation(
        trace_context={}, name="Hermes turn", as_type="chain",
        input={"password": [marker], "api_key": {"nested": marker}, "safe": "retain ordinary text"},
        metadata={},
    )
    root.end()

    serialized = repr(spool.claim_batch())
    assert marker not in serialized
    assert "retain ordinary text" in serialized


def test_legacy_hooks_capture_conversation_system_prompt_and_tool_data_safely(monkeypatch, tmp_path):
    plugin = importlib.import_module("langfuse_fleet_plugin")
    legacy = _legacy_module()
    monkeypatch.setenv("HERMES_LANGFUSE_TRANSPORT", "legacy")
    monkeypatch.setenv("HERMES_LANGFUSE_CAPTURE", "sanitized")
    monkeypatch.setattr(legacy._DELIVERY_WORKER, "register", lambda client: None)
    monkeypatch.setattr(legacy._DELIVERY_WORKER, "notify", lambda client: None)
    spool = legacy.FleetSpool(tmp_path / "hook-content.db")
    client = legacy.LegacyIngestionClient(_API(), spool=spool)
    monkeypatch.setattr(plugin, "_get_langfuse", lambda: client)
    monkeypatch.setattr(plugin, "_TRACE_STATE", {})
    credential = "sk-" + "c" * 40
    key = {"task_id": "sanitized-hook", "session_id": "test-session", "api_call_count": 1}
    tool_args = {"command": "retain safe tool argument", "api_key": credential}

    plugin.on_pre_llm_request(
        **key, provider="openai", model="gpt-test", api_mode="chat_completions",
        request_messages=[{"role": "user", "content": "retain ordinary conversation"}],
        system_prompt=f"retain system prompt {credential}",
    )
    plugin.on_pre_tool_call(**key, tool_name="terminal", args=tool_args, tool_call_id="tool-1")
    plugin.on_post_tool_call(
        **key, tool_name="terminal", args=tool_args,
        result={"content": "retain tool result", "access_token": credential}, tool_call_id="tool-1",
    )
    plugin.on_post_llm_call(
        **key, provider="openai", model="gpt-test", assistant_response=f"retain assistant output {credential}",
    )

    events = spool.claim_batch()
    serialized = repr(events)

    for retained in ("retain ordinary conversation", "retain system prompt", "retain safe tool argument",
                     "retain tool result", "retain assistant output"):
        assert retained in serialized
    assert "[REDACTED]" in serialized
    assert credential not in serialized


def test_legacy_content_is_dropped_if_sanitizer_fails(monkeypatch, tmp_path):
    plugin = importlib.import_module("langfuse_fleet_plugin")
    legacy = _legacy_module()
    monkeypatch.setenv("HERMES_LANGFUSE_TRANSPORT", "legacy")
    monkeypatch.setenv("HERMES_LANGFUSE_CAPTURE", "sanitized")
    monkeypatch.setattr(legacy._DELIVERY_WORKER, "register", lambda client: None)
    monkeypatch.setattr(legacy._DELIVERY_WORKER, "notify", lambda client: None)
    monkeypatch.setattr(plugin, "_capture_content", lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError()))
    spool = legacy.FleetSpool(tmp_path / "redactor-failure.db")
    client = legacy.LegacyIngestionClient(_API(), spool=spool)

    root = client.start_observation(
        trace_context={}, name="Hermes turn", as_type="chain",
        input="must not survive sanitizer failure", metadata={},
    )
    root.end()

    events = spool.claim_batch()
    serialized = repr(events)
    trace = next(event["body"] for event in events if event["type"] == "trace-create")

    assert "must not survive sanitizer failure" not in serialized
    assert "input" not in trace


def test_missing_usage_is_not_fabricated_and_invalid_levels_are_dropped():
    legacy = _legacy_module()
    api = _API()
    client = legacy.LegacyIngestionClient(api)
    trace_id = client.create_trace_id(seed="one-turn")
    root = client.start_observation(trace_context={"trace_id": trace_id}, name="Hermes turn",
                                    as_type="chain", metadata={})
    generation = root.start_observation(name="generation", as_type="generation", input=None)
    generation.update(usage_details={"input": True, "output": -1}, level="SECRET", status_message="secret")
    generation.end()
    root.end()
    client.flush()
    _wait_for_batches(api, 1)

    update = next(e["body"] for e in _events(api) if e["type"] == "generation-update")
    assert "usage" not in update
    assert update.get("level") is None
    assert "statusMessage" not in update


@pytest.mark.parametrize("summary", [False, True], ids=["raw-attempt", "lossy-hermes-summary"])
def test_legacy_attempt_projection_reaches_real_spool(monkeypatch, caplog, tmp_path, summary):
    plugin = importlib.import_module("langfuse_fleet_plugin")
    legacy = _legacy_module()
    monkeypatch.setenv("HERMES_LANGFUSE_TRANSPORT", "legacy")
    monkeypatch.setenv("HERMES_LANGFUSE_CAPTURE", "metadata")
    monkeypatch.setattr(legacy._DELIVERY_WORKER, "register", lambda client: None)
    monkeypatch.setattr(legacy._DELIVERY_WORKER, "notify", lambda client: None)
    spool = legacy.FleetSpool(tmp_path / "telemetry.db")
    client = legacy.LegacyIngestionClient(_API(), spool=spool)
    monkeypatch.setattr(plugin, "_get_langfuse", lambda: client)
    monkeypatch.setattr(plugin, "_TRACE_STATE", {})
    key = {"task_id": "telemetry-spool", "api_call_count": 1}
    marker = "fixture-private-payload@example.test"

    with caplog.at_level("DEBUG"):
        plugin.on_pre_llm_request(
            **key, provider="anthropic", model="alias",
            request={"body": {"model": "sent", "api_key": marker}},
            request_messages=[{"role": "user", "content": marker}],
        )
        if summary:
            plugin.on_post_api_request(
                **key, provider="attempt-not-upstream", response_model="served",
                response={"upstream_provider": "bedrock", "assistant_message": {"content": marker}},
                usage={"input_tokens": 0, "output_tokens": 6, "cache_read_tokens": 0,
                       "cache_write_tokens": 13, "reasoning_tokens": 0, "cost_usd": 42},
                assistant_response=marker,
            )
        else:
            plugin.on_post_llm_call(
                **key, provider="anthropic", api_mode="anthropic_messages", response_model="served",
                response=SimpleNamespace(provider="bedrock", usage={
                    "input_tokens": 0, "output_tokens": 6, "cache_read_input_tokens": 0,
                    "cache_creation_input_tokens": 13, "output_tokens_details": {"reasoning_tokens": float("inf")},
                    "cost_usd": 42,
                }), assistant_response=marker,
            )

    events = spool.claim_batch()
    create = next(event["body"] for event in events if event["type"] == "generation-create")
    update = next(event["body"] for event in events if event["type"] == "generation-update")
    assert create["model"] == "sent"
    assert update["model"] == "served"
    assert update["usage"] == ({"output": 6} if summary else {"input": 0, "output": 6, "total": 6})
    metadata = update["metadata"]
    assert metadata["hermes_model_requested"] == "alias"
    assert metadata["hermes_model_effective"] == "served"
    assert metadata["hermes_model_effective_source"] == "response_model"
    assert metadata["hermes_provider_requested"] == "anthropic"
    assert metadata["hermes_provider_requested_source"] == "request_hook_route"
    assert metadata["hermes_provider_effective"] == "bedrock"
    assert metadata["hermes_provider_effective_source"] == "response_upstream"
    assert metadata["hermes_usage_source"] == ("hermes_summary" if summary else "response_usage")
    assert metadata["hermes_input_tokens_status"] == ("unavailable" if summary else "reported")
    assert metadata["hermes_output_tokens_status"] == "reported"
    assert metadata["hermes_cache_read_tokens_status"] == ("unavailable" if summary else "reported")
    assert metadata.get("hermes_cache_read_tokens") == (None if summary else "0")
    assert metadata["hermes_cache_write_tokens_status"] == "reported"
    assert metadata["hermes_cache_write_tokens"] == "13"
    assert metadata["hermes_reasoning_tokens_status"] == ("unavailable" if summary else "invalid")
    assert "hermes_reasoning_tokens" not in metadata
    assert not any(key.startswith("hermes_estimated_") for key in metadata)
    for private in (marker, "cost_usd", "usageDetails", "costDetails"):
        assert private not in repr(events)
        assert private not in caplog.text


@pytest.mark.parametrize(("estimate", "expected"), [
    ("0.00325", "0.00325"), ("0", "0"), (None, None), ("-1", None), (True, None),
    ("private-number-marker", None), ({"price": 2}, None), ("NaN", None), ("Infinity", None),
    ("-Infinity", None), (float("nan"), None), (float("inf"), None), (float("-inf"), None),
    ("1e10", None), ("1" * 129, None), ("0." + "0" * 128 + "1", None), ("١", None),
])
def test_legacy_spool_accepts_only_bounded_estimate_decimal(monkeypatch, caplog, tmp_path, estimate, expected):
    legacy = _legacy_module()
    monkeypatch.setattr(legacy._DELIVERY_WORKER, "register", lambda client: None)
    monkeypatch.setattr(legacy._DELIVERY_WORKER, "notify", lambda client: None)
    spool = legacy.FleetSpool(tmp_path / "estimate.db")
    client = legacy.LegacyIngestionClient(_API(), spool=spool)
    generation = client.start_observation(trace_context={}, name="LLM call 1", as_type="generation")
    generation.update(
        cost_details={"total": 42}, metadata={
            "hermes_estimated_cost_usd": estimate,
            "hermes_estimated_cost_status": "reported" if estimate is not None else "unavailable",
            "provider_cost": "42", "langfuse_calculated_cost": "43",
        },
    ).end()
    update = next(event["body"] for event in spool.claim_batch() if event["type"] == "generation-update")
    wanted = {"hermes_estimated_cost_usd": expected, "hermes_estimated_cost_status": "reported"} if expected else {}
    if estimate is None:
        wanted = {"hermes_estimated_cost_status": "unavailable"}
    assert update.get("metadata", {}) == wanted
    assert "cost_details" not in update and "costDetails" not in update
    assert "private-number-marker" not in repr(update) and "private-number-marker" not in caplog.text


def test_legacy_spool_rejects_identity_and_status_markers_before_persistence(monkeypatch, caplog, tmp_path):
    legacy = _legacy_module()
    monkeypatch.setattr(legacy._DELIVERY_WORKER, "register", lambda client: None)
    monkeypatch.setattr(legacy._DELIVERY_WORKER, "notify", lambda client: None)
    spool = legacy.FleetSpool(tmp_path / "identity.db")
    client = legacy.LegacyIngestionClient(_API(), spool=spool)
    generation = client.start_observation(
        trace_context={}, name="LLM call 1", as_type="generation", model="route/sk-private-marker",
        metadata={"hermes_model_requested": "person@example.test",
                  "hermes_model_requested_source": "request_hook_model"},
    )
    generation.update(
        model="http://person:private@fixture.invalid",
        metadata={"provider": "person@example.test", "model": "route/sk-private-marker",
                  "hermes_provider_effective": "http://person:private@fixture.invalid",
                  "hermes_provider_effective_source": "request_hook_route",
                  "hermes_model_effective": "org/served",
                  "hermes_model_effective_source": "private-status-marker",
                  "hermes_cache_read_tokens": "private-status-marker",
                  "hermes_cache_read_tokens_status": "reported",
                  "hermes_cache_write_tokens": "19",
                  "hermes_cache_write_tokens_status": "invalid",
                  "hermes_usage_source": "private-status-marker"},
    ).end()

    events = spool.claim_batch()
    create = next(event["body"] for event in events if event["type"] == "generation-create")
    update = next(event["body"] for event in events if event["type"] == "generation-update")
    assert "model" not in create and "model" not in update
    assert "metadata" not in create
    assert update["metadata"] == {"hermes_cache_write_tokens_status": "invalid"}
    for marker in ("person@example.test", "route/sk-private-marker", "person:private", "private-status-marker"):
        assert marker not in repr(events)
        assert marker not in caplog.text


def test_partial_success_retries_only_failed_event_with_same_event_id(monkeypatch):
    legacy = _legacy_module()
    # In the fleet transport the spool owns retries with backoff; make the
    # backoff immediate so the bounded retry lands inside the wait window.
    monkeypatch.setattr(importlib.import_module("langfuse_fleet_plugin.fleet_spool"),
                        "RETRY_BASE_S", 0.0)

    class PartialIngestion(_Ingestion):
        def batch(self, *, batch, request_options=None):
            self.batches.append(list(batch))
            self.called.set()
            if len(self.batches) == 1:
                return type("Response", (), {"errors": [{"id": batch[1]["id"], "status": 503}]})()
            return type("Response", (), {"errors": []})()

    api = _API()
    api.ingestion = PartialIngestion()
    client = legacy.LegacyIngestionClient(api)
    with legacy._DELIVERY_WORKER._condition:
        trace_id = client.create_trace_id(seed="batch")
        root = client.start_observation(trace_context={"trace_id": trace_id}, name="Hermes turn",
                                        as_type="chain", metadata={})
        root.end()
    client.flush()
    _wait_for_batches(api, 2)

    first, retry = api.ingestion.batches
    assert len(first) == 3
    assert retry == [first[1]]


def test_concurrent_end_calls_emit_one_observation_update():
    legacy = _legacy_module()
    api = _API()
    client = legacy.LegacyIngestionClient(api)
    trace_id = client.create_trace_id(seed="concurrent-end")
    root = client.start_observation(trace_context={"trace_id": trace_id}, name="Hermes turn",
                                    as_type="chain", metadata={})
    generation = root.start_observation(name="generation", as_type="generation", input=None)
    with ThreadPoolExecutor(max_workers=8) as workers:
        list(workers.map(lambda _: generation.end(), range(32)))
    client.flush()
    _wait_for_batches(api, 1)
    assert sum(event["type"] == "generation-update" for event in _events(api)) == 1


def test_finished_legacy_trace_is_delivered_without_flushing_default_client(monkeypatch):
    plugin = importlib.import_module("langfuse_fleet_plugin")
    legacy = _legacy_module()
    api = _API()
    client = legacy.LegacyIngestionClient(api)
    trace_id = client.create_trace_id(seed="finish")
    root = client.start_observation(trace_context={"trace_id": trace_id}, name="Hermes turn",
                                    as_type="chain", metadata={})
    plugin._TRACE_STATE["legacy-finish-test"] = plugin.TraceState(trace_id, root)
    monkeypatch.setattr(plugin, "_get_langfuse", lambda: client)

    plugin._finish_trace("legacy-finish-test")
    _wait_for_batches(api, 1)
    assert api.ingestion.batches
    assert "legacy-finish-test" not in plugin._TRACE_STATE

    class ModernClient:
        flushes = 0

        def flush(self):
            self.flushes += 1

    modern = ModernClient()
    modern_root = type("Root", (), {"end": lambda self: None, "set_trace_io": lambda self, **kw: None,
                                    "update": lambda self, **kw: None})()
    plugin._TRACE_STATE["modern-finish-test"] = plugin.TraceState("modern", modern_root)
    monkeypatch.setattr(plugin, "_get_langfuse", lambda: modern)
    plugin._finish_trace("modern-finish-test")
    assert modern.flushes == 0


def test_blocked_transport_does_not_hold_finish_or_producer_lock(monkeypatch):
    plugin = importlib.import_module("langfuse_fleet_plugin")
    legacy = _legacy_module()
    entered = threading.Event()
    release = threading.Event()
    in_flight = 0
    max_in_flight = 0
    state_lock = threading.Lock()

    class BlockingIngestion:
        def batch(self, *, batch, request_options=None):
            nonlocal in_flight, max_in_flight
            with state_lock:
                in_flight += 1
                max_in_flight = max(max_in_flight, in_flight)
            entered.set()
            try:
                assert release.wait(2.0), "test did not release mocked transport"
                return type("Response", (), {"errors": []})()
            finally:
                with state_lock:
                    in_flight -= 1

    client = legacy.LegacyIngestionClient(type("API", (), {"ingestion": BlockingIngestion()})())
    monkeypatch.setattr(plugin, "_get_langfuse", lambda: client)
    finished = []
    try:
        for index in range(2):
            task_key = f"blocked-finish-{index}"
            trace_id = client.create_trace_id(seed=task_key)
            root = client.start_observation(trace_context={"trace_id": trace_id},
                                            name="Hermes turn", as_type="chain", metadata={})
            plugin._TRACE_STATE[task_key] = plugin.TraceState(trace_id, root)
            started = time.monotonic()
            plugin._finish_trace(task_key)
            finished.append(time.monotonic() - started)
            if index == 0:
                assert entered.wait(1.0), "worker did not reach blocked transport"
        assert max(finished) < 0.5, f"finish blocked behind transport: {finished}"
        assert max_in_flight == 1
    finally:
        release.set()
    client.flush()
    deadline = time.monotonic() + 2.0
    while client._pending_events:
        assert time.monotonic() < deadline, "worker did not drain after release"
        time.sleep(0.001)




@pytest.mark.parametrize(("configured", "expected"), [(None, "otlp"), ("otlp", "otlp"), ("legacy", "legacy")])
def test_transport_mode_is_explicit_opt_in(monkeypatch, configured, expected):
    plugin = importlib.import_module("langfuse_fleet_plugin")
    if configured is None:
        monkeypatch.delenv("HERMES_LANGFUSE_TRANSPORT", raising=False)
    else:
        monkeypatch.setenv("HERMES_LANGFUSE_TRANSPORT", configured)
    assert plugin._transport_mode() == expected


def test_invalid_transport_mode_fails_closed(monkeypatch, caplog):
    plugin = importlib.import_module("langfuse_fleet_plugin")
    monkeypatch.setenv("HERMES_LANGFUSE_TRANSPORT", "https://secret.example/token")
    with caplog.at_level("WARNING", logger=plugin.__name__):
        assert plugin._transport_mode() == "invalid"
    assert "secret.example" not in caplog.text


def test_legacy_mode_uses_only_low_level_api_constructor(monkeypatch):
    plugin = importlib.import_module("langfuse_fleet_plugin")
    monkeypatch.setenv("HERMES_LANGFUSE_TRANSPORT", "legacy")
    monkeypatch.setattr(plugin, "_secret", lambda name: {
        "HERMES_LANGFUSE_PUBLIC_KEY": "pk-lf-1234567890abcdef",
        "HERMES_LANGFUSE_SECRET_KEY": "sk-lf-1234567890abcdef",
    }.get(name, ""))
    api_sentinel = object()
    calls = []

    class Wrapper:
        def __init__(self, api):
            calls.append(("wrapper", api))

    monkeypatch.setattr(plugin, "create_langfuse_api_client", lambda **kwargs: calls.append(("api", kwargs)) or api_sentinel)
    monkeypatch.setattr(plugin, "LegacyIngestionClient", Wrapper)
    monkeypatch.setattr(plugin, "Langfuse", lambda **kwargs: calls.append(("otlp", kwargs)))

    plugin._LANGFUSE_CLIENT = None
    plugin._LANGFUSE_CLIENT_BY_HOME.clear()
    assert isinstance(plugin._build_client(), Wrapper)
    assert calls[0][0] == "api"
    assert calls[0][1]["base_url"] == "https://cloud.langfuse.com"
    assert calls[1] == ("wrapper", api_sentinel)
    assert all(kind != "otlp" for kind, _ in calls)


def test_metadata_only_mode_does_not_log_unused_capture_configuration(monkeypatch, caplog):
    plugin = importlib.import_module("langfuse_fleet_plugin")
    legacy = _legacy_module()
    monkeypatch.setenv("HERMES_LANGFUSE_TRANSPORT", "legacy")
    monkeypatch.setenv("HERMES_LANGFUSE_CAPTURE", "sk-lf-secret-value")
    client = legacy.LegacyIngestionClient(_API())
    with caplog.at_level("WARNING", logger=plugin.__name__):
        assert plugin._capture_content("private prompt") is None
        plugin._start_root_trace(
            "task:opaque", task_id="task", session_id="session", platform="telegram",
            provider="openai", model="gpt-4.1", api_mode="chat",
            messages=[{"role": "user", "content": "private prompt"}], client=client,
        )
    assert "sk-lf-secret-value" not in caplog.text


def test_legacy_tool_span_keeps_name_and_skill_metadata():
    legacy = _legacy_module()
    api = _API()
    client = legacy.LegacyIngestionClient(api)
    trace_id = client.create_trace_id(seed="session-token::turn-token")
    root = client.start_observation(
        trace_context={"trace_id": trace_id, "session_id": "session-token"},
        name="Hermes turn", as_type="chain", metadata={"profile": "default"})
    tool = root.start_observation(
        name="Tool: skill_view", as_type="tool",
        metadata={"tool_name": "skill_view", "tool_call_id": "call-1", "skill": "hermes-cron-ops"})
    tool.end()
    root.end()
    client.flush()
    _wait_for_batches(api, 1)
    span = next(e["body"] for e in _events(api)
                if e["type"] == "span-create" and e["body"].get("name") == "Tool: skill_view")
    assert span["name"] == "Tool: skill_view"
    assert span["metadata"] == {"tool_name": "skill_view", "tool_call_id": "call-1", "skill": "hermes-cron-ops"}


def test_legacy_trace_keeps_profile_name_and_user_id():
    legacy = _legacy_module()
    api = _API()
    client = legacy.LegacyIngestionClient(api)
    trace_id = client.create_trace_id(seed="session-token::turn-token")
    root = client.start_observation(
        trace_context={"trace_id": trace_id, "session_id": "session-token"},
        name="Hermes turn [ragnar]", as_type="chain", metadata={"profile": "default"})
    root.end()
    client.flush()
    _wait_for_batches(api, 1)
    trace = _events(api)[0]["body"]
    assert trace["name"] == "Hermes turn [ragnar]"
    assert trace["userId"] == "ragnar"


def test_legacy_rejects_arbitrary_names_before_spool_and_logs(monkeypatch, caplog, tmp_path):
    legacy = _legacy_module()
    # Keep the events pending so the assertion inspects the actual durable payloads.
    monkeypatch.setattr(legacy._DELIVERY_WORKER, "register", lambda client: None)
    monkeypatch.setattr(legacy._DELIVERY_WORKER, "notify", lambda client: None)
    api = _API()
    spool = legacy.FleetSpool(tmp_path / "names.db")
    client = legacy.LegacyIngestionClient(api, spool=spool)
    private_marker = "private-name-marker@example.test"

    with caplog.at_level("DEBUG", logger=legacy.__name__):
        root = client.start_observation(
            trace_context={}, name=f"Hermes turn [{private_marker}]", as_type="chain")
        root.start_observation(name=f"LLM call {private_marker}", as_type="generation")
        root.start_observation(name=f"Tool: {private_marker}", as_type="tool")

    events = client._spool.claim_batch()
    serialized = repr(events)
    assert [event["body"]["name"] for event in events] == [
        "Hermes turn", "Hermes turn", "Hermes generation", "Hermes tool",
    ]
    assert private_marker not in serialized
    assert private_marker not in caplog.text


@pytest.mark.parametrize("name", [
    "Hermes turn", "Hermes generation", "Hermes tool", "Hermes subagent", "Hermes observation",
    "Hermes turn [ragnar]", "Hermes turn [unknown]", "LLM call 1", "LLM call 999",
    "Tool: terminal", "Tool: skill_view", "Tool: skill_route",
])
def test_legacy_safe_name_accepts_closed_operational_labels(name):
    legacy = _legacy_module()
    assert legacy._safe_label(name) == name


@pytest.mark.parametrize(("label", "as_type", "root", "expected_names"), [
    pytest.param("Hermes turn [fixture.private-profile]", "chain", True,
                 ["Hermes turn", "Hermes turn"], id="profile-shaped-suffix"),
    pytest.param("Tool: sk-test-fixture-only", "tool", False,
                 ["Hermes tool"], id="credential-shaped-tool-suffix"),
    pytest.param("Tool: fixture.private-tool", "tool", False,
                 ["Hermes tool"], id="custom-tool-suffix"),
    pytest.param("Subagent: fixture-private-role", "span", False,
                 ["Hermes subagent"], id="subagent-role-suffix"),
    pytest.param("MoA advisor: fixture-private-advisor", "generation", False,
                 ["MoA advisor"], id="advisor-suffix"),
    pytest.param("LLM call 1000", "generation", False,
                 ["Hermes generation"], id="ordinal-over-limit"),
    pytest.param("LLM call " + "7" * 1000, "generation", False,
                 ["Hermes generation"], id="oversized-ordinal"),
])
def test_legacy_canonicalizes_untrusted_labels_before_spool_and_logs(
        monkeypatch, caplog, tmp_path, label, as_type, root, expected_names):
    legacy = _legacy_module()
    # Keep the rows pending in the real SQLite spool for inspection.
    monkeypatch.setattr(legacy._DELIVERY_WORKER, "register", lambda client: None)
    monkeypatch.setattr(legacy._DELIVERY_WORKER, "notify", lambda client: None)
    spool = legacy.FleetSpool(tmp_path / "names.db")
    client = legacy.LegacyIngestionClient(_API(), spool=spool)

    with caplog.at_level("DEBUG", logger=legacy.__name__):
        if root:
            client.start_observation(trace_context={}, name=label, as_type=as_type)
        else:
            parent = client.start_observation(trace_context={}, name="Hermes turn", as_type="chain")
            parent.start_observation(name=label, as_type=as_type)

    events = spool.claim_batch()
    names = [event["body"]["name"] for event in (events if root else events[2:])]
    assert names == expected_names
    assert all(len(name) <= 80 for name in names)
    assert label not in caplog.text
    suffix = label.rsplit(" ", 1)[-1].strip("[]")
    if not suffix.isdecimal():  # Short numbers can occur in unrelated IDs or timestamps.
        assert suffix not in repr(events)
        assert suffix not in caplog.text


def test_legacy_full_capture_includes_trace_io(monkeypatch):
    monkeypatch.setenv("HERMES_LANGFUSE_CAPTURE", "full")
    legacy = _legacy_module()
    api = _API()
    client = legacy.LegacyIngestionClient(api)
    trace_id = client.create_trace_id(seed="session-token::turn-token")
    root = client.start_observation(
        trace_context={"trace_id": trace_id, "session_id": "session-token"},
        name="Hermes turn [ragnar]", as_type="chain",
        input={"role": "user", "content": "hola"}, metadata={"profile": "default"})
    root.set_trace_io(input={"role": "user", "content": "hola"})
    gen = root.start_observation(name="Hermes generation", as_type="generation",
                                 input={"messages": [{"role": "user", "content": "hola"}]}, metadata={})
    gen.update(output={"content": "respuesta"})
    gen.end()
    root.set_trace_io(output={"content": "respuesta"})
    root.end()
    client.flush()
    _wait_for_batches(api, 1)
    events = _events(api)
    trace = events[0]["body"]
    assert trace["input"] == {"role": "user", "content": "hola"}
    assert trace["userId"] == "ragnar"
    trace_updates = [e["body"] for e in events if e["type"] == "trace-update"]
    assert any(u.get("output") == {"content": "respuesta"} for u in trace_updates)
    gen_create = next(e["body"] for e in events if e["type"] == "generation-create")
    assert gen_create["input"] == {"messages": [{"role": "user", "content": "hola"}]}
    gen_update = next(e["body"] for e in events if e["type"] == "generation-update" and "output" in e["body"])
    assert gen_update["output"] == {"content": "respuesta"}
