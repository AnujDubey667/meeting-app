"""Settings window, opened with Ctrl+Alt+, (or automatically when no key is set).

Edits the common options without touching YAML. Saving applies the change to
the running app immediately and writes it to settings.local.yaml (see
src/config.py), so config.yaml's comments are never rewritten. The API key is
the exception: it goes to .env, where it already lives.

The window gets the same capture shield as the overlay. A settings panel that
shows up in a screen share would defeat the point of hiding the overlay.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from src.config import Config
from src.overlay.shield import apply_capture_shield

ANCHORS = ["top-right", "top-left", "bottom-right", "bottom-left"]
REASONING = [
    ("none", "Off: fastest, about 1s (recommended live)"),
    ("low", "Low: a little slower"),
    ("medium", "Medium: slower, more thorough"),
    ("default", "Model default: slowest in long interviews"),
]
DETECTION = [
    ("model", "AI model (more accurate, tiny extra cost)"),
    ("keywords", "Keyword rules (free, English only)"),
]

# Friendly hotkey names for the read-only reference list.
HOTKEY_NAMES = {
    "answer_now": "Answer the last spoken question",
    "toggle_auto": "Turn auto-answer on/off",
    "analyze_screen": "Analyze the screen",
    "history_prev": "Previous answer",
    "history_next": "Next answer",
    "toggle_visible": "Hide / show the panel",
    "toggle_clickthrough": "Click-through on/off",
    "open_settings": "Open these settings",
    "emergency_erase": "Emergency erase and quit",
    "quit": "Quit",
}

_STYLE = """
QDialog { background: #16181c; }
QWidget { color: #e6edf3; font-size: 12px; }
QGroupBox { border: 1px solid rgba(88,166,255,90); border-radius: 8px;
            margin-top: 14px; padding: 10px 8px 6px 8px; }
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px;
                   color: #58a6ff; font-weight: 600; }
QLineEdit, QSpinBox, QComboBox { background: rgba(255,255,255,18);
    border: 1px solid rgba(88,166,255,110); border-radius: 6px; padding: 4px 6px; }
QComboBox QAbstractItemView { background: #1f2329; color: #e6edf3; }
QPushButton { background: rgba(88,166,255,40); border: 1px solid rgba(88,166,255,120);
              border-radius: 6px; padding: 5px 12px; }
QPushButton:hover { background: rgba(88,166,255,80); }
QPushButton#primary { background: #1f6feb; border-color: #388bfd; font-weight: 600; }
QScrollArea, QScrollArea > QWidget > QWidget#body { border: none;
    background: transparent; }
QScrollArea > QWidget { background: transparent; }
QCheckBox { spacing: 6px; }
QLabel#muted { color: #8b949e; font-size: 11px; }
"""


class _TestSignals(QObject):
    finished = Signal(bool, str)


class SettingsDialog(QDialog):
    def __init__(
        self,
        cfg: Config,
        hotkey_labels: dict[str, str],
        on_save: Callable[[dict[str, Any], str | None], None],
        test_connection: Callable[[str | None, str], tuple[bool, str]],
        key_present: Callable[[], bool],
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._cfg = cfg
        self._on_save = on_save
        self._test_connection = test_connection
        self._key_present = key_present
        self._shielded = False
        self._signals = _TestSignals()
        self._signals.finished.connect(self._show_test_result)

        self.setWindowTitle("Meeting Assistant — Settings")
        self.setWindowFlags(
            Qt.WindowType.Dialog
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowCloseButtonHint
        )
        self.setStyleSheet(_STYLE)
        self.resize(560, 680)
        self._build(hotkey_labels)

    # --- layout --------------------------------------------------------------
    def _build(self, hotkey_labels: dict[str, str]) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)

        self._shield_label = QLabel("")
        self._shield_label.setObjectName("muted")
        root.addWidget(self._shield_label)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        body.setObjectName("body")
        col = QVBoxLayout(body)
        col.setContentsMargins(0, 0, 6, 0)
        scroll.setWidget(body)
        root.addWidget(scroll, stretch=1)

        # Connection
        box, form = self._group("Connection (OpenRouter)")
        self._key_status = QLabel()
        form.addRow("API key", self._key_status)
        self._key_edit = QLineEdit()
        self._key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self._key_edit.setPlaceholderText("Paste a new key to replace it (sk-or-…)")
        form.addRow("New key", self._key_edit)
        test_row = QHBoxLayout()
        self._test_btn = QPushButton("Test connection")
        self._test_btn.clicked.connect(self._run_test)
        self._test_result = QLabel("")
        self._test_result.setWordWrap(True)
        test_row.addWidget(self._test_btn)
        test_row.addWidget(self._test_result, stretch=1)
        form.addRow("", self._wrap(test_row))
        col.addWidget(box)

        # Answers
        box, form = self._group("Answers")
        self._model = QLineEdit()
        self._model.setPlaceholderText("e.g. openai/gpt-5.2")
        form.addRow("Answer model", self._model)
        self._max_tokens = QSpinBox()
        self._max_tokens.setRange(200, 8000)
        self._max_tokens.setSingleStep(100)
        form.addRow("Max answer tokens", self._max_tokens)
        self._reasoning = QComboBox()
        for key, label in REASONING:
            self._reasoning.addItem(label, key)
        form.addRow("Thinking", self._reasoning)
        self._auto = QCheckBox("Answer automatically when the speaker stops")
        form.addRow("Auto-answer", self._auto)
        self._delay = QSpinBox()
        self._delay.setRange(300, 5000)
        self._delay.setSingleStep(100)
        self._delay.setSuffix(" ms")
        self._delay.setToolTip(
            "How long the speaker must be silent before auto-answer starts. "
            "Lower is faster but may answer during a pause mid-question."
        )
        form.addRow("Silence before answering", self._delay)
        self._screen = QCheckBox("Allow screen analysis (sends a screenshot)")
        form.addRow("Screen", self._screen)
        col.addWidget(box)

        # Listening
        box, form = self._group("Listening")
        self._stt_model = QLineEdit()
        self._stt_model.setPlaceholderText("e.g. google/gemini-3.1-flash-lite")
        form.addRow("Transcription model", self._stt_model)
        self._language = QLineEdit()
        self._language.setPlaceholderText("e.g. en")
        form.addRow("Language", self._language)
        self._detection = QComboBox()
        for key, label in DETECTION:
            self._detection.addItem(label, key)
        form.addRow("Spot questions with", self._detection)
        col.addWidget(box)

        # Appearance
        box, form = self._group("Appearance")
        op_row = QHBoxLayout()
        self._opacity = QSlider(Qt.Orientation.Horizontal)
        self._opacity.setRange(30, 100)
        self._opacity_label = QLabel()
        self._opacity.valueChanged.connect(
            lambda v: self._opacity_label.setText(f"{v}%")
        )
        op_row.addWidget(self._opacity, stretch=1)
        op_row.addWidget(self._opacity_label)
        form.addRow("Opacity", self._wrap(op_row))
        self._font = QSpinBox()
        self._font.setRange(8, 24)
        self._font.setSuffix(" pt")
        form.addRow("Text size", self._font)
        self._anchor = QComboBox()
        self._anchor.addItems(ANCHORS)
        form.addRow("Corner", self._anchor)
        self._monitor = QComboBox()
        for i, screen in enumerate(QGuiApplication.screens()):
            self._monitor.addItem(f"{i}: {screen.name()}", i)
        form.addRow("Monitor", self._monitor)
        self._usage = QCheckBox("Show response time and cost in the status row")
        form.addRow("Usage", self._usage)
        col.addWidget(box)

        # Hotkeys (reference)
        box, form = self._group("Hotkeys")
        for action, name in HOTKEY_NAMES.items():
            if action in hotkey_labels:
                form.addRow(name, QLabel(hotkey_labels[action]))
        if "move_left" in hotkey_labels:
            mods = hotkey_labels["move_left"].rsplit("+", 1)[0]
            form.addRow("Move the panel", QLabel(f"{mods}+Arrow keys"))
        col.addWidget(box)
        col.addStretch(1)

        note = QLabel(
            "Saved to settings.local.yaml. Changes apply right away. "
            "Esc or Cancel closes without saving."
        )
        note.setObjectName("muted")
        note.setWordWrap(True)
        root.addWidget(note)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        save = QPushButton("Save")
        save.setObjectName("primary")
        save.setDefault(True)
        save.clicked.connect(self._save)
        buttons.addWidget(cancel)
        buttons.addWidget(save)
        root.addLayout(buttons)

    def _group(self, title: str) -> tuple[QGroupBox, QFormLayout]:
        box = QGroupBox(title)
        form = QFormLayout(box)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(8)
        return box, form

    @staticmethod
    def _wrap(layout) -> QWidget:
        w = QWidget()
        layout.setContentsMargins(0, 0, 0, 0)
        w.setLayout(layout)
        return w

    # --- values <-> config ---------------------------------------------------
    def _current(self) -> dict[str, Any]:
        return {
            "ai.model": self._model.text().strip(),
            "ai.max_answer_tokens": self._max_tokens.value(),
            "ai.reasoning_effort": self._reasoning.currentData(),
            "ai.auto_answer": self._auto.isChecked(),
            "ai.auto_answer_delay_ms": self._delay.value(),
            "ai.question_detection": self._detection.currentData(),
            "screen.enabled": self._screen.isChecked(),
            "stt.model": self._stt_model.text().strip(),
            "stt.language": self._language.text().strip() or "en",
            "overlay.opacity": round(self._opacity.value() / 100, 2),
            "overlay.font_point_size": self._font.value(),
            "overlay.anchor": self._anchor.currentText(),
            "overlay.target_monitor": self._monitor.currentData(),
            "overlay.show_usage": self._usage.isChecked(),
        }

    def load_values(self) -> None:
        """Fill the fields from the live config (call before showing)."""
        c = self._cfg
        self._model.setText(str(c.get("ai.model", "")))
        self._max_tokens.setValue(int(c.get("ai.max_answer_tokens", 1500)))
        r = self._reasoning.findData(c.get("ai.reasoning_effort", "none"))
        self._reasoning.setCurrentIndex(max(0, r))
        self._auto.setChecked(bool(c.get("ai.auto_answer", True)))
        self._delay.setValue(int(c.get("ai.auto_answer_delay_ms", 700)))
        idx = self._detection.findData(c.get("ai.question_detection", "model"))
        self._detection.setCurrentIndex(max(0, idx))
        self._screen.setChecked(bool(c.get("screen.enabled", True)))
        self._stt_model.setText(str(c.get("stt.model", "")))
        self._language.setText(str(c.get("stt.language", "en")))
        self._opacity.setValue(round(float(c.get("overlay.opacity", 0.92)) * 100))
        self._opacity_label.setText(f"{self._opacity.value()}%")
        self._font.setValue(int(c.get("overlay.font_point_size", 12)))
        anchor = str(c.get("overlay.anchor", "top-right"))
        self._anchor.setCurrentIndex(max(0, self._anchor.findText(anchor)))
        mon = self._monitor.findData(int(c.get("overlay.target_monitor", 0)))
        self._monitor.setCurrentIndex(max(0, mon))
        self._usage.setChecked(bool(c.get("overlay.show_usage", True)))
        self._key_edit.clear()
        self._test_result.clear()
        self._refresh_key_status()

    def _refresh_key_status(self) -> None:
        if self._key_present():
            self._key_status.setText("Set ✓ (hidden)")
            self._key_status.setStyleSheet("color:#3fb950;")
        else:
            self._key_status.setText("Not set. Paste your key below.")
            self._key_status.setStyleSheet("color:#f85149; font-weight:600;")

    def _save(self) -> None:
        values = self._current()
        if not values["ai.model"] or not values["stt.model"]:
            self._test_result.setText("Model names can't be empty.")
            self._test_result.setStyleSheet("color:#f85149;")
            return
        changes = {k: v for k, v in values.items() if v != self._cfg.get(k)}
        new_key = self._key_edit.text().strip() or None
        self._on_save(changes, new_key)
        self.accept()

    # --- connection test (off the UI thread) ---------------------------------
    def _run_test(self) -> None:
        self._test_btn.setEnabled(False)
        self._test_result.setStyleSheet("color:#8b949e;")
        self._test_result.setText("Testing…")
        key = self._key_edit.text().strip() or None
        model = self._model.text().strip() or str(self._cfg.get("ai.model"))

        def work():
            try:
                ok, msg = self._test_connection(key, model)
            except Exception as e:  # noqa: BLE001
                ok, msg = False, f"{type(e).__name__}: {e}"
            self._signals.finished.emit(ok, msg)

        threading.Thread(target=work, name="settings-test", daemon=True).start()

    def _show_test_result(self, ok: bool, msg: str) -> None:
        self._test_btn.setEnabled(True)
        self._test_result.setText(("✓ " if ok else "✗ ") + msg)
        self._test_result.setStyleSheet(f"color:{'#3fb950' if ok else '#f85149'};")

    # --- capture shield ------------------------------------------------------
    def showEvent(self, event):  # noqa: N802 (Qt override)
        super().showEvent(event)
        if not self._shielded:
            self._shielded = True
            result = apply_capture_shield(self)
            if result.hidden:
                self._shield_label.setText("This window is hidden from screen share ✓")
                self._shield_label.setStyleSheet("color:#3fb950; font-size:11px;")
            else:
                self._shield_label.setText(
                    "⚠ This window is VISIBLE in screen share on this platform."
                )
                self._shield_label.setStyleSheet(
                    "color:#f85149; font-size:11px; font-weight:600;"
                )
