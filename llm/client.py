"""How the checks in llm/ reach the model: LLM_* variables, or .env."""

import sys

import httpx2
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """LLM_BASE_URL ends in /v1."""

    model_config = SettingsConfigDict(env_prefix="LLM_", env_file=".env", extra="ignore")

    base_url: str = ""
    api_key: SecretStr = SecretStr("")
    model: str = "Qwen/Qwen3-8B-AWQ"


def connect(settings: Settings, timeout: float = 120) -> httpx2.AsyncClient:
    """A client for the endpoint. The model may think for a while."""
    key = settings.api_key.get_secret_value()
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    base = settings.base_url.rstrip("/") + "/"
    return httpx2.AsyncClient(base_url=base, headers=headers, timeout=timeout)


def configured() -> Settings | None:
    """The settings, or None and a message if there is no endpoint."""
    settings = Settings()
    if settings.base_url:
        return settings
    print("SKIPPED: LLM_BASE_URL is not set (see .env.example and docs/llm.md)", file=sys.stderr)
    return None
