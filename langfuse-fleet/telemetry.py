"""Content-free identity and usage projections for the fleet plugin."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Any, Generic, Literal, TypeVar

UsageSource = Literal["response_usage", "presence_summary", "hermes_summary", "unavailable"]
MetricStatus = Literal["reported", "unavailable", "invalid"]
_Number = TypeVar("_Number", int, Decimal)
_MAX_USAGE_COUNT = 2**53 - 1  # Exact in the destination's JavaScript number type.
_STANDARD_USAGE_FIELDS = ("input_tokens", "output_tokens")
_DETAIL_USAGE_FIELDS = ("cache_read_tokens", "cache_write_tokens", "reasoning_tokens")
_IDENTIFIER = re.compile(r"^[A-Za-z0-9_.:/@+-]{1,128}$")
_SECRET_START = r"(?:pk-lf-|sk-lf-|sk-|pk_|sk_|gh[pousr]_|github_pat_|xox[baprs]-|bearer\s)"
_SECRET_PREFIX = re.compile(rf"(?i)^{_SECRET_START}")
_IDENTITY_SECRET = re.compile(rf"(?i)(?:^|[.:/+_-]){_SECRET_START}")


def _identifier(value: Any) -> str | None:
    if (isinstance(value, str) and _IDENTIFIER.fullmatch(value)
            and not _SECRET_PREFIX.search(value)
            and not re.search(r"(?i)(password|secret|api[_-]?key|token=)", value)):
        return value
    return None


def _identity_label(value: Any) -> str | None:
    safe = _identifier(value)
    # Provider/model labels need neither credentials embedded in a namespace
    # nor an email address, URL, or absolute/network path.
    return safe if (safe and "@" not in safe and "://" not in safe
                    and not safe.startswith("/") and not _IDENTITY_SECRET.search(safe)) else None


@dataclass(frozen=True)
class Metric(Generic[_Number]):
    status: MetricStatus
    value: _Number | None = None


_UNAVAILABLE = Metric("unavailable")
_INVALID = Metric("invalid")


@dataclass(frozen=True)
class Usage:
    source: UsageSource
    input_tokens: Metric[int] = _UNAVAILABLE
    output_tokens: Metric[int] = _UNAVAILABLE
    cache_read_tokens: Metric[int] = _UNAVAILABLE
    cache_write_tokens: Metric[int] = _UNAVAILABLE
    reasoning_tokens: Metric[int] = _UNAVAILABLE

    def metadata(self) -> dict[str, str]:
        """Diagnostics shared by both transports; only known counts get values."""
        result: dict[str, str] = {"hermes_usage_source": self.source}
        for field in (*_STANDARD_USAGE_FIELDS, *_DETAIL_USAGE_FIELDS):
            metric = getattr(self, field)
            result[f"hermes_{field}_status"] = metric.status
            if field in _DETAIL_USAGE_FIELDS and metric.value is not None:
                result[f"hermes_{field}"] = str(metric.value)
        return result


_ABSENT = object()
_MALFORMED = object()
_ANTHROPIC = (
    ("input_tokens",), ("output_tokens",), ("cache_read_input_tokens",), ("cache_creation_input_tokens",),
)
_CODEX = (
    ("input_tokens",), ("output_tokens",), ("input_tokens_details.cached_tokens",),
    ("input_tokens_details.cache_write_tokens", "input_tokens_details.cache_creation_tokens"),
)
_CHAT = (
    ("prompt_tokens",), ("completion_tokens",), ("prompt_tokens_details.cached_tokens",),
    ("prompt_tokens_details.cache_write_tokens",),
)


def _raw_paths(provider: str, mode: str) -> tuple[tuple[str, ...], ...]:
    """Aliases require evidence on the route that provided the response."""
    if mode == "anthropic_messages":
        return _ANTHROPIC
    if mode == "codex_responses":
        return _CODEX

    prompt, output, read, write = _CHAT
    if provider == "openrouter":
        read += ("cache_read_input_tokens",)
        write += ("prompt_tokens_details.cache_creation_input_tokens", "cache_creation_input_tokens")
    elif provider == "deepseek":
        read += ("prompt_cache_hit_tokens",)
        write = ()
    elif provider in {"kimi", "kimi-for-coding", "kimi-coding", "kimi-coding-cn", "moonshot"}:
        read += ("cached_tokens",)
        write = ()
    elif provider in {"custom", "lmstudio"}:
        prompt += ("input_tokens",)
        output += ("output_tokens",)
    return prompt, output, read, write


def _at(usage: Any, *paths: str) -> Any:
    for path in paths:
        value = usage
        for key in path.split("."):
            if value is None or value is _ABSENT:
                value = _ABSENT
                break
            if isinstance(value, Mapping):
                value = value.get(key, _ABSENT)
            elif isinstance(value, (str, int, float, Decimal, list, tuple)):
                return _MALFORMED
            else:
                value = getattr(value, key, _ABSENT)
        if value is not _ABSENT:
            return value
    return _ABSENT


def _nonnegative_decimal(value: Any) -> Decimal | None:
    if type(value) not in (int, float, Decimal):
        return None
    number = Decimal(str(value)) if type(value) is float else Decimal(value)
    return number if number.is_finite() and number >= 0 else None


def _count(value: Any, *, implicit_zero: bool = False) -> Metric[int]:
    if value is _ABSENT:
        return _UNAVAILABLE
    number = _nonnegative_decimal(value)
    if number is None or number > _MAX_USAGE_COUNT or number != number.to_integral_value():
        return _INVALID
    if implicit_zero and not number:
        return _UNAVAILABLE
    return Metric("reported", int(number))


def project_hermes_estimate(value: Any) -> Metric[Decimal]:
    """Only an explicitly supplied Hermes estimate belongs at this seam."""
    if value is None:
        return _UNAVAILABLE
    number = _nonnegative_decimal(value)
    return _INVALID if number is None else Metric("reported", number)


def project_usage(usage: Any, *, source: UsageSource, provider: str = "", api_mode: str = "") -> Usage:
    """Normalize available field evidence without inheriting Hermes' default zeros."""
    if usage is None or source == "unavailable":
        return Usage("unavailable")
    if source in ("hermes_summary", "presence_summary"):
        if not isinstance(usage, Mapping):
            return Usage(source)
        # The API hook summary strips raw_usage after normalize_usage. It
        # cannot distinguish a default zero from an explicit upstream zero.
        return Usage(source, **{
            field: _count(
                _at(usage, field, "completion_tokens") if field == "output_tokens" else _at(usage, field),
                implicit_zero=source == "hermes_summary",
            )
            for field in (*_STANDARD_USAGE_FIELDS, *_DETAIL_USAGE_FIELDS)
        })

    route = provider.strip().lower() if isinstance(provider, str) else ""
    mode = api_mode.strip().lower() if isinstance(api_mode, str) else ""
    mode = mode or ("anthropic_messages" if route == "anthropic" else "chat_completions")
    if mode not in {"anthropic_messages", "codex_responses", "chat_completions"}:
        return Usage(source)
    prompt, output, read, write = (_count(_at(usage, *paths)) for paths in _raw_paths(route, mode))
    reasoning_path = ("completion_tokens_details" if mode == "chat_completions" else "output_tokens_details")
    reasoning = _count(_at(usage, f"{reasoning_path}.reasoning_tokens"))
    if mode != "anthropic_messages" and prompt.value is not None:
        if "invalid" in (read.status, write.status):
            prompt = _UNAVAILABLE
        elif prompt.value < (read.value or 0) + (write.value or 0):
            prompt = _INVALID  # do not reinterpret Hermes' clamp as an explicit zero
        else:
            from agent.usage_pricing import normalize_usage

            # Use Hermes' inclusive-prompt accounting, but only with validated
            # selected fields so alias fallback cannot overwrite an explicit zero.
            total, details = (("input_tokens", "input_tokens_details") if mode == "codex_responses"
                              else ("prompt_tokens", "prompt_tokens_details"))
            canonical = normalize_usage({
                total: prompt.value,
                details: {"cached_tokens": read.value, "cache_write_tokens": write.value},
            }, api_mode=mode)
            prompt = Metric("reported", canonical.input_tokens)
    return Usage(source, prompt, output, read, write, reasoning)


