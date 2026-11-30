"""Fleet projection contracts, isolated from transports and Hermes turn state."""

from decimal import Decimal
from types import SimpleNamespace

import pytest


_PATHS = {
    "anthropic": ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"),
    "codex": ("input_tokens", "output_tokens", "input_tokens_details.cached_tokens", "input_tokens_details.cache_write_tokens"),
    "chat": ("prompt_tokens", "completion_tokens", "prompt_tokens_details.cached_tokens", "prompt_tokens_details.cache_write_tokens"),
    "openrouter": ("prompt_tokens", "completion_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"),
    "deepseek": ("prompt_tokens", "completion_tokens", "prompt_cache_hit_tokens", None),
    "kimi": ("prompt_tokens", "completion_tokens", "cached_tokens", None),
}
_DIMENSIONS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
_ROUTES = (
    ("anthropic", "anthropic_messages", "anthropic"),
    ("openai-codex", "codex_responses", "codex"),
    ("openai", "chat_completions", "chat"),
    ("openrouter", "chat_completions", "openrouter"),
    ("deepseek", "chat_completions", "deepseek"),
    ("kimi-for-coding", "chat_completions", "kimi"),
    ("moonshot", "chat_completions", "kimi"),
    ("vercel", "chat_completions", "chat"),
    ("cline", "chat_completions", "chat"),
    ("lmstudio", "chat_completions", "chat"),
    ("custom", "chat_completions", "chat"),
)
_ABSENT = object()
_VALUES = (
    (37, "reported", 37),
    (0, "reported", 0),
    (_ABSENT, "unavailable", None),
    (-1, "invalid", None),
    (True, "invalid", None),
    ("9", "invalid", None),
    ([], "invalid", None),
    (None, "invalid", None),
    (1.5, "invalid", None),
    (float("nan"), "invalid", None),
    (float("inf"), "invalid", None),
    (float("-inf"), "invalid", None),
)


def _wire_value(path, value):
    if path is None or value is _ABSENT:
        return {}
    head, _, tail = path.partition(".")
    return {head: {tail: value} if tail else value}


def _as_attributes(value):
    if isinstance(value, dict):
        return SimpleNamespace(**{k: _as_attributes(v) for k, v in value.items()})
    return value


def test_usage_projection_rejects_counts_outside_exact_json_integer_range():
    from langfuse_fleet_plugin.telemetry import project_usage

    projected = project_usage({
        "input_tokens": 9007199254740991,
        "output_tokens": 9007199254740992,
        "cache_read_tokens": Decimal("1e5000"),
    }, source="presence_summary")

    assert (projected.input_tokens.status, projected.input_tokens.value) == ("reported", 9007199254740991)
    assert (projected.output_tokens.status, projected.output_tokens.value) == ("invalid", None)
    assert (projected.cache_read_tokens.status, projected.cache_read_tokens.value) == ("invalid", None)


@pytest.mark.parametrize("provider,mode,shape", _ROUTES)
@pytest.mark.parametrize("dim", _DIMENSIONS)
@pytest.mark.parametrize("raw_container", ["mapping", "attributes"])
@pytest.mark.parametrize("value,status,expected", _VALUES)
def test_raw_route_value_matrix(provider, mode, shape, dim, raw_container, value, status, expected):
    from langfuse_fleet_plugin.telemetry import project_usage

    path = _PATHS[shape][_DIMENSIONS.index(dim)]
    raw = _wire_value(path, value)
    if path is None:
        # This spelling means a write on some other APIs, not on native DeepSeek/Kimi.
        raw = _wire_value("cache_creation_input_tokens", value)
        status, expected = "unavailable", None
    if raw_container == "attributes":
        raw = _as_attributes(raw)

    projected = project_usage(raw, source="response_usage", provider=provider, api_mode=mode)

    result = getattr(projected, dim)
    assert (result.status, result.value) == (status, expected)
    assert projected.source == "response_usage"


@pytest.mark.parametrize("dim", _DIMENSIONS)
@pytest.mark.parametrize("source", ["presence_summary", "hermes_summary"])
@pytest.mark.parametrize("value,status,expected", _VALUES)
def test_canonical_summary_value_matrix(dim, source, value, status, expected):
    from langfuse_fleet_plugin.telemetry import project_usage

    usage = {} if value is _ABSENT else {dim: value}
    projected = project_usage(usage, source=source)
    result = getattr(projected, dim)

    if source == "hermes_summary" and status == "reported" and expected == 0:
        status, expected = "unavailable", None
    assert (result.status, result.value) == (status, expected)
    assert projected.source == source


