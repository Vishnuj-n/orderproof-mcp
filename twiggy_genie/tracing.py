from __future__ import annotations

import logging
import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from os import environ
from typing import Any, Literal

logger = logging.getLogger(__name__)

ObservationType = Literal[
    "span", "agent", "tool", "chain", "retriever", "evaluator", "guardrail", "generation", "embedding"
]

_REDACTED = "[REDACTED]"
_SENSITIVE_KEYS = frozenset(
    {
        "authorization",
        "bearer",
        "token",
        "access_token",
        "api_key",
        "secret",
        "secret_key",
        "public_key",
        "password",
        "confirmation_id",
        "address",
        "street_address",
        "delivery_address",
        "delivery_destination",
        "phone",
        "email",
    }
)
_BEARER_RE = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]+")
_KEY_RE = re.compile(r"\b(?:sk|pk)-(?:lf-)?[A-Za-z0-9_-]{8,}\b")

_client: Any | None = None
_initialized = False


def redact_value(value: Any, _depth: int = 0) -> Any:
    """Recursively redact secrets, tokens, confirmation IDs, and address fields."""
    if _depth > 8:
        return "[TRUNCATED]"
    if isinstance(value, str):
        redacted = _BEARER_RE.sub(f"Bearer {_REDACTED}", value)
        return _KEY_RE.sub(_REDACTED, redacted)
    if isinstance(value, Mapping):
        sanitized: dict[str, Any] = {}
        for key, item in value.items():
            key_str = str(key)
            if key_str.casefold() in _SENSITIVE_KEYS:
                sanitized[key_str] = _REDACTED
            else:
                sanitized[key_str] = redact_value(item, _depth + 1)
        return sanitized
    if isinstance(value, list):
        return [redact_value(item, _depth + 1) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_value(item, _depth + 1) for item in value)
    return value


def _langfuse_mask(*, data: Any, **_: Any) -> Any:
    """Adapt ``redact_value`` to Langfuse's ``MaskFunction(data=...)`` protocol."""
    return redact_value(data)


def is_tracing_configured() -> bool:
    """Return True only when both Langfuse keys are configured in the environment."""
    return bool(
        environ.get("LANGFUSE_PUBLIC_KEY", "").strip()
        and environ.get("LANGFUSE_SECRET_KEY", "").strip()
    )


def get_tracing_client() -> Any | None:
    """Lazily initialize and return the Langfuse client when configured, else None."""
    global _client, _initialized
    if _initialized:
        return _client
    _initialized = True
    public_key = environ.get("LANGFUSE_PUBLIC_KEY", "").strip()
    secret_key = environ.get("LANGFUSE_SECRET_KEY", "").strip()
    if not public_key or not secret_key:
        _client = None
        return None
    base_url = (
        environ.get("LANGFUSE_BASE_URL", "").strip()
        or environ.get("LANGFUSE_HOST", "").strip()
        or None
    )
    try:
        from langfuse import Langfuse

        kwargs: dict[str, Any] = {
            "public_key": public_key,
            "secret_key": secret_key,
            "mask": _langfuse_mask,
        }
        if base_url:
            kwargs["base_url"] = base_url
        _client = Langfuse(**kwargs)
    except Exception:
        logger.debug("Langfuse initialization failed; tracing disabled", exc_info=True)
        _client = None
    return _client


def flush_tracing() -> None:
    """Flush pending Langfuse spans if the client was initialized."""
    if _client is None:
        return
    try:
        _client.flush()
    except Exception:
        logger.debug("Langfuse flush failed", exc_info=True)


def reset_tracing() -> None:
    """Reset cached tracing state (primarily for tests)."""
    global _client, _initialized
    _client = None
    _initialized = False


class _SpanProxy:
    """Safe wrapper around a Langfuse observation that redacts updates."""

    def __init__(self, observation: Any | None = None) -> None:
        self._observation = observation

    def update(
        self,
        *,
        input: Any | None = None,
        output: Any | None = None,
        metadata: Mapping[str, Any] | None = None,
        level: Literal["DEBUG", "DEFAULT", "WARNING", "ERROR"] | None = None,
        status_message: str | None = None,
        model: str | None = None,
        usage_details: dict[str, int] | None = None,
    ) -> None:
        if self._observation is None:
            return
        kwargs: dict[str, Any] = {}
        if input is not None:
            kwargs["input"] = redact_value(input)
        if output is not None:
            kwargs["output"] = redact_value(output)
        if metadata is not None:
            kwargs["metadata"] = redact_value(metadata)
        if level is not None:
            kwargs["level"] = level
        if status_message is not None:
            kwargs["status_message"] = redact_value(status_message)
        if model is not None:
            kwargs["model"] = model
        if usage_details is not None:
            kwargs["usage_details"] = dict(usage_details)
        if not kwargs:
            return
        try:
            self._observation.update(**kwargs)
        except Exception:
            logger.debug("Langfuse observation update failed", exc_info=True)


_NOOP_SPAN = _SpanProxy(None)


@contextmanager
def trace_observation(
    name: str,
    *,
    as_type: ObservationType = "span",
    input: Any | None = None,
    metadata: Mapping[str, Any] | None = None,
    version: str | None = None,
    model: str | None = None,
) -> Iterator[_SpanProxy]:
    """Open a redacted Langfuse observation, or yield a no-op proxy when unconfigured."""
    client = get_tracing_client()
    if client is None:
        yield _NOOP_SPAN
        return
    kwargs: dict[str, Any] = {"name": name, "as_type": as_type}
    if input is not None:
        kwargs["input"] = redact_value(input)
    if metadata is not None:
        kwargs["metadata"] = redact_value(metadata)
    if version is not None:
        kwargs["version"] = version
    if model is not None:
        kwargs["model"] = model
    try:
        cm = client.start_as_current_observation(**kwargs)
        observation = cm.__enter__()
    except Exception:
        logger.debug("Langfuse observation start failed", exc_info=True)
        yield _NOOP_SPAN
        return
    proxy = _SpanProxy(observation)
    try:
        yield proxy
    except Exception as exc:
        proxy.update(level="ERROR", status_message=type(exc).__name__)
        cm.__exit__(type(exc), exc, exc.__traceback__)
        raise
    else:
        cm.__exit__(None, None, None)
