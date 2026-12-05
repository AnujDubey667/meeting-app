"""The one place that knows how to reach the AI provider (OpenRouter).

The app, the diagnostics scripts, and anything else that talks to a model build
their client here, so the key name, base URL and model-id rules can't drift
apart again.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from src.config import PROJECT_ROOT

ENV_PATH = PROJECT_ROOT / ".env"
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
API_KEY_ENV = "OPENROUTER_API_KEY"


class MissingApiKeyError(RuntimeError):
    pass


def api_key_present() -> bool:
    return bool(os.environ.get(API_KEY_ENV, "").strip())


def make_client(
    timeout: float = 25.0, max_retries: int = 1, api_key: str | None = None
):
    """Build an OpenAI-SDK client pointed at OpenRouter.

    max_retries: the SDK retries transient errors (429 / 5xx / network) with
    exponential backoff, so a blip doesn't kill the session. `api_key` overrides
    the environment (used to test a key before saving it).
    """
    raw = api_key if api_key is not None else os.environ.get(API_KEY_ENV, "")
    key = raw.strip()
    if not key:
        raise MissingApiKeyError(
            f"{API_KEY_ENV} is not set. Add it to .env (see .env.example)."
        )
    from openai import OpenAI

    return OpenAI(
        base_url=OPENROUTER_BASE_URL,
        api_key=key,
        max_retries=max_retries,
        timeout=timeout,
    )


def model_id(name: str) -> str:
    """OpenRouter ids are vendor-prefixed ("openai/gpt-5.2"); add one if missing."""
    name = name.strip()
    return name if "/" in name else f"openai/{name}"


def save_api_key(key: str, env_path: Path = ENV_PATH) -> None:
    """Write OPENROUTER_API_KEY into .env (replacing any existing line) and
    the current process environment. Never logs the key."""
    key = key.strip()
    if not key or any(c in key for c in "\r\n"):
        raise ValueError("The API key must be a single non-empty line.")
    line = f"{API_KEY_ENV}={key}"
    text = env_path.read_text(encoding="utf-8") if env_path.exists() else ""
    pattern = re.compile(rf"^\s*{API_KEY_ENV}\s*=.*$", re.MULTILINE)
    if pattern.search(text):
        text = pattern.sub(lambda _m: line, text, count=1)
    else:
        if text and not text.endswith("\n"):
            text += "\n"
        text += line + "\n"
    env_path.write_text(text, encoding="utf-8")
    os.environ[API_KEY_ENV] = key
