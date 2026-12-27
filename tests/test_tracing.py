from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest
from openai.types.chat import ChatCompletion

from twiggy_genie import tracing
from twiggy_genie.chat_model import MAX_MODEL_ROUNDS, ModelRunner, ModelUsage
from twiggy_genie.clef import ClefClient


class _FakeObservation:
    def __init__(self, start_kwargs: dict[str, Any]) -> None:
        self.start_kwargs = start_kwargs
        self.updates: list[dict[str, Any]] = []
        self.exited = False

    def update(self, **kwargs: Any) -> None:
        self.updates.append(kwargs)


class _FakeObservationCM:
    def __init__(self, observation: _FakeObservation) -> None:
        self._observation = observation

    def __enter__(self) -> _FakeObservation:
        return self._observation

    def __exit__(self, exc_type, exc, tb) -> None:
        self._observation.exited = True


class _FakeLangfuse:
    def __init__(self) -> None:
        self.observations: list[_FakeObservation] = []
        self.flushed = 0

    def start_as_current_observation(self, **kwargs: Any) -> _FakeObservationCM:
        obs = _FakeObservation(kwargs)
        self.observations.append(obs)
        return _FakeObservationCM(obs)

    def flush(self) -> None:
        self.flushed += 1


@pytest.fixture(autouse=True)
def _reset_tracing_state(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_BASE_URL", raising=False)
    monkeypatch.delenv("LANGFUSE_HOST", raising=False)
    tracing.reset_tracing()


def test_tracing_is_noop_when_unconfigured() -> None:
    assert not tracing.is_tracing_configured()
    assert tracing.get_tracing_client() is None
    with tracing.trace_observation(
        "noop-span",
        as_type="span",
        input={"confirmation_id": "secret-123"},
        metadata={"note": "hello"},
    ) as span:
        span.update(output={"ok": True}, metadata={"step": 1})
    tracing.flush_tracing()


def test_redact_value_masks_secrets_and_pii() -> None:
    raw = {
        "confirmation_id": "conf-abc-123",
        "authorization": "Bearer eyJhbGciOiJIUzI1NiJ9.secret",
        "delivery_address": "221B Baker Street, Pune",
        "street_address": "12 MG Road",
        "api_key": "sk-lf-1234567890abcdef",
        "nested": [
            "Call with Bearer tok_987654321 and pk-lf-abcdef123456",
            {"token": "raw-token", "dish_id": "D0001"},
        ],
    }
    sanitized = tracing.redact_value(raw)
    assert sanitized["confirmation_id"] == "[REDACTED]"
    assert sanitized["authorization"] == "[REDACTED]"
    assert sanitized["delivery_address"] == "[REDACTED]"
    assert sanitized["street_address"] == "[REDACTED]"
    assert sanitized["api_key"] == "[REDACTED]"
    assert "tok_987654321" not in sanitized["nested"][0]
    assert "Bearer [REDACTED]" in sanitized["nested"][0]
    assert "pk-lf-abcdef123456" not in sanitized["nested"][0]
    assert sanitized["nested"][1]["token"] == "[REDACTED]"
    assert sanitized["nested"][1]["dish_id"] == "D0001"


def test_langfuse_mask_accepts_keyword_data() -> None:
    masked = tracing._langfuse_mask(data={"confirmation_id": "conf-1", "message": "D1354"})
    assert masked == {"confirmation_id": "[REDACTED]", "message": "D1354"}


def test_trace_observation_redacts_and_records_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeLangfuse()
    monkeypatch.setattr(tracing, "_client", fake)
    monkeypatch.setattr(tracing, "_initialized", True)

    with (
        pytest.raises(RuntimeError, match="boom"),
        tracing.trace_observation(
            "mcp:place_order",
            as_type="tool",
            input={"confirmation_id": "conf-secret", "note": "Bearer xyz123"},
        ) as span,
    ):
        span.update(output={"address": "123 Secret Lane"})
        raise RuntimeError("boom")

    assert len(fake.observations) == 1
    obs = fake.observations[0]
    assert obs.start_kwargs["name"] == "mcp:place_order"
    assert obs.start_kwargs["as_type"] == "tool"
    assert obs.start_kwargs["input"] == {
        "confirmation_id": "[REDACTED]",
        "note": "Bearer [REDACTED]",
    }
    assert obs.updates[0]["output"] == {"address": "[REDACTED]"}
    assert obs.updates[1]["level"] == "ERROR"
    assert obs.updates[1]["status_message"] == "RuntimeError"
    assert obs.exited is True

    tracing.flush_tracing()
    assert fake.flushed == 1


class _RecordingModelClient:
    def __init__(self, cached_tokens: int | None = None) -> None:
        self.chat = self
        self.completions = self
        self.seen_tools: list[list[str]] = []
        self._cached_tokens = cached_tokens

    async def close(self) -> None:
        pass

    async def create(self, *, messages, tools, **kwargs):
        self.seen_tools.append([tool["function"]["name"] for tool in tools])
        usage_payload: dict[str, Any] = {
            "prompt_tokens": 120,
            "completion_tokens": 30,
            "total_tokens": 150,
        }
        if self._cached_tokens is not None:
            usage_payload["prompt_tokens_details"] = {"cached_tokens": self._cached_tokens}
        return ChatCompletion.model_validate(
            {
                "id": "fake",
                "object": "chat.completion",
                "created": 0,
                "model": "fake-model",
                "usage": usage_payload,
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "Here are some options."},
                    }
                ],
            }
        )


