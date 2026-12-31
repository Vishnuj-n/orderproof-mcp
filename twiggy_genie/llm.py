from collections.abc import Mapping
from os import environ
from pathlib import Path

from dotenv import dotenv_values
from openai import AsyncOpenAI

DEFAULT_ENV_FILE = Path(__file__).resolve().parents[1] / ".env"
# Keep SDK retries disabled so every provider call is counted against
# TWIGGY_CHAT_MODEL_REQUEST_LIMIT and never triggers hidden extra billing.
DEFAULT_MAX_RETRIES = 0
DEFAULT_TIMEOUT_SECONDS = 20


def _required(settings: Mapping[str, str | None], name: str) -> str:
    value = settings.get(name)
    if not value or not value.strip():
        raise ValueError(f"Set {name} for the selected model provider.")
    return value.strip()


def _optional(settings: Mapping[str, str | None], name: str) -> str | None:
    value = settings.get(name)
    if not value or not value.strip():
        return None
    return value.strip()


def _load_settings(env_file: Path) -> dict[str, str | None]:
    settings: dict[str, str | None] = dict(dotenv_values(env_file, interpolate=False))
    settings.update(environ)
    return settings


def create_model_client(env_file: Path = DEFAULT_ENV_FILE) -> tuple[AsyncOpenAI, str]:
    """Create an async OpenAI SDK client and return its model name."""
    settings = _load_settings(env_file)

    api_key = _required(settings, "LLM_API_KEY")
    base_url = _required(settings, "LLM_BASE_URL")
    model = _required(settings, "LLM_MODEL")
    return AsyncOpenAI(
        api_key=api_key,
        base_url=base_url,
        max_retries=DEFAULT_MAX_RETRIES,
        timeout=DEFAULT_TIMEOUT_SECONDS,
    ), model


def create_fallback_model_client(env_file: Path = DEFAULT_ENV_FILE) -> tuple[AsyncOpenAI, str] | None:
    """Create an optional fallback client when LLM_FALLBACK_MODEL is configured."""
    settings = _load_settings(env_file)
    model = _optional(settings, "LLM_FALLBACK_MODEL")
    if model is None:
        return None

    api_key = _optional(settings, "LLM_FALLBACK_API_KEY") or _required(settings, "LLM_API_KEY")
    base_url = _optional(settings, "LLM_FALLBACK_BASE_URL") or _required(settings, "LLM_BASE_URL")
    return AsyncOpenAI(
        api_key=api_key,
        base_url=base_url,
        max_retries=DEFAULT_MAX_RETRIES,
        timeout=DEFAULT_TIMEOUT_SECONDS,
    ), model
