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


def create_model_client(env_file: Path = DEFAULT_ENV_FILE) -> tuple[AsyncOpenAI, str]:
    """Create an async OpenAI SDK client and return its model name."""
    settings = dotenv_values(env_file, interpolate=False)
    settings.update(environ)

    api_key = _required(settings, "LLM_API_KEY")
    base_url = _required(settings, "LLM_BASE_URL")
    model = _required(settings, "LLM_MODEL")
    return AsyncOpenAI(
        api_key=api_key,
        base_url=base_url,
        max_retries=DEFAULT_MAX_RETRIES,
        timeout=DEFAULT_TIMEOUT_SECONDS,
    ), model
