"""Overlay behavior that protects a live session: Esc and error notices."""

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from src.config import load_config
from src.core.errors import friendly_error
from src.overlay.window import OverlayWindow

_app = QApplication.instance() or QApplication([])


class EscapeTests(unittest.TestCase):
    def setUp(self):
        self.win = OverlayWindow(load_config())
        self.win.show()
        self.quit_calls = 0
        _app.aboutToQuit.connect(self._count_quit)

    def tearDown(self):
        _app.aboutToQuit.disconnect(self._count_quit)
        self.win.close()

    def _count_quit(self):
        self.quit_calls += 1

    def test_esc_in_chat_box_clears_text_and_keeps_running(self):
        self.win._input.setText("half-typed question")
        QTest.keyClick(self.win._input, Qt.Key.Key_Escape)
        self.assertEqual(self.win._input.text(), "")
        self.assertTrue(self.win.isVisible())

    def test_esc_with_empty_box_hides_instead_of_quitting(self):
        QTest.keyClick(self.win._input, Qt.Key.Key_Escape)
        _app.processEvents()
        self.assertFalse(self.win.isVisible())
        self.assertEqual(self.quit_calls, 0)


class NoticeTests(unittest.TestCase):
    def setUp(self):
        self.win = OverlayWindow(load_config())
        self.win.show()

    def tearDown(self):
        self.win.close()

    def test_error_notice_shows_and_clears_on_recovery(self):
        self.win.set_status("claude", "error")
        self.win.show_notice("Can't reach OpenRouter.", "error", detail="raw")
        self.assertIn("Can't reach OpenRouter.", self.win.notice_text)
        self.win.set_status("claude", "ready")
        self.assertEqual(self.win.notice_text, "")

    def test_expiry_keeps_an_error_that_is_still_current(self):
        self.win.set_status("capture", "error")
        self.win.show_notice("Can't capture system audio.", "error")
        self.win._notice_expired()
        self.assertNotEqual(self.win.notice_text, "")

    def test_expiry_hides_a_warning(self):
        self.win.show_notice("Notes were cut off.", "warn")
        self.win._notice_expired()
        self.assertEqual(self.win.notice_text, "")

    def test_context_summary_in_header(self):
        self.win.set_context_summary("notes: 2 files")
        self.assertIn("notes: 2 files", self.win._hint.text())


class FriendlyErrorTests(unittest.TestCase):
    def test_known_failures_get_plain_messages(self):
        cases = {
            "AuthenticationError: Error code: 401 - No auth credentials found": "key",
            "Error code: 402 - Insufficient credits": "credits",
            "RateLimitError: Error code: 429": "rate-limiting",
            "APIConnectionError: Connection error.": "internet",
            "MissingApiKeyError: OPENROUTER_API_KEY is not set.": ".env",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertIn(expected, friendly_error(raw))

    def test_unknown_error_is_shortened_raw_text(self):
        self.assertEqual(friendly_error("something odd"), "something odd")
        self.assertLessEqual(len(friendly_error("x" * 500)), 180)


if __name__ == "__main__":
    unittest.main()
