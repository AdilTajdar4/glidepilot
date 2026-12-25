"""Optional local speech input for the terminal. Audio never leaves the computer.

Needs ``pip install "glidepilot[voice]"``. The web remote does not use this module: it
relies on the browser's own speech recognition.
"""

from __future__ import annotations

import threading
from contextlib import suppress
from functools import lru_cache
from typing import Any

SAMPLE_RATE = 16000
MAX_SECONDS = 60


class VoiceError(RuntimeError):
    pass


def record() -> Any:
    """Record from the default microphone until Enter is pressed."""
    try:
        import numpy
        import sounddevice
    except (ImportError, OSError) as error:  # OSError: PortAudio is missing on Linux
        raise VoiceError(
            f'Voice input needs: pip install "glidepilot[voice]" ({error})'
        ) from error
    chunks: list[Any] = []

    def collect(data: Any, frames: int, time: Any, status: Any) -> None:
        if len(chunks) * frames < SAMPLE_RATE * MAX_SECONDS:
            chunks.append(data[:, 0].copy())

    try:
        with sounddevice.InputStream(
            samplerate=SAMPLE_RATE, channels=1, dtype="float32", callback=collect
        ):
            input("Listening. Press Enter when you are done speaking. ")
    except sounddevice.PortAudioError as error:
        raise VoiceError(f"The microphone could not be opened: {error}") from error
    if not chunks:
        raise VoiceError("No sound was recorded.")
    return numpy.concatenate(chunks)


_loading = threading.Lock()


def _model(model_name: str) -> Any:
    with _loading:  # a warm-up and a transcription must share one copy
        return _load(model_name)


def _warm_up() -> None:
    with suppress(Exception):  # transcribe() meets the same problem and reports it
        _model("base")


@lru_cache(maxsize=1)
def _load(model_name: str) -> Any:
    """Speech to text with faster-whisper. The first use downloads the model."""
    try:
        from faster_whisper import WhisperModel
    except ImportError as error:
        raise VoiceError(
            f'Voice input needs: pip install "glidepilot[voice]" ({error})'
        ) from error
    return WhisperModel(model_name, device="cpu", compute_type="int8")


_PROMPTS = {
    "ur": "یوٹیوب کھولو، گوگل کھولو، کروم کھولو، واٹس ایپ کھولو، جی میل کھولو، چیٹ جی پی ٹی کھولو، نوٹ پیڈ کھولو، کیلکولیٹر کھولو، سیٹنگز کھولو، بند کرو، نیا ٹیب کھولو، اوپر جاؤ، نیچے جاؤ۔",
    "hi": "यूट्यूब खोलो, गूगल खोलो, क्रोम खोलो, व्हाट्सएप खोलो, जीमेल खोलो, नोटपैड खोलो, सेटिंग्स खोलो, बंद करो।",
    "ar": "افتح يوتيوب، افتح جوجل، افتح كروم، افتح واتساب، افتح الإعدادات، أغلق النافذة.",
    "en": "Open YouTube, open Google, open Chrome, open WhatsApp, open Gmail, open ChatGPT, open Notepad, open Settings, close tab, scroll down.",
}


def transcribe(audio: Any, model_name: str = "base", language: str = "auto") -> str:
    if language not in LANGUAGES.values():
        raise VoiceError("Unsupported language")
    code = None if language == "auto" else language.split("-")[0]
    prompt = _PROMPTS.get(code or "en")
    segments, _ = _model(model_name).transcribe(
        audio,
        vad_filter=True,
        language=code,
        beam_size=2,
        initial_prompt=prompt,
    )
    text = " ".join(segment.text.strip() for segment in segments).strip()
    if not text:
        raise VoiceError("No speech was recognized.")
    return text


LANGUAGES = {
    "Auto": "auto",
    "English": "en-US",
    "اردو": "ur-PK",
    "हिन्दी": "hi-IN",
    "العربية": "ar-SA",
    "Español": "es-ES",
    "Français": "fr-FR",
    "中文": "zh-CN",
    "Deutsch": "de-DE",
    "Türkçe": "tr-TR",
    "Português": "pt-BR",
    "Русский": "ru-RU",
}


def listen_once(language, cancel, emit):
    """Capture until a short silence. Poll cancellation between 100 ms blocks."""
    import numpy as np
    import sounddevice as sd

    frames = []
    quiet = 0
    with sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32") as stream:
        emit("ready")
        # Load while the user speaks, so the first command does not wait for it afterwards.
        threading.Thread(target=_warm_up, name="glidepilot-whisper", daemon=True).start()
        for index in range(200):
            if cancel.is_set():
                return
            block, _ = stream.read(SAMPLE_RATE // 10)
            frames.append(block[:, 0].copy())
            if np.sqrt(np.mean(block**2)) > 0.009:
                quiet = 0
            else:
                quiet += 1
            if quiet == len(frames):
                if index >= 59:
                    emit("text:")
                    return
            elif quiet >= 8:
                break
    emit("decoding")
    result = transcribe(np.concatenate(frames), language=language)
    emit("text:" + result)
