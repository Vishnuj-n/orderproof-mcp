from collections.abc import Mapping
from os import environ
from pathlib import Path

from dotenv import dotenv_values
from openai import AsyncOpenAI

DEFAULT_ENV_FILE = Path(__file__).resolve().parents[1] / ".env"
GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"


def _required(settings: Mapping[str, str | None], name: str) -> str:
    value = settings.get(name)
    if not value or not value.strip():
        raise ValueError(f"Set {name} for the selected model provider.")
    return value.strip()


def create_model_client(env_file: Path = DEFAULT_ENV_FILE) -> tuple[AsyncOpenAI, str]:
    """Create an async OpenAI SDK client and return its model or deployment name."""
    settings = dotenv_values(env_file, interpolate=False)
    settings.update(environ)

    if (settings.get("LLM_API_KEY") or "").strip():
        api_key = _required(settings, "LLM_API_KEY")
        base_url = _required(settings, "LLM_BASE_URL")
        model = _required(settings, "LLM_MODEL")
        return AsyncOpenAI(api_key=api_key, base_url=base_url, max_retries=0, timeout=20), model

    provider = (settings.get("LLM_PROVIDER") or "").strip().lower()
    if not provider:
        configured = [
            name for name, key in (
                ("gemini", "GEMINI_API_KEY"),
                ("azure", "AZURE_OPENAI_API_KEY"),
            )
            if (settings.get(key) or "").strip()
        ]
        if len(configured) != 1:
            raise ValueError(
                "Configure LLM_API_KEY, LLM_BASE_URL, and LLM_MODEL (or set GEMINI_API_KEY / AZURE_OPENAI_*)."
            )
        provider = configured[0]

    if provider == "gemini":
        api_key = _required(settings, "GEMINI_API_KEY")
        base_url = GEMINI_BASE_URL
        model = settings.get("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL
    elif provider == "azure":
        api_key = _required(settings, "AZURE_OPENAI_API_KEY")
        base_url = _required(settings, "AZURE_OPENAI_BASE_URL")
        model = _required(settings, "AZURE_OPENAI_DEPLOYMENT")
    else:
        raise ValueError("Set LLM_PROVIDER to gemini or azure.")

    return AsyncOpenAI(api_key=api_key, base_url=base_url, max_retries=0, timeout=20), model
