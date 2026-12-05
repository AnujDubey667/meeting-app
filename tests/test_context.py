"""Personal notes in context/ reach the system prompt, capped and flagged."""

import tempfile
import unittest
from pathlib import Path

from src.ai.context import ContextNotes, build_system_prompt, load_context


class LoadContextTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, name, text):
        (self.dir / name).write_text(text, encoding="utf-8")

    def test_reads_notes_in_name_order_and_skips_readme(self):
        self.write("b.txt", "Second fact.")
        self.write("a.md", "First fact.")
        self.write("README.md", "Instructions, not facts.")
        self.write("photo.png", "not text")
        self.write("empty.md", "   ")
        notes = load_context(2500, self.dir)
        self.assertEqual(notes.files, ["a.md", "b.txt"])
        self.assertLess(notes.text.index("First"), notes.text.index("Second"))
        self.assertNotIn("Instructions", notes.text)
        self.assertFalse(notes.truncated)

    def test_truncates_at_token_cap(self):
        self.write("me.md", "x" * 1000)
        notes = load_context(100, self.dir)  # ~400 characters
        self.assertTrue(notes.truncated)
        self.assertLessEqual(len(notes.text), 400)

    def test_missing_directory_is_empty(self):
        notes = load_context(2500, self.dir / "nope")
        self.assertEqual(notes.files, [])
        self.assertEqual(notes.text, "")


class BuildSystemPromptTests(unittest.TestCase):
    def test_no_notes_keeps_base_prompt(self):
        self.assertEqual(build_system_prompt(ContextNotes(), base="BASE"), "BASE")

    def test_notes_are_appended(self):
        prompt = build_system_prompt(
            ContextNotes(text="Role: backend engineer", files=["me.md"]), base="BASE"
        )
        self.assertTrue(prompt.startswith("BASE"))
        self.assertIn("Role: backend engineer", prompt)


if __name__ == "__main__":
    unittest.main()
