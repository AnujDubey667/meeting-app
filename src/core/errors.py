"""Turn raw exception text into a short message a person can act on."""

from __future__ import annotations

import re

# (pattern searched case-insensitively in the raw text, friendly message)
_RULES: list[tuple[str, str]] = [
    (
        r"OPENROUTER_API_KEY is not set",
        "No API key. Add OPENROUTER_API_KEY to the .env file, then restart.",
    ),
    (
        r"\b401\b|AuthenticationError|invalid api key|no auth credentials",
        "OpenRouter rejected the API key. Check OPENROUTER_API_KEY in .env.",
    ),
    (
        r"\b402\b|insufficient credits|payment required",
        "Your OpenRouter account is out of credits.",
    ),
    (
        r"\b429\b|RateLimitError|rate limit",
        "OpenRouter is rate-limiting requests. Wait a moment and try again.",
    ),
    (
        r"APIConnectionError|ConnectError|timed out|Timeout|getaddrinfo",
        "Can't reach OpenRouter. Check your internet connection.",
    ),
    (
        r"\b404\b|NotFoundError|model.*not.*(found|exist)|is not a valid model",
        "That model name wasn't found on OpenRouter. Check it in Settings "
        "(Ctrl+Alt+,).",
    ),
    (
        r"no loopback|loopback.*not found|capture open failed",
        "Can't capture system audio. Check that an output device is connected.",
    ),
    (r"VAD load failed", "Speech detection failed to load, so nothing is heard."),
]

_MAX_RAW = 180


def friendly_error(raw: str) -> str:
    """Return a short, actionable message for `raw` (falls back to raw text)."""
    for pattern, message in _RULES:
        if re.search(pattern, raw, re.IGNORECASE):
            return message
    text = " ".join(raw.split())
    return text if len(text) <= _MAX_RAW else text[: _MAX_RAW - 1] + "…"
