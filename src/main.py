r"""Entry point.

Run from the project root so `src` is importable:
    .venv\Scripts\python.exe -m src.main            # live overlay + hotkeys + chat
    .venv\Scripts\python.exe -m src.main --demo --hold        # interactive demo
    .venv\Scripts\python.exe -m src.main --demo --seconds 3   # quick self-check

Needs OPENROUTER_API_KEY in .env:
  - Listens to system audio, transcribes it, and answers spoken questions
    (automatically when auto-answer is on, or with Ctrl+Alt+A).
  - Chat box: type a question, Enter -> streamed answer (remembers context).
  - Ctrl+Alt+S: analyze the screen; follow-up questions keep that image in context.
  - Personal notes in context/*.md are added to every answer's instructions.
"""

from __future__ import annotations

import argparse
import re
import sys
import threading
import time
from collections import deque

from dotenv import load_dotenv
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from src.ai.client import api_key_present, make_client, model_id, save_api_key
from src.ai.context import build_system_prompt, load_context
from src.ai.conversation import Conversation
from src.ai.screen import capture_monitor_png
from src.ai.worker import StreamWorker
from src.config import load_config, save_user_settings
from src.core.errors import friendly_error
from src.core.instance import acquire_single_instance
from src.core.pipeline import Pipeline
from src.core.usage import UsageMeter
from src.overlay.hotkeys import HotkeyManager
from src.overlay.settings import SettingsDialog
from src.overlay.window import OverlayWindow
from src.platform import os_name, shield_capability

_DEMO_TRANSCRIPT = (
    "Them: Can you give us a quick status on the billing migration, and are we "
    "still on track for the end of the month?"
)
_DEMO_ANSWER = (
    "Say this:\n"
    "• Ledger API cutover is done in staging; prod is behind a flag.\n"
    "• On track for month-end for the read path; write path needs 2 more days.\n"
    "• Risk: reconciliation job still manual — I'll confirm the date by Thursday."
)


def _check_capture_shield(acknowledged: bool) -> bool:
    """Gate startup on whether the overlay can actually be hidden.

    On Windows this passes silently. Everywhere else the overlay is visible to
    anyone you share your screen with, and starting up as though it weren't
    would be the single most damaging thing this program could do — so we refuse
    unless the user has explicitly said they understand.
    """
    cap = shield_capability()
    if cap.hides_from_screen_share:
        return True

    # Deliberately ASCII-only: this is the one message that must never render as
    # mojibake in a terminal with a legacy code page.
    if acknowledged:
        print("=" * 62)
        print("  WARNING: capture shield UNAVAILABLE - overlay IS visible")
        print(f"  {os_name()}")
        for line in _wrap(cap.detail, 58):
            print(f"    {line}")
        print("  Running anyway (--i-know-its-visible).")
        print("=" * 62)
        return True

    print()
    print("  REFUSING TO START")
    print("  " + "-" * 40)
    print(f"  Platform: {os_name()}")
    print("  Capture shield: UNAVAILABLE")
    print()
    for line in _wrap(cap.detail, 46):
        print(f"  {line}")
    print()
    print("  This overlay WILL be visible to everyone")
    print("  if you share your screen.")
    print()
    print("  Re-run with --i-know-its-visible if that")
    print("  is acceptable for your use case.")
    print()
    return False


def _wrap(text: str, width: int) -> list[str]:
    words, lines, cur = text.split(), [], ""
    for w in words:
        if cur and len(cur) + 1 + len(w) > width:
            lines.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}".strip()
    if cur:
        lines.append(cur)
    return lines


# Follow-up quick actions: refine the CURRENT answer (uses conversation memory).
_FOLLOWUP_PROMPTS = {
    "shorter": "Make that shorter — just the key point in one or two sentences.",
    "deeper": (
        "Explain the key mechanism or tradeoff in more depth, in natural spoken "
        "language. Add useful detail without repeating the previous answer."
    ),
    "example": "Explain that with a concrete example.",
    "code": "Show me the code for that, as plain pasteable lines.",
    "natural": (
        "Rewrite that as a crisp spoken interview answer in everyday professional "
        "English. Keep the technical substance, remove filler and formal phrasing, "
        "and use natural contractions. No invented personal experience."
    ),
}

