"""Usage meter, question tagging, settings persistence and the Settings window."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QUrl
from PySide6.QtWidgets import QApplication

from src.ai.client import API_KEY_ENV, save_api_key
from src.config import load_config, save_user_settings
from src.core.usage import AnswerStats, UsageMeter, cost_of, format_cost
from src.overlay.settings import SettingsDialog
from src.overlay.window import OverlayWindow
from src.stt.transcriber import Transcriber, split_question_tag

_app = QApplication.instance() or QApplication([])


class UsageTests(unittest.TestCase):
    def test_summary_shows_latency_cost_and_session_total(self):
        m = UsageMeter()
        m.add_call(0.0002)  # a transcription
        m.record_answer(AnswerStats(first_token_s=1.24, total_s=3.0, cost=0.0031))
        self.assertEqual(m.summary(), "1.2s  ·  $0.0031  ·  session $0.0033")

    def test_unknown_cost_is_left_out(self):
        m = UsageMeter()
        m.record_answer(AnswerStats(first_token_s=None, total_s=2.0, cost=None))
        self.assertEqual(m.summary(), "2.0s")
        self.assertIsNone(m.session_cost)

    def test_cost_of_reads_openrouter_usage(self):
        self.assertEqual(cost_of(SimpleNamespace(cost=8.4e-05)), 8.4e-05)
        self.assertIsNone(cost_of(None))
        self.assertIsNone(cost_of(SimpleNamespace()))

    def test_format_cost(self):
        self.assertEqual(format_cost(0.00042), "$0.0004")
        self.assertEqual(format_cost(0.042), "$0.042")
        self.assertEqual(format_cost(1.5), "$1.50")


class QuestionTagTests(unittest.TestCase):
    def test_split_tag(self):
        self.assertEqual(
            split_question_tag("Tell me about yourself.\nQUESTION: yes"),
            ("Tell me about yourself.", True),
        )
        self.assertEqual(
            split_question_tag("Thanks, that's all.\nquestion: No."),
            ("Thanks, that's all.", False),
        )
        self.assertEqual(split_question_tag("No tag here."), ("No tag here.", None))

    def _transcriber(self, reply, tag=True):
        client = Mock()
        client.chat.completions.create.return_value = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=reply))],
            usage=SimpleNamespace(cost=0.0001),
        )
        meter = UsageMeter()
        t = Transcriber(client, "m", tag_questions=tag, meter=meter)
        return t, client, meter

    def test_tagged_transcription_and_cost(self):
        import numpy as np

        t, client, meter = self._transcriber("Walk me through it.\nQUESTION: yes")
        self.assertEqual(
            t.transcribe_tagged(np.zeros(1600, dtype=np.float32)),
            ("Walk me through it.", True),
        )
        prompt = client.chat.completions.create.call_args.kwargs["messages"][0][
            "content"
        ][0]["text"]
        self.assertIn("QUESTION: yes", prompt)
        self.assertEqual(meter.session_cost, 0.0001)

    def test_untagged_mode_leaves_text_alone(self):
        import numpy as np

        t, client, _ = self._transcriber("Hello there.", tag=False)
        self.assertEqual(
            t.transcribe_tagged(np.zeros(1600, dtype=np.float32)),
            ("Hello there.", None),
        )
        prompt = client.chat.completions.create.call_args.kwargs["messages"][0][
            "content"
        ][0]["text"]
        self.assertNotIn("QUESTION", prompt)


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_user_settings_override_config_and_merge(self):
        cfg_path = self.dir / "config.yaml"
        cfg_path.write_text("overlay:\n  opacity: 0.5\n", encoding="utf-8")
        user = self.dir / "settings.local.yaml"
        save_user_settings({"overlay.opacity": 0.8}, user)
        save_user_settings({"ai.model": "x/y"}, user)
        cfg = load_config(cfg_path, user)
        self.assertEqual(cfg.get("overlay.opacity"), 0.8)
        self.assertEqual(cfg.get("ai.model"), "x/y")
        self.assertEqual(cfg.get("overlay.font_point_size"), 12)  # default kept
        self.assertEqual(
            cfg_path.read_text(encoding="utf-8"), "overlay:\n  opacity: 0.5\n"
        )

    def test_save_api_key_replaces_only_the_key_line(self):
        env = self.dir / ".env"
        env.write_text("# comment\nOPENROUTER_API_KEY=old\nOTHER=1\n", encoding="utf-8")
        old = os.environ.get(API_KEY_ENV)
        try:
            save_api_key("sk-or-new", env)
            self.assertEqual(
                env.read_text(encoding="utf-8"),
                "# comment\nOPENROUTER_API_KEY=sk-or-new\nOTHER=1\n",
            )
            self.assertEqual(os.environ[API_KEY_ENV], "sk-or-new")
            with self.assertRaises(ValueError):
                save_api_key("two\nlines", env)
        finally:
            if old is None:
                os.environ.pop(API_KEY_ENV, None)
            else:
                os.environ[API_KEY_ENV] = old

    def test_save_api_key_appends_when_missing(self):
        env = self.dir / ".env"
        env.write_text("OTHER=1", encoding="utf-8")
        old = os.environ.get(API_KEY_ENV)
        try:
            save_api_key("k", env)
            self.assertEqual(
                env.read_text(encoding="utf-8"), "OTHER=1\nOPENROUTER_API_KEY=k\n"
            )
        finally:
            if old is None:
                os.environ.pop(API_KEY_ENV, None)
            else:
                os.environ[API_KEY_ENV] = old


class SettingsDialogTests(unittest.TestCase):
    def make(self):
        self.saved = []
        cfg = load_config(user_path=None)
        dlg = SettingsDialog(
            cfg,
            hotkey_labels={"open_settings": "Ctrl+Alt+,"},
            on_save=lambda changes, key: self.saved.append((changes, key)),
            test_connection=lambda _key, _model: (True, "ok"),
            key_present=lambda: True,
        )
        dlg.load_values()
        return dlg

    def test_save_sends_only_changed_values(self):
        dlg = self.make()
        dlg._font.setValue(15)
        dlg._detection.setCurrentIndex(dlg._detection.findData("keywords"))
        dlg._save()
        self.assertEqual(
            self.saved,
            [
                (
                    {
                        "overlay.font_point_size": 15,
                        "ai.question_detection": "keywords",
                    },
                    None,
                )
            ],
        )

    def test_unchanged_save_sends_nothing_new(self):
        dlg = self.make()
        dlg._save()
        self.assertEqual(self.saved, [({}, None)])

    def test_new_key_is_passed_through(self):
        dlg = self.make()
        dlg._key_edit.setText("  sk-or-abc  ")
        dlg._save()
        self.assertEqual(self.saved[0][1], "sk-or-abc")


class TranscriptLineTests(unittest.TestCase):
    def test_clicking_a_line_emits_its_text(self):
        win = OverlayWindow(load_config(user_path=None))
        got = []
        win.answer_line.connect(got.append)
        win.set_transcript_lines([("Hi all.", False), ("Why Rust?", True)])
        win._on_line_clicked(QUrl("line:1"))
        win._on_line_clicked(QUrl("line:9"))  # stale index: ignored
        self.assertEqual(got, ["Why Rust?"])
        win.close()


if __name__ == "__main__":
    unittest.main()


class HedgeTests(unittest.TestCase):
    def test_slow_request_is_rescued_by_a_backup(self):
        import threading

        import numpy as np

        calls = []
        release = threading.Event()
        reply = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="Hello."))],
            usage=None,
        )

        def create(**_kw):
            calls.append(1)
            if len(calls) == 1:
                release.wait(5)  # first request "stalls"
            return reply

        client = Mock()
        client.chat.completions.create.side_effect = create
        t = Transcriber(client, "m", hedge_after_s=0.05)
        start = time.monotonic()
        self.assertEqual(t.transcribe(np.zeros(1600, dtype=np.float32)), "Hello.")
        self.assertLess(time.monotonic() - start, 1.0)
        self.assertEqual(len(calls), 2)
        release.set()

    def test_fast_request_sends_no_backup(self):
        import numpy as np

        t, client, _ = QuestionTagTests._transcriber(self, "Hi.", tag=False)
        t.hedge_after_s = 2.0
        t.transcribe(np.zeros(1600, dtype=np.float32))
        self.assertEqual(client.chat.completions.create.call_count, 1)
