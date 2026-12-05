"""Response time and cost, per answer and for the whole session.

OpenRouter reports the exact dollar cost of each call when the request asks for
usage accounting (`usage_request_body()`); there's no price table to maintain.
Transcription calls add to the session total too, since they're most of the
calls in a meeting. Thread-safe: answers stream on worker threads and
transcriptions run on the STT executor.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass


def usage_request_body() -> dict:
    """extra_body that makes OpenRouter include usage (with cost) in the reply."""
    return {"usage": {"include": True}}


def cost_of(usage) -> float | None:
    """Dollar cost from an OpenRouter usage object, or None if absent."""
    if usage is None:
        return None
    cost = getattr(usage, "cost", None)
    if cost is None and isinstance(getattr(usage, "model_extra", None), dict):
        cost = usage.model_extra.get("cost")
    try:
        return float(cost) if cost is not None else None
    except (TypeError, ValueError):
        return None


@dataclass
class AnswerStats:
    first_token_s: float | None  # request sent -> first text arrives
    total_s: float  # request sent -> answer complete
    cost: float | None


class UsageMeter:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._session_cost = 0.0
        self._cost_known = False
        self._calls = 0
        self.last_answer: AnswerStats | None = None

    def add_call(self, cost: float | None) -> None:
        with self._lock:
            self._calls += 1
            if cost is not None:
                self._session_cost += cost
                self._cost_known = True

    def record_answer(self, stats: AnswerStats) -> None:
        self.add_call(stats.cost)
        with self._lock:
            self.last_answer = stats

    @property
    def session_cost(self) -> float | None:
        with self._lock:
            return self._session_cost if self._cost_known else None

    def summary(self) -> str:
        """Short status-row text, e.g. '1.4s · $0.0031 · session $0.042'."""
        with self._lock:
            last = self.last_answer
            session = self._session_cost if self._cost_known else None
        parts = []
        if last is not None:
            shown = last.first_token_s
            if shown is None:
                shown = last.total_s
            parts.append(f"{shown:.1f}s")
            if last.cost is not None:
                parts.append(format_cost(last.cost))
        if session is not None:
            parts.append(f"session {format_cost(session)}")
        return "  ·  ".join(parts)


def format_cost(dollars: float) -> str:
    if dollars < 0.01:
        return f"${dollars:.4f}"
    if dollars < 1:
        return f"${dollars:.3f}"
    return f"${dollars:.2f}"
