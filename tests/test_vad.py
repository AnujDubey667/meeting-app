"""Mid-turn chunking: long speech is cut at short pauses, short speech is not."""

import unittest
from unittest.mock import Mock, patch

import numpy as np

from src.audio.vad import SR, WINDOW, StreamingVAD
from src.config import Config


def make_vad():
    cfg = Config(
        {
            "audio": {
                "silence_timeout_ms": 700,
                "chunk_pause_ms": 300,
                "chunk_min_ms": 1000,
                "min_speech_ms": 250,
                "max_utterance_s": 18,
            }
        }
    )
    with patch("src.audio.vad.load_silero_vad", return_value=Mock()):
        return StreamingVAD(cfg)  # model is mocked; _step is driven directly


def run(vad, pattern):
    """pattern: list of (is_speech, milliseconds). Returns chunk lengths (s)."""
    out = []
    frame = np.zeros(WINDOW, dtype=np.float32)
    for speech, ms in pattern:
        for _ in range(ms * SR // 1000 // WINDOW):
            vad._step(frame, speech, out)
    return [round(len(u) / SR, 1) for u in out]


class ChunkingTests(unittest.TestCase):
    def test_long_phrase_is_cut_at_a_short_pause(self):
        vad = make_vad()
        chunks = run(vad, [(True, 1500), (False, 350), (True, 1200), (False, 400)])
        self.assertEqual(len(chunks), 2)  # both cut at ~300 ms, not 700 ms

    def test_short_phrase_waits_for_full_silence(self):
        vad = make_vad()
        self.assertEqual(run(vad, [(True, 600), (False, 400)]), [])
        self.assertEqual(len(run(vad, [(False, 400)])), 1)  # 800 ms total

    def test_speech_frames_counter_tracks_speech(self):
        vad = make_vad()
        run(vad, [(True, 320), (False, 320)])
        self.assertEqual(vad.speech_frames, 320 * SR // 1000 // WINDOW)


if __name__ == "__main__":
    unittest.main()
