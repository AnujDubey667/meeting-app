"""Transcribe an utterance with an audio-capable chat model via OpenRouter.

Takes 16 kHz mono float32, encodes an in-memory 16-bit WAV, and sends it as an
input_audio part to chat.completions (default google/gemini-3.5-flash-lite).
OpenRouter has no audio.transcriptions endpoint, so a chat model does the job.
Filters out empty results and a few common silence/hallucination artifacts.
"""

from __future__ import annotations

import base64
import io
import re
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

import numpy as np
import soundfile as sf

from src.core.usage import UsageMeter, cost_of, usage_request_body

SR = 16000

# Whisper-family models sometimes emit these on near-silence; drop them.
_HALLUCINATIONS = {
    "you",
    "thank you.",
    "thanks for watching!",
    "thank you for watching.",
    ".",
    ". .",
    "bye.",
    "you.",
}

_PROMPT = (
    "Transcribe this audio verbatim in {lang}. Output only the spoken words, "
    "with no commentary, labels or quotes. If there is no intelligible speech, "
    "output nothing."
)

# Appended when question tagging is on. The speaker is usually an interviewer
# or colleague, and "Tell me about a time..." is a question even without a "?".
_TAG_PROMPT = (
    " If there is speech, add one final line, exactly QUESTION: yes or "
    "QUESTION: no. Say yes when the speaker asks the listener something or "
    "asks them to explain, describe, walk through, or tell about something "
    "(for example 'Tell me about yourself'). Say no for statements, small talk, "
    "and remarks the listener isn't expected to answer."
)
_TAG_RE = re.compile(r"\s*QUESTION:\s*(yes|no)\W*$", re.IGNORECASE)


def split_question_tag(raw: str) -> tuple[str, bool | None]:
    """Strip a trailing 'QUESTION: yes|no' line; return (text, flag or None)."""
    m = _TAG_RE.search(raw)
    if not m:
        return raw.strip(), None
    return raw[: m.start()].strip(), m.group(1).lower() == "yes"


def utterance_to_wav_bytes(mono16k: np.ndarray) -> bytes:
    buf = io.BytesIO()
    sf.write(buf, mono16k, SR, format="WAV", subtype="PCM_16")
    return buf.getvalue()


class Transcriber:
    def __init__(
        self,
        client,
        model: str,
        language: str = "en",
        tag_questions: bool = False,
        meter: UsageMeter | None = None,
        hedge_after_s: float = 0.0,
    ):
        self.client = client
        self.model = model
        self.language = language
        self.tag_questions = tag_questions
        self.meter = meter
        # Tail-latency guard: if a request hasn't answered in hedge_after_s,
        # send an identical backup and take whichever finishes first. Cloud
        # calls occasionally stall for 10s+; in a live meeting that's fatal.
        self.hedge_after_s = hedge_after_s
        self._hedge_pool: ThreadPoolExecutor | None = None

    def transcribe(self, mono16k: np.ndarray) -> str:
        return self.transcribe_tagged(mono16k)[0]

    def transcribe_tagged(self, mono16k: np.ndarray) -> tuple[str, bool | None]:
        """Return (text, is_question). is_question is None when not tagged."""
        tagging = self.tag_questions
        prompt = _PROMPT.format(lang=self.language) + (_TAG_PROMPT if tagging else "")
        b64 = base64.b64encode(utterance_to_wav_bytes(mono16k)).decode("ascii")
        resp = self._request_hedged(prompt, b64)
        if self.meter is not None:
            self.meter.add_call(cost_of(getattr(resp, "usage", None)))
        raw = (resp.choices[0].message.content or "") if resp.choices else ""
        text, is_q = split_question_tag(raw) if tagging else (raw.strip(), None)
        if not text or text.lower() in _HALLUCINATIONS:
            return "", None
        return text, is_q

    def _request_hedged(self, prompt: str, b64: str):
        if self.hedge_after_s <= 0:
            return self._request(prompt, b64)
        if self._hedge_pool is None:
            self._hedge_pool = ThreadPoolExecutor(6, thread_name_prefix="stt-hedge")
        first = self._hedge_pool.submit(self._request, prompt, b64)
        done, _ = wait([first], timeout=self.hedge_after_s)
        if done:
            return first.result()
        backup = self._hedge_pool.submit(self._request, prompt, b64)
        pending = {first, backup}
        error: BaseException | None = None
        while pending:
            done, pending = wait(pending, return_when=FIRST_COMPLETED)
            for fut in done:
                try:
                    return fut.result()  # the loser keeps running; ignored
                except Exception as e:  # noqa: BLE001 - try the other one
                    error = e
        assert error is not None  # noqa: S101
        raise error

    def _request(self, prompt: str, b64: str):
        return self.client.chat.completions.create(
            model=self.model,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {
                            "type": "input_audio",
                            "input_audio": {"data": b64, "format": "wav"},
                        },
                    ],
                }
            ],
            temperature=0,
            extra_body=usage_request_body(),
        )