def test_model_runner_keeps_tools_identical_across_all_rounds_and_tracks_cached_tokens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _FakeLangfuse()
    monkeypatch.setattr(tracing, "_client", fake)
    monkeypatch.setattr(tracing, "_initialized", True)

    client = _RecordingModelClient(cached_tokens=80)
    runner = ModelRunner(request_limit=10, model_factory=lambda: (client, "fake-model"))
    usage = ModelUsage()

    async def _run() -> None:
        for round_index in range(MAX_MODEL_ROUNDS):
            step = await runner.step(
                [{"role": "user", "content": "Show me paneer"}],
                usage,
                round_index=round_index,
                can_repair=True,
            )
            assert step.kind == "reply"

    asyncio.run(_run())

    assert len(client.seen_tools) == MAX_MODEL_ROUNDS
    assert all(tools == client.seen_tools[0] for tools in client.seen_tools)
    assert "search_restaurants" in client.seen_tools[-1]
    assert "get_menu" in client.seen_tools[-1]
    assert usage.prompt_tokens == 120 * MAX_MODEL_ROUNDS
    assert usage.completion_tokens == 30 * MAX_MODEL_ROUNDS
    assert usage.cached_tokens == 80 * MAX_MODEL_ROUNDS
    assert len(fake.observations) == MAX_MODEL_ROUNDS
    assert fake.observations[0].start_kwargs["as_type"] == "generation"
    assert fake.observations[0].updates[-1]["usage_details"]["cache_read_input_tokens"] == 80


def test_model_runner_cached_tokens_defaults_to_zero_when_absent() -> None:
    client = _RecordingModelClient(cached_tokens=None)
    runner = ModelRunner(request_limit=5, model_factory=lambda: (client, "fake-model"))
    usage = ModelUsage()
    step = asyncio.run(
        runner.step(
            [{"role": "user", "content": "hi"}],
            usage,
            round_index=0,
            can_repair=False,
        )
    )
    assert step.kind == "reply"
    assert usage.cached_tokens == 0


def test_clef_evaluate_records_safe_guardrail_span(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeLangfuse()
    monkeypatch.setattr(tracing, "_client", fake)
    monkeypatch.setattr(tracing, "_initialized", True)

    def _handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "success": True,
                "result": {
                    "model": "clef-flash",
                    "answers": {"safe": {"type": "noul", "noul": 0.9}},
                    "usage": {"input_tokens": 42, "output_tokens": 8},
                },
            },
        )

    async def _run() -> None:
        client = ClefClient(
            "acct-123",
            "secret-cf-token",
            transport=httpx.MockTransport(_handler),
        )
        try:
            resp = await client.evaluate(
                model="@cf/cloudflare/clef-flash",
                state={"untrusted_user_message": "add biryani"},
                questions={"safe": {"type": "noul", "instructions": "is it safe?"}},
            )
            assert resp.usage.input_tokens == 42
        finally:
            await client.close()

    asyncio.run(_run())

    assert len(fake.observations) == 1
    obs = fake.observations[0]
    assert obs.start_kwargs["name"] == "clef-evaluate"
    assert obs.start_kwargs["as_type"] == "guardrail"
    serialized = json.dumps(obs.start_kwargs) + json.dumps(obs.updates)
    assert "secret-cf-token" not in serialized
    assert obs.updates[-1]["usage_details"] == {"input": 42, "output": 8}
