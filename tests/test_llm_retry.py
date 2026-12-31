from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx
import pytest
from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    BadRequestError,
    RateLimitError,
)

from tests.helpers import text_completion
from twiggy_genie.chat_model import ModelRunner, ModelUsage
from twiggy_genie.llm import DEFAULT_MAX_RETRIES, create_fallback_model_client


def _request() -> httpx.Request:
    return httpx.Request("POST", "https://example.test/openai/v1/chat/completions")


def _status_error(status_code: int) -> APIStatusError:
    response = httpx.Response(status_code, request=_request())
    if status_code == 429:
        return RateLimitError("rate limited", response=response, body=None)
    if status_code == 400:
        return BadRequestError("bad request", response=response, body=None)
    return APIStatusError(f"http {status_code}", response=response, body=None)


class _SequenceModel:
    def __init__(self, outcomes: list[object]) -> None:
        self._outcomes = list(outcomes)
        self.calls: list[dict[str, object]] = []
        self.closed = False
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    async def _create(self, **kwargs):
        self.calls.append(kwargs)
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    async def close(self) -> None:
        self.closed = True


def test_create_fallback_model_client_disabled_when_unset(tmp_path, monkeypatch):
    monkeypatch.delenv("LLM_FALLBACK_MODEL", raising=False)
    monkeypatch.delenv("LLM_FALLBACK_API_KEY", raising=False)
    monkeypatch.delenv("LLM_FALLBACK_BASE_URL", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text(
        "LLM_BASE_URL=https://primary.test/v1/\n"
        "LLM_API_KEY=primary-key\n"
        "LLM_MODEL=primary-model\n",
        encoding="utf-8",
    )
    assert create_fallback_model_client(env_file) is None


def test_create_fallback_model_client_inherits_and_overrides(tmp_path, monkeypatch):
    monkeypatch.delenv("LLM_FALLBACK_MODEL", raising=False)
    monkeypatch.delenv("LLM_FALLBACK_API_KEY", raising=False)
    monkeypatch.delenv("LLM_FALLBACK_BASE_URL", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text(
        "LLM_BASE_URL=https://primary.test/v1/\n"
        "LLM_API_KEY=primary-key\n"
        "LLM_MODEL=primary-model\n"
        "LLM_FALLBACK_MODEL=fallback-model\n",
        encoding="utf-8",
    )
    inherited = create_fallback_model_client(env_file)
    assert inherited is not None
    client, model_name = inherited
    assert model_name == "fallback-model"
    assert str(client.base_url) == "https://primary.test/v1/"
    assert client.api_key == "primary-key"
    assert client.max_retries == DEFAULT_MAX_RETRIES == 0

    env_file.write_text(
        "LLM_BASE_URL=https://primary.test/v1/\n"
        "LLM_API_KEY=primary-key\n"
        "LLM_MODEL=primary-model\n"
        "LLM_FALLBACK_MODEL=fallback-model\n"
        "LLM_FALLBACK_API_KEY=fallback-key\n"
        "LLM_FALLBACK_BASE_URL=https://fallback.test/v1/\n",
        encoding="utf-8",
    )
    overridden = create_fallback_model_client(env_file)
    assert overridden is not None
    client2, model_name2 = overridden
    assert model_name2 == "fallback-model"
    assert str(client2.base_url) == "https://fallback.test/v1/"
    assert client2.api_key == "fallback-key"
    assert client2.max_retries == 0


@pytest.mark.parametrize("status_code", [429, 503])
def test_transient_status_error_retries_once_and_counts_budget(status_code):
    model = _SequenceModel([_status_error(status_code), text_completion("recovered")])
    runner = ModelRunner(request_limit=2, model_factory=lambda: (model, "primary-model"))
    usage = ModelUsage()

    step = asyncio.run(runner.step([{"role": "user", "content": "hi"}], usage, round_index=0, can_repair=True))
    assert step.kind == "reply"
    assert step.content == "recovered"
    assert len(model.calls) == 2
    assert usage.requests == 2
    assert usage.error_status is None


def test_transient_error_never_exceeds_one_retry():
    model = _SequenceModel([_status_error(503), _status_error(503), text_completion("never-reached")])
    runner = ModelRunner(request_limit=5, model_factory=lambda: (model, "primary-model"))
    usage = ModelUsage()

    step = asyncio.run(runner.step([{"role": "user", "content": "hi"}], usage, round_index=0, can_repair=True))
    assert step.kind == "error"
    assert step.error == "model_unavailable"
    assert len(model.calls) == 2
    assert usage.requests == 2
    assert usage.error_status == 503


def test_non_transient_400_does_not_retry():
    model = _SequenceModel([_status_error(400), text_completion("should-not-run")])
    runner = ModelRunner(request_limit=5, model_factory=lambda: (model, "primary-model"))
    usage = ModelUsage()

    step = asyncio.run(runner.step([{"role": "user", "content": "hi"}], usage, round_index=0, can_repair=True))
    assert step.kind == "error"
    assert step.error == "model_unavailable"
    assert len(model.calls) == 1
    assert usage.requests == 1
    assert usage.error_status == 400


def test_exhausted_budget_prevents_transient_retry():
    model = _SequenceModel([_status_error(429), text_completion("should-not-run")])
    runner = ModelRunner(request_limit=1, model_factory=lambda: (model, "primary-model"))
    usage = ModelUsage()

    step = asyncio.run(runner.step([{"role": "user", "content": "hi"}], usage, round_index=0, can_repair=True))
    assert step.kind == "error"
    assert step.error == "model_quota"
    assert len(model.calls) == 1
    assert usage.requests == 1
    assert usage.error_status == 429


def test_fallback_client_is_used_on_transient_failure():
    primary = _SequenceModel([_status_error(429)])
    fallback = _SequenceModel([text_completion("from fallback")])
    runner = ModelRunner(
        request_limit=2,
        model_factory=lambda: (primary, "primary-model"),
        fallback_model_factory=lambda: (fallback, "fallback-model"),
    )
    usage = ModelUsage()

    step = asyncio.run(runner.step([{"role": "user", "content": "hi"}], usage, round_index=0, can_repair=True))
    assert step.kind == "reply"
    assert step.content == "from fallback"
    assert len(primary.calls) == 1
    assert len(fallback.calls) == 1
    assert primary.calls[0]["model"] == "primary-model"
    assert fallback.calls[0]["model"] == "fallback-model"
    assert usage.requests == 2
    assert usage.model == "fallback-model"
    assert usage.error_status is None

    asyncio.run(runner.close())
    assert primary.closed is True
    assert fallback.closed is True


@pytest.mark.parametrize(
    "error",
    [
        APITimeoutError(request=_request()),
        APIConnectionError(request=_request()),
    ],
)
def test_connection_and_timeout_errors_retry_once(error):
    model = _SequenceModel([error, text_completion("ok")])
    runner = ModelRunner(request_limit=2, model_factory=lambda: (model, "primary-model"))
    usage = ModelUsage()

    step = asyncio.run(runner.step([{"role": "user", "content": "hi"}], usage, round_index=0, can_repair=True))
    assert step.kind == "reply"
    assert step.content == "ok"
    assert len(model.calls) == 2
    assert usage.requests == 2
