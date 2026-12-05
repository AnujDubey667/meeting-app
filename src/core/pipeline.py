"""Live audio pipeline: capture -> preprocess -> VAD -> transcription.

Runs a worker thread that drains the capture ring buffer, converts to 16 kHz
mono, runs Silero VAD to cut speech into chunks, and transcribes each via
OpenRouter. Chunks are transcribed in parallel (a few at a time) so a long
question is mostly transcribed before the speaker even finishes, and results
are re-ordered so transcript lines always arrive in the order they were said.

`seconds_since_speech()` and `in_flight()` let the caller decide when a turn
has really ended: nobody is talking and nothing is still being transcribed.

It's a QObject: results are delivered as Qt signals (`status`, `transcript`,
`error`) which Qt marshals to the UI thread, so overlay widgets are only ever
touched on the main thread.
"""

from __future__ import annotations

import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, Signal

from src.audio.capture import AudioCapture
from src.audio.preprocess import bytes_to_mono16k
from src.config import Config
from src.stt.transcriber import Transcriber

if TYPE_CHECKING:
    from src.audio.vad import StreamingVAD

# NOTE: src.audio.vad (and thus torch) is imported lazily in start(), off the
# UI thread, so launching the app doesn't pay the ~1-2s torch import up front.


class Pipeline(QObject):
    status = Signal(str, str)  # (field, state) for the overlay status row
    # A completed utterance: (text, is_question). is_question is True/False when
    # the transcription model tagged it, or None (caller falls back to rules).
    transcript = Signal(str, object)
    error = Signal(str)

    def __init__(self, cfg: Config, client, meter=None):
        super().__init__()
        self._cfg = cfg
        self.capture = AudioCapture(
            cfg,
            on_status=lambda f, s: self.status.emit(f, s),
            on_error=lambda m: self.error.emit(m),
        )
        self.transcriber = Transcriber(
            client,
            model=str(cfg.get("stt.model", "google/gemini-3.5-flash-lite")),
            language=str(cfg.get("stt.language", "en")),
            tag_questions=cfg.get("ai.question_detection", "model") == "model",
            meter=meter,
            hedge_after_s=float(cfg.get("stt.hedge_after_s", 2.5)),
        )
        self.vad: StreamingVAD | None = None
        self._stop = threading.Event()
        self._lifecycle = threading.Lock()
        self._thread: threading.Thread | None = None
        workers = max(1, int(cfg.get("stt.parallel", 3)))
        self._exec = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="stt")
        # In-order delivery of parallel transcriptions.
        self._order = threading.Lock()
        self._next_submit = 0
        self._next_emit = 0
        self._done: dict[int, tuple[str, bool | None] | None] = {}
        # End-of-turn tracking: when speech was last heard.
        self._last_speech = 0.0  # monotonic; 0 = never
        self._seen_speech_frames = 0

    def start(self) -> None:
        self.status.emit("stt", "loading")
        try:
            from src.audio.vad import StreamingVAD  # imports torch (deferred)

            self.vad = StreamingVAD(self._cfg)  # loads Silero (CPU)
        except Exception as e:  # noqa: BLE001
            self.status.emit("stt", "error")
            self.error.emit(f"VAD load failed: {type(e).__name__}: {e}")
            return
        with self._lifecycle:
            if self._stop.is_set():
                return  # quit may have happened while the model was loading
            self.status.emit("stt", "ready")
            self.capture.start()
            self._thread = threading.Thread(
                target=self._run, name="pipeline", daemon=True
            )
            self._thread.start()

    def _run(self) -> None:
        assert self.vad is not None  # noqa: S101
        last_audio = time.monotonic()
        # If the device stops sending frames (WASAPI does when playback ends),
        # treat a short gap like a chunk pause so the last words aren't held.
        idle_timeout = float(self._cfg.get("audio.chunk_pause_ms", 300)) / 1000
        while not self._stop.is_set():
            raw = self.capture.read()
            if raw:
                last_audio = time.monotonic()
                mono = bytes_to_mono16k(raw, self.capture.channels, self.capture.rate)
                for utt in self.vad.feed(mono):
                    self._submit(utt)
                if self.vad.speech_frames != self._seen_speech_frames:
                    self._seen_speech_frames = self.vad.speech_frames
                    self._last_speech = time.monotonic()
            elif time.monotonic() - last_audio >= idle_timeout:
                # WASAPI may stop delivering frames when playback ends rather
                # than deliver silence. Finish speech even without another frame.
                final = self.vad.flush_final()
                if final is not None:
                    self._submit(final)
            self._stop.wait(0.05)

    # --- end-of-turn signals (read from the UI thread) ----------------------
    def seconds_since_speech(self) -> float:
        last = self._last_speech
        return math.inf if last == 0.0 else time.monotonic() - last

    def in_flight(self) -> int:
        """Chunks cut but not yet delivered as transcript lines."""
        with self._order:
            return self._next_submit - self._next_emit

    # --- parallel transcription, delivered in spoken order -------------------
    def _submit(self, utt) -> None:
        with self._order:
            seq = self._next_submit
            self._next_submit += 1
        self._exec.submit(self._transcribe, seq, utt)

    def _transcribe(self, seq: int, utt) -> None:
        result: tuple[str, bool | None] | None = None
        try:
            if not self._stop.is_set():
                text, is_q = self.transcriber.transcribe_tagged(utt)
                if text:
                    result = (text, is_q)
        except Exception as e:  # noqa: BLE001
            # A single failed transcription is recoverable — the SDK already
            # retried transient errors. Log it, but keep STT "ready" so one bad
            # call doesn't freeze the UI in Error; the next utterance proceeds.
            self.error.emit(f"transcribe failed (skipped): {type(e).__name__}: {e}")
            self.status.emit("stt", "ready")
        finally:
            self._deliver(seq, result)

    def _deliver(self, seq: int, result) -> None:
        # Emit under the lock so two finishing threads can't interleave; Qt
        # queues cross-thread signals, so emitting here never blocks on the UI.
        with self._order:
            self._done[seq] = result
            while self._next_emit in self._done:
                item = self._done.pop(self._next_emit)
                self._next_emit += 1
                if item is not None and not self._stop.is_set():
                    self.transcript.emit(*item)

    def stop(self) -> None:
        self._stop.set()
        with self._lifecycle:
            if self._thread is not None:
                self._thread.join(timeout=2.0)
                self._thread = None
            self.capture.stop()
            self._exec.shutdown(wait=False, cancel_futures=True)
