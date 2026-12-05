"""Configuration loading with code defaults.

config.yaml is optional and partial: anything it omits falls back to DEFAULTS
here, so the app always has a complete, valid config. Access is via a plain
nested dict wrapped in `Config`, with dotted-path lookup for convenience.

Layers, later wins: DEFAULTS <- config.yaml <- settings.local.yaml. The last one
is written by the in-app Settings window (gitignored), so saving settings never
rewrites the hand-commented config.yaml.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
USER_SETTINGS_PATH = PROJECT_ROOT / "settings.local.yaml"

DEFAULTS: dict[str, Any] = {
    "overlay": {
        "width": 460,
        "height": 520,
        "margin": 24,
        "anchor": "top-right",
        "target_monitor": 0,
        "opacity": 0.92,
        "font_point_size": 12,
        "click_through": False,
        "show_usage": True,  # response time + cost in the status row
    },
    "stt": {
        "provider": "openrouter",
        "model": "google/gemini-3.1-flash-lite",
        "language": "en",
        "parallel": 3,  # chunks transcribed at once (keeps up with fast talkers)
        # Send a backup request if one hasn't answered in this many seconds
        # (guards against occasional 10s+ stalls). 0 = off.
        "hedge_after_s": 2.5,
    },
    "audio": {
        "frame_ms": 30,
        "target_sample_rate": 16000,
        "silence_timeout_ms": 700,
        "min_speech_ms": 250,
        "max_utterance_s": 18,
        # Cut speech into chunks at short pauses (once a chunk is this long) so
        # it's transcribed while the speaker is still talking. Lower = faster.
        "chunk_pause_ms": 300,
        "chunk_min_ms": 1000,
        "ring_buffer_seconds": 30,
        # Proactive default-device-switch polling (0 = off). Off by default:
        # unplug/disconnect is already covered by read-error recovery, and the
        # poll spins up a throwaway PyAudio which can be flaky. Opt in if you
        # frequently switch the default output while both devices stay present.
        "device_check_seconds": 0,
        # Pin capture to a specific input device by name substring. Empty = auto
        # (Windows: the loopback for your default output; macOS: a virtual driver
        # such as BlackHole; Linux: a PulseAudio/PipeWire '.monitor' source).
        "input_device": "",
    },
    "ai": {
        "provider": "openrouter",
        "model": "openai/gpt-5.2",  # OpenRouter id; supports vision + code
        "max_answer_tokens": 1500,  # full answers (+ gpt-5 reasoning headroom)
        # Model "thinking" before answering: none | low | medium | high | default.
        # none = fastest and steady; quality was comparable in our interview tests.
        "reasoning_effort": "none",
        "max_context_tokens": 2500,  # cap on context/*.md notes (~4 chars/token)
        "auto_answer": True,  # answer automatically when they stop talking
        "auto_answer_delay_ms": 700,  # silence after speech that ends a turn
        # How to spot a question: "model" asks the transcription model to tag
        # each utterance (catches "Tell me about..." style requests); "keywords"
        # uses the local word-pattern rules only (no extra tokens).
        "question_detection": "model",
    },
    "screen": {
        "enabled": True,
        "target_monitor": 0,
        "question": "Look at my screen and help me respond. What should I say?",
    },
    "privacy": {
        "debug_content_logging": False,
    },
}


def _deep_merge(base: dict, override: dict) -> dict:
    """Recursively merge `override` into a copy of `base`."""
    out = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


class Config:
    def __init__(self, data: dict[str, Any]):
        self._data = data

    def get(self, dotted: str, default: Any = None) -> Any:
        """Look up a value by dotted path, e.g. cfg.get('overlay.opacity')."""
        node: Any = self._data
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def set(self, dotted: str, value: Any) -> None:
        """Set a value by dotted path in memory (see save_user_settings)."""
        node = self._data
        *parents, leaf = dotted.split(".")
        for part in parents:
            node = node.setdefault(part, {})
        node[leaf] = value

    def section(self, name: str) -> dict[str, Any]:
        return dict(self._data.get(name, {}))

    def as_dict(self) -> dict[str, Any]:
        return copy.deepcopy(self._data)


def _read_yaml(path: Path) -> dict:
    if not path.exists():
        return {}
    with open(path, encoding="utf-8") as f:
        loaded = yaml.safe_load(f) or {}
    if not isinstance(loaded, dict):
        raise ValueError(f"{path} must contain a YAML mapping at top level")
    return loaded


def load_config(
    path: Path | None = None, user_path: Path | None = USER_SETTINGS_PATH
) -> Config:
    """Load DEFAULTS <- config.yaml <- settings.local.yaml (each optional)."""
    if path is None:
        path = PROJECT_ROOT / "config.yaml"
    data = _deep_merge(DEFAULTS, _read_yaml(path))
    if user_path is not None:
        data = _deep_merge(data, _read_yaml(user_path))
    return Config(data)


def save_user_settings(
    changes: dict[str, Any], user_path: Path = USER_SETTINGS_PATH
) -> None:
    """Merge dotted-path `changes` into settings.local.yaml and write it."""
    data = _read_yaml(user_path)
    for dotted, value in changes.items():
        node = data
        *parents, leaf = dotted.split(".")
        for part in parents:
            node = node.setdefault(part, {})
        node[leaf] = value
    header = (
        "# Written by the Settings window (Ctrl+Alt+,). Overrides config.yaml.\n"
        "# Delete this file to go back to config.yaml values.\n"
    )
    user_path.write_text(
        header + yaml.safe_dump(data, sort_keys=True, allow_unicode=True),
        encoding="utf-8",
    )
