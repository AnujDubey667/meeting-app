"""Regression coverage for loopback devices that stop sending silence frames."""

import unittest
from unittest.mock import Mock, patch

from src.config import Config
from src.core.pipeline import Pipeline


class PipelineIdleTests(unittest.TestCase):
    def make_pipeline(self):
        with patch("src.core.pipeline.ThreadPoolExecutor"):
            pipeline = Pipeline(Config({"audio": {"silence_timeout_ms": 700}}), Mock())
        pipeline.capture = Mock()
        pipeline.capture.read.return_value = b""
        pipeline.vad = Mock()
        pipeline._stop = Mock()
        return pipeline

    def test_playback_end_submits_unfinished_speech_once(self):
        pipeline = self.make_pipeline()
        utterance = object()
        pipeline.vad.flush_final.side_effect = [utterance, None]
        pipeline._stop.is_set.side_effect = [False, False, True]
        with patch("src.core.pipeline.time.monotonic", side_effect=[0, 1, 2]):
            pipeline._run()
        pipeline._exec.submit.assert_called_once_with(
            pipeline._transcribe, 0, utterance
        )

    def test_short_gap_does_not_split_speech(self):
        pipeline = self.make_pipeline()
        pipeline._stop.is_set.side_effect = [False, True]
        with patch("src.core.pipeline.time.monotonic", side_effect=[0, 0.1]):
            pipeline._run()
        pipeline.vad.flush_final.assert_not_called()
        pipeline._exec.submit.assert_not_called()


class OrderedDeliveryTests(unittest.TestCase):
    def make(self):
        with patch("src.core.pipeline.ThreadPoolExecutor"):
            pipeline = Pipeline(Config({}), Mock())
        got = []
        pipeline.transcript.connect(lambda text, q: got.append((text, q)))
        return pipeline, got

    def test_parallel_results_are_emitted_in_spoken_order(self):
        pipeline, got = self.make()
        for _ in range(3):
            pipeline._submit(object())
        self.assertEqual(pipeline.in_flight(), 3)
        pipeline._deliver(2, ("third", None))
        pipeline._deliver(1, ("second", True))
        self.assertEqual(got, [])  # waiting for chunk 0
        pipeline._deliver(0, ("first", False))
        self.assertEqual(got, [("first", False), ("second", True), ("third", None)])
        self.assertEqual(pipeline.in_flight(), 0)

    def test_failed_chunk_does_not_block_later_ones(self):
        pipeline, got = self.make()
        pipeline._submit(object())
        pipeline._submit(object())
        pipeline._deliver(1, ("after", None))
        pipeline._deliver(0, None)  # transcription failed / empty
        self.assertEqual(got, [("after", None)])

    def test_never_heard_speech_is_infinitely_quiet(self):
        pipeline, _ = self.make()
        self.assertEqual(pipeline.seconds_since_speech(), float("inf"))


if __name__ == "__main__":
    unittest.main()
