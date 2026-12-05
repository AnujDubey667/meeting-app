# Real-Time Meeting Answer Assistant

A desktop tool that listens to your meeting, transcribes what the other people
say, and shows AI-generated suggested answers on an overlay panel. On Windows
that overlay is **hidden from most screen-capture paths** (Zoom / Teams / Meet),
so it doesn't leak into a shared screen.

> **Read [Platform support](#platform-support) before using this on macOS or
> Linux.** The overlay can only be hidden on Windows. That isn't a missing
> feature — no API exists to do it anywhere else, so on those platforms the
> panel is visible to everyone you share your screen with. The app refuses to
> start there unless you explicitly acknowledge it.

> **Privacy:** with the default config, meeting audio and (on demand) a
> screenshot of your monitor are sent to OpenRouter (and on to the model's
> vendor, e.g. OpenAI or Google). Nothing is written to disk
> unless you enable debug logging. See [Privacy & data flow](#privacy--data-flow).

---

## What it does

- **Hears the meeting.** Captures system output audio — what you hear through
  your speakers/headphones, *not* your own mic.
- **Transcribes speech only.** A local Silero VAD trims silence so only actual
  speech is uploaded (saves cost and latency, and avoids Whisper's silence
  hallucinations).
- **Answers automatically.** When the speaker stops and the last utterance looks
  like a question, it streams a concise, speakable answer onto the overlay.
- **Answers on demand.** Hotkey to answer the last spoken question, a chat box
  to type one, or a hotkey to screenshot your screen and ask about it.
- **Stays off shared screens** — on Windows. See below.
- **Recovers from real conditions.** If your audio device is unplugged or the
  default output changes mid-meeting, capture reopens on the new device.

---

## Platform support

The core "hidden from screen share" guarantee is **Windows-only**, and cannot be
ported. This is the honest state of each OS:

| Platform | Overlay hidden from capture? | Why |
|---|---|---|
| **Windows** 10 2004+ / 11 | ✅ **Yes**, confirmed by read-back | `SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE)` |
| **macOS ≤ 14** | ⚠️ Legacy capture only | `NSWindow.sharingType` blocks old CoreGraphics paths, but not ScreenCaptureKit |
| **macOS 15+** (Sequoia and later) | ❌ **No** | macOS composites all windows into one framebuffer that ScreenCaptureKit reads. Apple: *"there are no public APIs for preventing screen capture."* Electron and Tauri hit the same wall. |
| **Linux (X11)** | ❌ **No** | Any client can read the full framebuffer; no window-level exclusion exists |
| **Linux (Wayland)** | ❌ **No** | Screen sharing is consent-based via xdg-desktop-portal; no protocol lets a window exclude itself |

Since modern Zoom/Teams/Meet all use ScreenCaptureKit on macOS, **every current
Mac falls in the ❌ row.**

Everything *else* works cross-platform: audio capture, VAD, transcription,
answers, screen analysis, hotkeys, click-through. So the app is still useful off
Windows for solo interview prep, practice runs, and calls you aren't sharing —
just not as a hidden overlay.

To reflect that, the app **refuses to start** where the shield is unavailable:

```
  REFUSING TO START
  ----------------------------------------
  Platform: macOS 26.1
  Capture shield: UNAVAILABLE
  ...
  Re-run with --i-know-its-visible if that
  is acceptable for your use case.
```

Pass `--i-know-its-visible` to proceed. The panel then carries a permanent red
`⚠ VISIBLE IN SCREEN SHARE` banner, so you can never forget which mode you're in.

**Verification status:** Windows is verified end to end on real hardware. The
macOS and Linux paths are implemented and their logic is unit-tested, but have
**not** been run on real hardware — treat first-run there as a shakeout, and use
the diagnostics below.

---

## Requirements

| | |
|---|---|
| Python | 3.12, 64-bit |
| API key | An **OpenRouter** key (used for transcription, answers and screen analysis) |
| Windows | 10 2004+ / 11. Audio works out of the box (WASAPI loopback) |
| macOS | 12+. **Requires a virtual audio driver** — see setup. Needs Accessibility + Screen Recording permissions |
| Linux | PulseAudio or PipeWire (for `.monitor` sources). X11 for global hotkeys |

Everything runs on CPU — `torch` is pinned to the CPU build and is used only for
the Silero VAD; transcription and answers are cloud calls. No GPU needed.

---

## Setup

### 1. Install

```bash
# Windows
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
copy .env.example .env

# macOS / Linux
python3.12 -m venv .venv
./.venv/bin/python -m pip install --upgrade pip
./.venv/bin/python -m pip install -r requirements.txt
cp .env.example .env
```

Then put your key in `.env`:

```
OPENROUTER_API_KEY=sk-or-...
```

Get one at <https://openrouter.ai/keys>. `.env` is gitignored.

### 2. macOS only — system audio

macOS has **no system-audio loopback**, so a virtual audio driver is required.
Without it the app cannot hear the meeting at all.

```bash
brew install --cask blackhole-2ch
```

Then, so you can capture the audio *and still hear it*:

1. Open **Audio MIDI Setup**.
2. Create a **Multi-Output Device** containing **both** your speakers/headphones
   **and** BlackHole 2ch.
3. Set that Multi-Output Device as your system output.
4. Verify with `python scripts/check_audio.py --list` — you should see
   `BlackHole 2ch` flagged loopback-capable.

If auto-detection picks the wrong device, pin it in `config.yaml`:

```yaml
audio:
  input_device: "BlackHole"
```

### 3. macOS only — permissions

- **Accessibility** (System Settings → Privacy & Security → Accessibility) —
  required for global hotkeys. Add your terminal or the Python binary. Without
  it, hotkeys silently never fire; the app warns you at startup if it detects this.
- **Screen Recording** — required for the Ctrl+Opt+S screen-analysis feature.

### 4. Linux only — system audio

PulseAudio/PipeWire already expose a `.monitor` source per output sink:

```bash
pactl list short sources | grep monitor
```

Set `audio.input_device` to part of that name if auto-detection misses it.

---

## Run it

On Windows, double-click `start.cmd` after installing dependencies and adding
your API key to `.env`. Startup errors remain visible in the launcher console.

```bash
# Windows
.\.venv\Scripts\python.exe -m src.main

# macOS / Linux (overlay is NOT hidden — see Platform support)
./.venv/bin/python -m src.main --i-know-its-visible
```

Other modes:

```bash
python -m src.main --demo --hold        # placeholder content, no audio/API calls
python -m src.main --demo --seconds 3   # quick self-check
```

Run from the project root so the `src` package is importable. Only one live
instance runs at a time (enforced with a lock file, so hotkeys can't clash).

The overlay appears immediately; the VAD loads on a background thread, so the
status row shows `stt: loading → ready` as it comes up.

---

## Hotkeys

Global — they fire even while the meeting app is focused, so you never alt-tab
(which is exactly the tell this tool exists to avoid). Full reference in
[`HOTKEYS.md`](HOTKEYS.md). On macOS, Alt is the **Option** key.

| Hotkey | Action |
|---|---|
| **Ctrl + Alt + A** | Answer the last spoken question (or focus the chat box if nothing was heard) |
| **Ctrl + Alt + Space** | Toggle auto-answer |
| **Ctrl + Alt + S** | Analyze the screen — screenshots your monitor and answers about it |
| **Ctrl + Alt + [ / ]** | Previous / next answer in history |
| **Ctrl + Alt + H** | Hide / show the overlay |
| **Ctrl + Alt + T** | Toggle click-through |
| **Ctrl + Alt + ,** | Open Settings |
| **Ctrl + Alt + ← ↑ → ↓** | Move the overlay |
| **Ctrl + Shift + E** | Emergency erase — wipe everything and quit |
| **Ctrl + Alt + Q** | Quit |

The panel also has a chat box (type + Enter) and follow-up buttons
(Shorter / Deeper / Example / Code / Natural) that refine the current answer.
**Esc** in the panel clears a half-typed question, or hides the panel if the box
is empty. It never quits.

Questions are detected silently; the transcript stays plain text. **Click any
line** to answer exactly that line, which is handy when auto-answer missed one
or picked up the wrong thing.

The status row shows the last answer's **response time** (until its first words
appear), its **cost**, and the **session total** including transcription. Costs
are the exact amounts OpenRouter reports. Turn this off in Settings.

---

## Settings

Press **Ctrl + Alt + ,** to open the Settings window. It opens by itself on first
run if no API key is set. From there you can:

- paste or replace your OpenRouter key and **test the connection**,
- change the answer and transcription models, language and answer length,
- turn auto-answer on or off and set how long to wait before answering,
- choose how questions are spotted (AI model or keyword rules),
- adjust opacity, text size, corner and monitor,
- show or hide the response time and cost.

Changes apply immediately. They're saved to `settings.local.yaml` (gitignored),
which overrides `config.yaml`, so your hand-edited config and its comments are
never rewritten. The key itself is saved to `.env`. Like the overlay, the
Settings window is hidden from screen share on Windows.

---

## Configuration

`config.yaml` is optional and partial — anything it omits falls back to the code
defaults in `src/config.py`. Values saved from the Settings window go to
`settings.local.yaml` and take priority.

| Key | Default | Meaning |
|---|---|---|
| `ai.model` | `openai/gpt-5.2` | Answer model, as an OpenRouter id (needs vision for screen analysis) |
| `ai.max_context_tokens` | `2500` | Cap on your `context/` notes (~4 characters per token) |
| `ai.reasoning_effort` | `none` | How much the model thinks first. `none` keeps answers starting in about 1s; `low`/`medium`/`high` are slower |
| `ai.auto_answer` | `true` | Auto-answer when the speaker stops |
| `ai.auto_answer_delay_ms` | `700` | Silence after the speaker stops before auto-answer starts |
| `audio.chunk_pause_ms` | `300` | Pause that cuts speech into chunks transcribed while they keep talking (lower = faster) |
| `ai.question_detection` | `model` | `model`: the transcription model tags questions (more accurate, tiny extra cost); `keywords`: local word rules |
| `stt.model` | `google/gemini-3.1-flash-lite` | Transcription model, as an OpenRouter id. Chosen for speed and accuracy; must transcribe, not answer (e.g. `openai/gpt-audio-mini` answers instead) |
| `audio.input_device` | `""` | Pin capture to a device by name substring; empty = auto |
| `overlay.anchor` | `top-right` | Corner the overlay anchors to |
| `overlay.opacity` | `0.92` | Window opacity (0–1) |
| `overlay.show_usage` | `true` | Show response time and cost in the status row |
| `screen.enabled` | `true` | Allow screen analysis (sends a screenshot to OpenRouter) |
| `privacy.debug_content_logging` | `false` | Opt-in, redacted debug logging |

---

## Diagnostics

If the local speech fixture is missing, generate it on Windows with
`powershell -ExecutionPolicy Bypass -File scripts/generate_fixture.ps1`.
Use `.venv\Scripts\python.exe scripts/check_realtime.py --loopback` to play
that test question, capture system audio, and measure transcription and answer
latency. Close other audio sources during this test; captured audio is uploaded
to OpenRouter. Reported end-of-speech latency is an estimate that includes the
configured silence timers, rather than a measurement of the UI timer itself.

Run these before a real meeting — they're cross-platform and each explains how to
fix what it finds:

```bash
python scripts/check_env.py           # torch/VAD, loopback device, API key, shield status
python scripts/check_audio.py --list  # enumerate capturable devices
python scripts/check_audio.py         # live level meter (play audio while it runs)
python scripts/check_affinity.py      # capture-shield probe (--hold for a share test)
python scripts/check_api.py           # OpenRouter auth: chat + transcription
```

---

## How it works

```
system audio ──► 16 kHz mono ──► Silero VAD ──► OpenRouter transcription
 (audio/loopback_*)  (preprocess)   (audio/vad)     (stt/transcriber)
                                                            │
                                                     transcript text
                                                            ▼
       overlay panel ◄── streamed answer ◄── OpenRouter chat ◄── Conversation
     (overlay/window.py)                    (ai/conversation.py, keeps context)
```

Platform-specific behavior is isolated behind three seams, so the shared logic
(ring buffer, device recovery, VAD, streaming, history) has no OS branches:

| Concern | Windows | macOS / Linux |
|---|---|---|
| Capture shield (`overlay/shield.py`) | `SetWindowDisplayAffinity` | `NSWindow.sharingType` (legacy only) / nothing |
| Audio (`audio/loopback.py`) | WASAPI via PyAudioWPatch | PortAudio via sounddevice |
| Hotkeys (`overlay/hotkeys.py`) | Win32 `RegisterHotKey` | pynput `GlobalHotKeys` |

`src/platform/__init__.py` is the single source of truth for what each OS can
actually promise, and drives both the startup gate and the in-panel banner.

---

## Privacy & data flow

- **Audio** heard in the meeting is uploaded to OpenRouter for transcription (only
  detected speech, never silence).
- **Screenshots** are sent only when you press the screen-analysis hotkey.
- **Nothing is written to disk** by default. `logs/`, `.env`, and your personal
  `context/*.md` files are gitignored.
- If no loopback device is found, capture **fails rather than falling back to
  your microphone** — recording yourself instead of the meeting would be both
  useless and a privacy surprise.

Personal context for the assistant goes in `context/*.md` (gitignored) — see
`context/README.md`. Those notes are sent to the model with every request.

---

## Troubleshooting

- **"REFUSING TO START"** — expected on macOS/Linux. See
  [Platform support](#platform-support); re-run with `--i-know-its-visible`.
- **A red message above the status row** — the panel explains what failed (bad
  or missing key, no credits, no internet, no audio device). Hover it for the
  raw error. For key problems, check `OPENROUTER_API_KEY` in `.env` and run
  `scripts/check_api.py`.
- **No transcript appears** — nothing is being captured. Run
  `scripts/check_audio.py` with audio playing. On macOS this almost always means
  BlackHole isn't installed or isn't in your Multi-Output Device.
- **Hotkeys do nothing on macOS** — grant Accessibility permission and restart.
  The startup output warns when it detects this.
- **A hotkey does nothing on Windows** — another app owns that chord; the console
  lists any that failed to register.
- **Overlay still visible on a shared screen (Windows)** — verify with
  `scripts/check_affinity.py --hold` and test inside your actual meeting app.
  Exclusion is best-effort and depends on the capture method the app uses.