@pytest.mark.parametrize(
    "provider,mode,raw,expected",
    [
        ("anthropic", "anthropic_messages",
         {"input_tokens": 100, "cache_read_input_tokens": 30, "cache_creation_input_tokens": 10}, (100, 30, 10)),
        ("openai-codex", "codex_responses",
         {"input_tokens": 100, "input_tokens_details": {"cached_tokens": 30, "cache_creation_tokens": 10}}, (60, 30, 10)),
        ("openrouter", "chat_completions",
         {"prompt_tokens": 100, "prompt_tokens_details": {"cached_tokens": 30, "cache_creation_input_tokens": 10}},
         (60, 30, 10)),
        ("openrouter", "chat_completions",
         {"prompt_tokens": 100, "prompt_tokens_details": {"cached_tokens": 0}, "cache_read_input_tokens": 30},
         (100, 0, None)),
        ("openai", "chat_completions",
         {"prompt_tokens": 10, "prompt_tokens_details": {"cached_tokens": 11}}, (None, 11, None)),
        ("openai", "chat_completions",
         {"prompt_tokens": 10, "prompt_tokens_details": {"cached_tokens": True}}, (None, None, None)),
        ("vercel", "chat_completions",
         {"prompt_tokens": 100, "cache_read_input_tokens": 30, "cache_creation_input_tokens": 10},
         (100, None, None)),
        ("cline", "chat_completions",
         {"prompt_tokens": 100, "cache_read_input_tokens": 30, "cache_creation_input_tokens": 10},
         (100, None, None)),
        ("deepseek", "unverified-mode",
         {"prompt_tokens": 100, "completion_tokens": 10}, (None, None, None)),
        ("custom", "chat_completions", {"input_tokens": 80, "output_tokens": 20}, (80, None, None)),
    ],
)
def test_cache_direction_and_input_semantics(provider, mode, raw, expected):
    from langfuse_fleet_plugin.telemetry import project_usage

    usage = project_usage(raw, source="response_usage", provider=provider, api_mode=mode)
    assert (usage.input_tokens.value, usage.cache_read_tokens.value, usage.cache_write_tokens.value) == expected


@pytest.mark.parametrize(
    "estimate,status,amount",
    [(Decimal("0.001"), "reported", Decimal("0.001")),
     (0, "reported", 0), (None, "unavailable", None), (-1, "invalid", None),
     (False, "invalid", None), ("1.5", "invalid", None), ({}, "invalid", None),
     (Decimal("NaN"), "invalid", None), (float("inf"), "invalid", None),
     (float("-inf"), "invalid", None)],
)
def test_explicit_hermes_estimate_numeric_contract(estimate, status, amount):
    from langfuse_fleet_plugin.telemetry import project_hermes_estimate

    result = project_hermes_estimate(estimate)
    assert (result.status, result.value) == (status, amount)


def test_numeric_parent_is_not_a_numeric_cache_detail():
    from langfuse_fleet_plugin.telemetry import project_usage

    result = project_usage(
        {"prompt_tokens": 30, "prompt_tokens_details": 4},
        source="response_usage", provider="openai", api_mode="chat_completions",
    )
    assert (result.cache_read_tokens.status, result.cache_read_tokens.value) == ("invalid", None)
    assert (result.cache_write_tokens.status, result.cache_write_tokens.value) == ("invalid", None)
    assert result.input_tokens.value is None


@pytest.mark.parametrize("source", ["presence_summary", "hermes_summary"])
@pytest.mark.parametrize(
    "summary,status,value",
    [
        ({"completion_tokens": 7}, "reported", 7),
        ({"output_tokens": 3, "completion_tokens": 7}, "reported", 3),
        ({"output_tokens": 0, "completion_tokens": 7}, "reported", 0),
        ({"output_tokens": False, "completion_tokens": 7}, "invalid", None),
        ({"output_tokens": None, "completion_tokens": 7}, "invalid", None),
        ({"completion_tokens": 0}, "reported", 0),
        ({"completion_tokens": -1}, "invalid", None),
    ],
)
def test_completion_alias_only_fills_absent_canonical_output(source, summary, status, value):
    from langfuse_fleet_plugin.telemetry import project_usage

    projected = project_usage(summary, source=source).output_tokens
    if source == "hermes_summary" and value == 0:
        status, value = "unavailable", None
    assert (projected.status, projected.value) == (status, value)
