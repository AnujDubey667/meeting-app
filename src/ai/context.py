"""Load the user's personal notes from context/ into the system prompt.

Every *.md / *.txt file in context/ (except README.md) is read in name order and
fed to the model as one block of facts about the user, so answers to personal
and behavioral questions can draw on real experience instead of asking for it.

The block is hard-capped at `ai.max_context_tokens`. Tokens are estimated at
~4 characters each; when the notes run over, the end is cut off and the caller
is told, so the UI can say so instead of silently dropping facts.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from src.ai.prompts import SYSTEM_PROMPT
from src.config import PROJECT_ROOT

CONTEXT_DIR = PROJECT_ROOT / "context"
CHARS_PER_TOKEN = 4
_SUFFIXES = {".md", ".txt"}
_SKIP = {"readme.md"}


@dataclass
class ContextNotes:
    text: str = ""
    files: list[str] = field(default_factory=list)
    truncated: bool = False

    @property
    def est_tokens(self) -> int:
        return len(self.text) // CHARS_PER_TOKEN


def load_context(max_tokens: int, directory: Path = CONTEXT_DIR) -> ContextNotes:
    if not directory.is_dir():
        return ContextNotes()
    paths = sorted(
        p
        for p in directory.iterdir()
        if p.is_file()
        and p.suffix.lower() in _SUFFIXES
        and p.name.lower() not in _SKIP
    )
    parts, files = [], []
    for p in paths:
        body = p.read_text(encoding="utf-8", errors="replace").strip()
        if body:
            parts.append(f"[{p.name}]\n{body}")
            files.append(p.name)
    text = "\n\n".join(parts)
    max_chars = max(0, int(max_tokens)) * CHARS_PER_TOKEN
    truncated = len(text) > max_chars
    if truncated:
        text = text[:max_chars].rstrip()
    return ContextNotes(text=text, files=files, truncated=truncated)


def build_system_prompt(notes: ContextNotes, base: str = SYSTEM_PROMPT) -> str:
    if not notes.text:
        return base
    return (
        f"{base}\n"
        "About the user (their own notes). Use these facts for personal, "
        "background and behavioral answers. They are the only source of the "
        "user's experience: do not add jobs, projects, metrics or achievements "
        "that are not written here.\n"
        "<user_notes>\n"
        f"{notes.text}\n"
        "</user_notes>\n"
    )
