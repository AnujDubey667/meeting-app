"""Stateful chat with OpenAI that remembers context across turns.

Keeps a running message history so follow-ups work: analyze the screen once,
then when the interviewer asks a question *about it*, the model still has the
image and prior exchange in context. Typed questions (the overlay chat box),
screen analyses, and (later) spoken questions all flow through one Conversation.

Tuned for interviews/meetings: give a COMPLETE, correct, well-structured answer
the user can read aloud — including real code for technical questions.
"""

from __future__ import annotations

import time
from collections.abc import Iterator

from src.ai.prompts import SYSTEM_PROMPT
from src.ai.screen import _data_url, _downscale_png_if_needed
from src.core.usage import AnswerStats, UsageMeter, cost_of, usage_request_body

# Cap history so token cost stays bounded in a long session. We always keep the
# system prompt and trim the oldest turns beyond this many messages.
MAX_HISTORY_MESSAGES = 24


class Conversation:
    def __init__(
        self,
        client,
        model: str,
        max_tokens: int = 900,
        system: str | None = None,
        meter: UsageMeter | None = None,
        reasoning_effort: str = "none",
    ):
        self.client = client
        self.model = model
        self.max_tokens = max_tokens
        self.meter = meter
        # "none" keeps time-to-first-words steady (~1s) as the interview goes
        # on; with the model's default reasoning it grew to 3-4.5s in testing
        # for about the same answer quality. "default" sends no setting.
        self.reasoning_effort = reasoning_effort
        self._system = {"role": "system", "content": system or SYSTEM_PROMPT}
        self.messages: list[dict] = [self._system]

    def add_screen(self, png: bytes, note: str | None = None) -> None:
        """Attach a screenshot as context for subsequent questions."""
        self.messages.append(
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": note or "Here is my current screen."},
                    {
                        "type": "image_url",
                        "image_url": {"url": _data_url(_downscale_png_if_needed(png))},
                    },
                ],
            }
        )
        self._trim()

    def ask_stream(self, question: str) -> Iterator[str]:
        """Append `question`, stream the answer, and record it in history."""
        self.messages.append({"role": "user", "content": question})
        self._trim()
        started = time.perf_counter()
        first: float | None = None
        usage = None
        stream = self.client.chat.completions.create(
            model=self.model,
            messages=self.messages,
            max_completion_tokens=self.max_tokens,  # gpt-5.x rejects max_tokens
            stream=True,
            extra_body=self._extra_body(),
        )
        parts: list[str] = []
        try:
            for chunk in stream:
                if getattr(chunk, "usage", None) is not None:
                    usage = chunk.usage  # arrives on the final chunk
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta.content
                if delta:
                    if first is None:
                        first = time.perf_counter() - started
                    parts.append(delta)
                    yield delta
        finally:
            stream.close()
            if self.meter is not None:
                self.meter.record_answer(
                    AnswerStats(
                        first_token_s=first,
                        total_s=time.perf_counter() - started,
                        cost=cost_of(usage),
                    )
                )
        if not parts:
            raise RuntimeError("The model returned no answer. Please try again.")
        self.messages.append({"role": "assistant", "content": "".join(parts)})

    def _extra_body(self) -> dict:
        body = usage_request_body()
        if self.reasoning_effort and self.reasoning_effort != "default":
            body["reasoning"] = {"effort": self.reasoning_effort}
        return body

    def reset(self) -> None:
        self.messages = [self._system]

    def _trim(self) -> None:
        if len(self.messages) <= MAX_HISTORY_MESSAGES:
            return
        # Keep system + the most recent (MAX_HISTORY_MESSAGES - 1) messages.
        self.messages = [self._system, *self.messages[-(MAX_HISTORY_MESSAGES - 1) :]]
