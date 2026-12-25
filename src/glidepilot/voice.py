"""Optional local speech input for the terminal. Audio never leaves the computer.

Needs ``pip install "glidepilot[voice]"``. The web remote does not use this module: it
relies on the browser's own speech recognition.
"""

from __future__ import annotations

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


def transcribe(audio: Any, model_name: str = "base") -> str:
    """Speech to text with faster-whisper. The first use downloads the model."""
    try:
        from faster_whisper import WhisperModel
    except ImportError as error:
        raise VoiceError(
            f'Voice input needs: pip install "glidepilot[voice]" ({error})'
        ) from error
    model = WhisperModel(model_name, device="cpu", compute_type="int8")
    segments, _ = model.transcribe(audio, vad_filter=True)
    text = " ".join(segment.text.strip() for segment in segments).strip()
    if not text:
        raise VoiceError("No speech was recognized.")
    return text