_Q_WORDS = {
    "what",
    "what's",
    "why",
    "how",
    "when",
    "where",
    "who",
    "which",
    "whose",
    "can",
    "could",
    "would",
    "will",
    "do",
    "does",
    "did",
    "is",
    "are",
    "should",
    "tell",
    "explain",
    "describe",
    "define",
    "give",
    "walk",
    "have",
}
_Q_STARTS = (
    "tell me",
    "walk me",
    "how would",
    "what is",
    "what's",
    "can you",
    "could you",
    "would you",
    "do you",
    "have you",
    "explain",
    "describe",
    "give me",
    "what are",
    "why do",
    "how do",
)


def looks_like_question(text: str) -> bool:
    """Heuristic: does this utterance read like a question to answer?"""
    t = text.strip().lower()
    if not t:
        return False
    t = re.sub(r"^(?:(?:okay|ok|so|well|hey|um|uh)[,\s]+)+", "", t)
    if re.fullmatch(r"(?:can|could) you hear me[?.!]*", t):
        return False
    if t.startswith(("i was wondering", "i wonder", "i'd like to know")):
        return True
    if re.match(r"^what (?:we|i|they|you) (?:did|do|said|need)\b", t):
        return t.endswith("?")
    if t.endswith("?"):
        return True
    if any(t.startswith(p) for p in _Q_STARTS):
        return True
    first = t.split()[0].strip(",.")
    return first in _Q_WORDS