@dataclass(frozen=True)
class GenerationIdentity:
    provider_requested: str | None = None
    model_requested: str | None = None
    provider_effective: str | None = None
    model_effective: str | None = None
    model_effective_source: str | None = None

    @classmethod
    def from_request(cls, provider: Any, model: Any, request: Any) -> GenerationIdentity:
        dispatched = _identity_label(_at(request, "body.model"))
        return cls(_identity_label(provider), _identity_label(model), model_effective=dispatched,
                   model_effective_source="request_body" if dispatched else None)

    def from_response(self, response: Any, response_model: Any) -> GenerationIdentity:
        # post_api_request names this explicitly in the sanitized summary; a
        # legacy raw response object may carry the original provider attribute.
        provider_path = "upstream_provider" if isinstance(response, Mapping) else "provider"
        provider = _identity_label(_at(response, provider_path))
        model = _identity_label(response_model) or _identity_label(_at(response, "model"))
        return replace(
            self, provider_effective=provider, model_effective=model or self.model_effective,
            model_effective_source="response_model" if model else self.model_effective_source,
        )

    def metadata(self) -> dict[str, str]:
        result = {}
        for field, source in (
            ("provider_requested", "request_hook_route"),
            ("model_requested", "request_hook_model"),
            ("provider_effective", "response_upstream"),
            ("model_effective", self.model_effective_source),
        ):
            if (value := getattr(self, field)) and source:
                result[f"hermes_{field}"] = value
                result[f"hermes_{field}_source"] = source
        for field, value in (
            ("provider", self.provider_effective or self.provider_requested),
            ("model", self.model_effective or self.model_requested),
        ):
            if value:
                result[field] = value
        return result
