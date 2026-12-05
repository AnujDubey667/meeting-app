r"""M0c - OpenRouter auth + model check.

Confirms your OPENROUTER_API_KEY works for the things the app needs:
  1. Chat answers  - a tiny chat completion with the configured answer model.
  2. Transcription - transcribes scripts/fixtures/test.wav with the STT model,
                     through the same Transcriber the app uses. Skipped (not
                     failed) if the fixture hasn't been generated yet.

Never prints your key. Reads models from config.yaml.

Run:
    .venv\Scripts\python.exe scripts\check_api.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # import src.*

from dotenv import load_dotenv

from src.ai.client import API_KEY_ENV, make_client, model_id
from src.config import load_config

FIXTURE = Path(__file__).parent / "fixtures" / "test.wav"


def check_chat(client, model: str) -> tuple[bool, str]:
    try:
        resp = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": "Reply with the word OK."}],
            max_completion_tokens=64,
        )
        if not resp.choices[0].message.content:
            return False, f"model {model!r} returned no answer"
        return True, f"model {model!r} responded"
    except Exception as e:  # noqa: BLE001
        return False, f"{type(e).__name__}: {e}"


def check_transcription(client, model: str, language: str) -> tuple[bool | None, str]:
    """Return (True/False, detail), or (None, why) when skipped."""
    if not FIXTURE.exists():
        return None, (
            "no speech fixture; generate it with "
            "powershell -ExecutionPolicy Bypass -File scripts/generate_fixture.ps1"
        )
    try:
        import soundfile as sf

        from src.audio.preprocess import resample
        from src.stt.transcriber import Transcriber

        data, sr = sf.read(str(FIXTURE), dtype="float32")
        if data.ndim > 1:
            data = data.mean(axis=1)
        if sr != 16000:
            data = resample(data, sr, 16000)
        text = Transcriber(client, model=model, language=language).transcribe(data)
        if not text:
            return False, f"model {model!r} returned empty transcript"
        return True, f"model {model!r} -> {text!r}"
    except Exception as e:  # noqa: BLE001
        return False, f"{type(e).__name__}: {e}"


def main() -> int:
    load_dotenv()  # pulls OPENROUTER_API_KEY from .env into the environment
    cfg = load_config()

    try:
        client = make_client()
    except Exception as e:  # noqa: BLE001
        print(f"[FAIL] could not create OpenRouter client: {e}")
        print(f"       Is {API_KEY_ENV} set in .env?")
        return 1

    print("=" * 64)
    print("M0c - OpenRouter auth + models")
    print("=" * 64)

    results = []
    ok, detail = check_chat(client, model_id(str(cfg.get("ai.model"))))
    results.append(ok)
    print(f"[{'PASS' if ok else 'FAIL'}] chat answers")
    print(f"       {detail}")

    tr_ok, detail = check_transcription(
        client, str(cfg.get("stt.model")), str(cfg.get("stt.language", "en"))
    )
    if tr_ok is None:
        print("[SKIP] transcription")
    else:
        results.append(tr_ok)
        print(f"[{'PASS' if tr_ok else 'FAIL'}] transcription")
    print(f"       {detail}")

    print("=" * 64)
    n = sum(results)
    print(f"{n}/{len(results)} checks passed")
    return 0 if n == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