def _print_hotkey_help(hk: HotkeyManager) -> None:
    labels = hk.labels()
    print("Hotkeys (work even while the meeting app is focused):")
    print(
        f"  answer spoken Q ..... {labels['answer_now']}  "
        "(or focus chat box if silent)"
    )
    print(f"  toggle auto-answer .. {labels['toggle_auto']}")
    print(
        f"  prev / next answer .. {labels['history_prev']} / {labels['history_next']}"
    )
    print(f"  analyze SCREEN ...... {labels['analyze_screen']}")
    print(f"  EMERGENCY ERASE ..... {labels['emergency_erase']}")
    print(f"  show / hide ......... {labels['toggle_visible']}")
    print(f"  click-through toggle  {labels['toggle_clickthrough']}")
    print(f"  SETTINGS ............ {labels['open_settings']}")
    print(f"  move ................ {labels['move_left']} / Right / Up / Down")
    print(f"  quit ................ {labels['quit']}")
    if hk.failures:
        print(
            f"  [warn] failed to register (in use by another app?): "
            f"{', '.join(hk.failures)}"
        )
    if hk.permission_hint:
        print()
        for i, line in enumerate(_wrap(hk.permission_hint, 68)):
            print(f"  [!] {line}" if i == 0 else f"      {line}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--demo",
        action="store_true",
        help="inject placeholder content and healthy statuses",
    )
    ap.add_argument(
        "--seconds",
        type=float,
        default=0.0,
        help="auto-quit after N seconds (0 = stay open)",
    )
    ap.add_argument(
        "--hold",
        action="store_true",
        help="stay open (for a manual screen-share / hotkey test)",
    )
    ap.add_argument(
        "--i-know-its-visible",
        action="store_true",
        help="run on a platform where the overlay CANNOT be hidden "
        "from screen capture (macOS/Linux)",
    )
    args = ap.parse_args()

    if not _check_capture_shield(args.i_know_its_visible):
        return 2

    if not args.demo and not acquire_single_instance():
        print("Meeting Assistant is already running (Ctrl+Alt+Q to quit it).")
        return 0

    load_dotenv()  # OPENROUTER_API_KEY for chat, screen analysis, STT
    cfg = load_config()
    app = QApplication(sys.argv)
    # We own the lifecycle explicitly (quit hotkey / Esc / --seconds timer). A
    # translucent Qt.Tool overlay isn't counted toward quitOnLastWindowClosed.
    app.setQuitOnLastWindowClosed(False)
    win = OverlayWindow(cfg)
    win.show()

    if args.demo:
        win.set_transcript(_DEMO_TRANSCRIPT)
        win.append_answer(_DEMO_ANSWER)
        win.set_status("capture", "active")
        win.set_status("stt", "ready")
        win.set_status("claude", "ready")

    def report_error(raw: str) -> None:
        """Explain a failure in the panel (the shortcut has no console)."""
        print(f"[error] {raw}")
        win.show_notice(friendly_error(raw), "error", detail=raw)

    # --- personal notes (context/*.md) -> system prompt ---------------------
    notes = load_context(int(cfg.get("ai.max_context_tokens", 2500)))
    if notes.files:
        n = len(notes.files)
        win.set_context_summary(f"notes: {n} file{'s' if n != 1 else ''}")
        print(f"[context] using {', '.join(notes.files)} (~{notes.est_tokens} tokens)")
    if notes.truncated:
        msg = (
            "Your context notes are longer than ai.max_context_tokens, so the end "
            "was cut off. Keep the most useful facts near the top."
        )
        print(f"[context] {msg}")
        win.show_notice(msg, "warn")

    # --- OpenRouter wiring (lazy: only built when a network action first fires)
    _client: dict = {"c": None}
    _conv: dict = {"c": None}
    meter = UsageMeter()  # response time + cost, shown in the status row

    def refresh_usage() -> None:
        win.set_usage_text(meter.summary())

    _workers: set[StreamWorker] = set()
    _state = {"busy": False, "closing": False}

    def get_client():
        """OpenRouter client for chat, screen analysis and transcription."""
        if _client["c"] is None:
            _client["c"] = make_client()
        return _client["c"]

    def get_conversation() -> Conversation:
        if _conv["c"] is None:
            _conv["c"] = Conversation(
                get_client(),
                model=model_id(str(cfg.get("ai.model", "openai/gpt-5.2"))),
                max_tokens=int(cfg.get("ai.max_answer_tokens", 900)),
                system=build_system_prompt(notes),
                meter=meter,
                reasoning_effort=str(cfg.get("ai.reasoning_effort", "none")),
            )
        return _conv["c"]

    def conversation_or_report() -> Conversation | None:
        try:
            return get_conversation()
        except Exception as e:  # noqa: BLE001 - usually a missing key
            report_error(f"{type(e).__name__}: {e}")
            win.set_status("claude", "error")
            return None

    _requests: deque = deque()

    def stop_requests():
        _state["closing"] = True
        _requests.clear()
        _auto_timer.stop()

    app.aboutToQuit.connect(stop_requests)

    def stream_into_answer(factory) -> None:
        """Run a text-chunk generator in a worker and stream it into the panel."""
        if _state["closing"]:
            return
        if _state["busy"]:
            _requests.append(factory)
            return
        _state["busy"] = True
        win.begin_stream()  # clears answer, snaps history view to "live"
        win.set_status("claude", "streaming")
        worker = StreamWorker(factory)
        worker.chunk.connect(win.append_answer)

        def _done():
            win.commit_answer()  # store this turn in the browsable history
            win.set_status("claude", "ready")
            refresh_usage()
            _state["busy"] = False
            _workers.discard(worker)
            if _requests:
                stream_into_answer(_requests.popleft())

        def _fail(msg):
            win.append_answer(f"\n[error: {friendly_error(msg)}]")
            win.commit_answer()
            win.set_status("claude", "error")
            report_error(msg)
            refresh_usage()
            _state["busy"] = False
            _workers.discard(worker)
            if _requests:
                stream_into_answer(_requests.popleft())

        worker.done.connect(_done)
        worker.failed.connect(_fail)
        _workers.add(worker)
        worker.start()

    # Always-on listening. `_heard` is the rolling transcript shown on screen;
    # `_pending` is only the speech SINCE the last answer — i.e. the current
    # question. Answering consumes `_pending` and clears it, so we're instantly
    # ready for the next question no matter when it comes.
    # Each entry is (text, is_question).
    _heard: deque[tuple[str, bool]] = deque(maxlen=8)
    _pending: list[tuple[str, bool]] = []
    _auto = {"on": bool(cfg.get("ai.auto_answer", True))}
    _auto_timer = QTimer()
    _auto_timer.setSingleShot(True)

    def _auto_delay() -> int:
        """Silence (ms since speech was last heard) that ends a turn."""
        return int(cfg.get("ai.auto_answer_delay_ms", 700))

    def _pending_has_question() -> bool:
        return any(is_q for _, is_q in _pending)

    def classify(text: str, model_flag: bool | None) -> bool:
        """The model's tag when enabled and present; keyword rules otherwise."""
        use_model = cfg.get("ai.question_detection", "model") == "model"
        if use_model and model_flag is not None:
            return bool(model_flag)
        return looks_like_question(text)

    def on_transcript(text: str, model_flag: object = None) -> None:
        flag = model_flag if isinstance(model_flag, bool) else None
        entry = (text, classify(text, flag))
        _heard.append(entry)
        _pending.append(entry)
        if len(_pending) > 12:  # cap if a question is never answered
            del _pending[:-12]
        win.set_transcript_lines(list(_heard))
        refresh_usage()  # transcription adds to the session cost

        is_q = _pending_has_question()
        if _auto["on"]:
            # Watch for the end of the turn; auto_fire answers the moment the
            # speaker has stopped and the last words are transcribed.
            if is_q or _auto_timer.isActive():
                if is_q:
                    win.notify_question("Question detected — answering when they stop…")
                _auto_timer.start(0)
            else:
                win.clear_question()
        else:
            if is_q:
                win.notify_question("Press Ctrl+Alt+A to answer this")
            else:
                win.clear_question()

    def auto_fire() -> None:
        """Answer as soon as the turn is over: nobody has spoken for
        _auto_delay() and every chunk of the question has been transcribed.
        Polls briefly until then (cheap: two reads, no network)."""
        if not _auto["on"] or not _pending_has_question():
            win.clear_question()
            return
        pipe = _pipe["p"]
        if pipe is not None and (
            pipe.in_flight() > 0 or pipe.seconds_since_speech() * 1000 < _auto_delay()
        ):
            _auto_timer.start(60)  # still talking or still transcribing
            return
        if _state["busy"]:
            _auto_timer.start(150)  # a response is streaming; retry shortly
            return
        answer_last_spoken()

    _auto_timer.timeout.connect(auto_fire)

    def on_followup(key: str) -> None:
        prompt = _FOLLOWUP_PROMPTS.get(key)
        if not prompt:
            return
        conv = conversation_or_report()
        if conv is None:
            return
        stream_into_answer(lambda: conv.ask_stream(prompt))

    def answer_last_spoken() -> None:
        """Answer the current question (speech since the last answer)."""
        question = " ".join(text for text, _ in _pending).strip()
        if not question:
            win.focus_input()  # nothing new heard — let them type
            return
        conv = conversation_or_report()
        if conv is None:
            return
        _pending.clear()  # consumed — ready for the next question immediately
        win.clear_question()
        stream_into_answer(lambda: conv.ask_stream(question))

    def on_line_clicked(text: str) -> None:
        """Answer exactly the clicked transcript line (e.g. a missed question)."""
        conv = conversation_or_report()
        if conv is None:
            return
        _auto_timer.stop()
        _pending.clear()  # it's being answered now; don't answer it twice
        win.clear_question()
        stream_into_answer(lambda: conv.ask_stream(text))

    def on_question(text: str) -> None:
        conv = conversation_or_report()
        if conv is None:
            return
        win.set_transcript(f"You asked: {text}")
        stream_into_answer(lambda: conv.ask_stream(text))

    def _grab_screen_png() -> bytes:
        """Screenshot the target monitor, keeping the overlay out of the shot.

        Where the capture shield works (Windows) the OS already excludes us. Where
        it doesn't, the panel would land in its own screenshot and the model would
        be looking at its own previous answer — so hide it for the grab.
        """
        idx = int(cfg.get("screen.target_monitor", 0))
        must_hide = not win.affinity_ok and win.isVisible()
        if not must_hide:
            return capture_monitor_png(idx)
        win.hide()
        # Let the compositor actually take the window down before we grab.
        QApplication.processEvents()
        time.sleep(0.12)
        try:
            return capture_monitor_png(idx)
        finally:
            win.show()
            QApplication.processEvents()

    def analyze_screen_action() -> None:
        if not cfg.get("screen.enabled", True):
            return
        conv = conversation_or_report()
        if conv is None:
            return
        try:
            png = _grab_screen_png()
        except Exception as e:  # noqa: BLE001
            win.set_status("claude", "error")
            report_error(f"Screenshot failed: {type(e).__name__}: {e}")
            return
        win.set_transcript("[screen captured — analyzing…]")
        question = str(cfg.get("screen.question", "What's on my screen?"))

        def screen_answer():
            conv.add_screen(png)
            yield from conv.ask_stream(question)

        stream_into_answer(screen_answer)

    win.submitted.connect(on_question)
    win.answer_line.connect(on_line_clicked)
    win.followup.connect(on_followup)
    win.set_auto(_auto["on"])

    def on_pipeline_message(msg: str) -> None:
        """Audio/transcription events: recoveries are news, the rest are errors."""
        low = msg.lower()
        if "recovered" in low or "switching" in low:
            print(f"[pipeline] {msg}")
            win.show_notice(msg[:1].upper() + msg[1:], "info")
        elif low.startswith("transcribe failed"):
            print(f"[pipeline] {msg}")
            win.show_notice(
                "A bit of speech couldn't be transcribed: " + friendly_error(msg),
                "warn",
                detail=msg,
            )
        else:
            report_error(msg)

    # --- live audio pipeline (capture -> VAD -> transcription) ----------------
    # Skipped in --demo so the placeholder text isn't overwritten by real audio.
    _pipe: dict[str, Pipeline | None] = {"p": None}

    def start_pipeline() -> None:
        if args.demo or _pipe["p"] is not None:
            return
        try:
            pipeline = Pipeline(cfg, get_client(), meter=meter)  # no model load yet
            pipeline.status.connect(win.set_status)
            pipeline.transcript.connect(on_transcript)
            pipeline.error.connect(on_pipeline_message)
            app.aboutToQuit.connect(pipeline.stop)
            _pipe["p"] = pipeline
            # Load the VAD (imports torch, ~1-2s) and start capture on a
            # BACKGROUND thread so the overlay is visible and interactive
            # immediately — status shows loading → ready as it comes up.
            threading.Thread(
                target=pipeline.start, name="pipeline-start", daemon=True
            ).start()
        except Exception as e:  # noqa: BLE001 - e.g. missing key / no loopback
            win.set_status("stt", "error")
            report_error(f"Listening not started: {type(e).__name__}: {e}")

    start_pipeline()

    # --- settings window (Ctrl+Alt+,) ----------------------------------------
    def test_connection(key: str | None, model: str) -> tuple[bool, str]:
        client = make_client(api_key=key, timeout=20.0, max_retries=0)
        try:
            client.chat.completions.create(
                model=model_id(model),
                messages=[{"role": "user", "content": "Reply with the word OK."}],
                max_completion_tokens=64,
            )
        except Exception as e:  # noqa: BLE001
            return False, friendly_error(f"{type(e).__name__}: {e}")
        finally:
            client.close()
        return True, f"Connected. {model_id(model)} answered."

    def apply_settings(changes: dict, new_key: str | None) -> None:
        if new_key:
            try:
                save_api_key(new_key)
            except Exception as e:  # noqa: BLE001
                report_error(f"Couldn't save the API key: {e}")
                return
            _client["c"] = None  # rebuild with the new key on next use
            if _conv["c"] is not None:
                _conv["c"].client = get_client()
            if _pipe["p"] is not None:
                _pipe["p"].transcriber.client = get_client()
        for dotted, value in changes.items():
            cfg.set(dotted, value)
        if changes:
            try:
                save_user_settings(changes)
            except Exception as e:  # noqa: BLE001
                report_error(f"Settings applied but not saved: {e}")
        # Apply live.
        conv = _conv["c"]
        if conv is not None:
            conv.model = model_id(str(cfg.get("ai.model")))
            conv.max_tokens = int(cfg.get("ai.max_answer_tokens", 1500))
            conv.reasoning_effort = str(cfg.get("ai.reasoning_effort", "none"))
        pipe = _pipe["p"]
        if pipe is not None:
            pipe.transcriber.model = str(cfg.get("stt.model"))
            pipe.transcriber.language = str(cfg.get("stt.language", "en"))
            pipe.transcriber.tag_questions = (
                cfg.get("ai.question_detection", "model") == "model"
            )
        if "ai.auto_answer" in changes:
            _auto["on"] = bool(cfg.get("ai.auto_answer"))
            win.set_auto(_auto["on"])
            if not _auto["on"]:
                _auto_timer.stop()
                win.clear_question()
        win.apply_appearance()
        refresh_usage()
        if new_key or changes:
            win.show_notice("Settings saved.", "info")
        if new_key:
            start_pipeline()  # listening may not have started without a key

    _settings: dict[str, SettingsDialog | None] = {"d": None}

    def open_settings() -> None:
        dlg = _settings["d"]
        if dlg is None:
            dlg = SettingsDialog(
                cfg,
                hotkey_labels=hk.labels(),
                on_save=apply_settings,
                test_connection=test_connection,
                key_present=api_key_present,
            )
            _settings["d"] = dlg
        if dlg.isVisible():
            dlg.raise_()
            dlg.activateWindow()
            return
        dlg.load_values()
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    # --- global hotkeys ------------------------------------------------------
    hk = HotkeyManager()

    def on_action(action: str) -> None:
        if action == "quit":
            QApplication.quit()
        elif action == "toggle_visible":
            win.toggle_visibility()
        elif action == "toggle_clickthrough":
            win.toggle_click_through()
        elif action.startswith("move_"):
            win.nudge(action.split("_", 1)[1])
        elif action == "history_prev":
            win.history_prev()
        elif action == "history_next":
            win.history_next()
        elif action == "answer_now":
            answer_last_spoken()
        elif action == "open_settings":
            open_settings()
        elif action == "toggle_auto":
            _auto["on"] = not _auto["on"]
            cfg.set("ai.auto_answer", _auto["on"])  # in memory; Settings shows it
            win.set_auto(_auto["on"])
            if not _auto["on"]:
                _auto_timer.stop()
                win.clear_question()
        elif action == "analyze_screen":
            analyze_screen_action()
        elif action == "emergency_erase":
            stop_requests()
            win.emergency_erase()
            QTimer.singleShot(300, QApplication.quit)

    hk.triggered.connect(on_action)
    hk.start()
    app.aboutToQuit.connect(hk.stop)
    _print_hotkey_help(hk)

    if not args.demo and not api_key_present():
        # First run: there's nothing useful to do without a key.
        win.show_notice("Add your OpenRouter API key in Settings to start.", "warn")
        QTimer.singleShot(300, open_settings)

    if args.seconds > 0 and not args.hold:
        QTimer.singleShot(int(args.seconds * 1000), QApplication.quit)

    app.exec()

    print("=" * 60)
    print(f"overlay + hotkeys + chat + screen analysis  ({os_name()})")
    n_ok = len(hk.labels()) - len(hk.failures)
    shield = win.shield
    mark = "PASS" if win.affinity_ok and not hk.failures else "PARTIAL"
    print(
        f"[{mark}] capture shield: {shield.status_label if shield else 'unknown'}; "
        f"hotkeys: {n_ok}/{len(hk.labels())}"
    )
    if shield is not None and not shield.hidden:
        print(f"        {shield.detail}")
    print("=" * 60)
    return 0 if win.affinity_ok else 1


if __name__ == "__main__":
    sys.exit(main())
