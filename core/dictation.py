"""
core/dictation.py - Write by voice into any focused application.

Records the microphone at 16 kHz mono, detects phrase ends with an adaptive
noise floor (fast down, slow up), transcribes locally with faster-whisper
(loaded lazily on first use), converts spoken punctuation commands in
Portuguese / English / Spanish into real punctuation, and types the result
into the currently focused window using the clipboard (Unicode-safe).
"""
from __future__ import annotations

import re
import threading
import time
from typing import Callable, Optional

import numpy as np

_SR = 16000
_CHUNK = 0.04

# Spoken punctuation -> symbol. Longest phrases first so "ponto de interrogação"
# is never eaten by "ponto".
_PUNCT_RULES = [
    (r"\b(?:ponto de exclama[çc][ãa]o|exclamation mark|signo de exclamaci[óo]n)\b", "!"),
    (r"\b(?:ponto de interroga[çc][ãa]o|question mark|signo de interrogaci[óo]n)\b", "?"),
    (r"\b(?:dois pontos|colon|dos puntos)\b", ": "),
    (r"\b(?:ponto e v[íi]rgula|semicolon|punto y coma)\b", "; "),
    (r"\b(?:nova linha|quebra de linha|new line|nueva l[íi]nea)\b", "\n"),
    (r"\b(?:abrir aspas|open quote|abrir comillas)\b", '"'),
    (r"\b(?:fechar aspas|close quote|cerrar comillas)\b", '"'),
    (r"\b(?:v[íi]rgula|comma|coma)\b", ", "),
    (r"\b(?:ponto|period|full stop|punto)\b", ". "),
]
_PUNCT_COMPILED = [(re.compile(p, re.I), rep) for p, rep in _PUNCT_RULES]


def apply_spoken_punctuation(text: str) -> str:
    """Turn 'olá ponto tudo bem vírgula' into 'Olá. Tudo bem, '."""
    out = str(text or "").strip()
    if not out:
        return ""
    for pattern, rep in _PUNCT_COMPILED:
        out = pattern.sub(rep, out)
    out = re.sub(r"[ \t]{2,}", " ", out)
    out = re.sub(r" +([,.;:!?])", r"\1", out)
    out = re.sub(r"([.,;:!?])(?=[^\s\n])", r"\1 ", out)
    out = re.sub(r"\n[ \t]+", "\n", out)
    return out.strip()


def type_text(text: str, use_clipboard: bool = True) -> bool:
    """Type `text` into the focused window. Clipboard paste preserves accents/emoji."""
    if not text:
        return False
    try:
        import pyautogui
        pyautogui.FAILSAFE = False
        if use_clipboard:
            try:
                import pyperclip
                pyperclip.copy(text)
                pyautogui.hotkey("ctrl", "v")
                return True
            except Exception:
                pass
        pyautogui.write(text, interval=0.01)
        return True
    except Exception:
        return False


class DictationEngine:
    """Push-to-talk / continuous dictation session."""

    def __init__(self, on_text: Optional[Callable[[str], None]] = None,
                 language: str | None = None, model_size: str = "base",
                 silence_ms: int = 750, noise_mult: float = 3.2):
        self.on_text = on_text
        self.language = language
        self.model_size = model_size
        self.silence_ms = silence_ms
        self.noise_mult = noise_mult
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._stt = None
        self.error = ""
        self.history: list[str] = []

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and not self._stop.is_set()

    def _get_stt(self):
        if self._stt is None:
            from providers.stt_whisper import WhisperSTT
            self._stt = WhisperSTT(model_name=self.model_size, language=self.language)
        return self._stt

    def _record_phrase(self, stream) -> Optional[np.ndarray]:
        """Record one utterance until silence after speech."""
        chunk_samples = int(_SR * _CHUNK)
        noise = 0.004
        silence_chunks = int((self.silence_ms / 1000.0) / _CHUNK)
        quiet = 0
        started = False
        buf = []
        max_chunks = int(30.0 / _CHUNK)  # hard cap: 30 s per phrase
        for _ in range(max_chunks):
            if self._stop.is_set():
                break
            raw = stream.read(chunk_samples, exception_on_overflow=False)
            arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
            rms = float(np.sqrt(np.mean(arr * arr) + 1e-12))
            # Adaptive noise floor: fast downward, slow upward.
            if rms < noise:
                noise = noise * 0.8 + rms * 0.2
            else:
                noise = noise * 0.995 + rms * 0.005
            if rms > max(0.012, noise * self.noise_mult):
                started = True
                quiet = 0
                buf.append(arr)
            elif started:
                buf.append(arr)
                quiet += 1
                if quiet >= silence_chunks:
                    break
            else:
                buf.clear()
        if not buf:
            return None
        return np.concatenate(buf)

    def start(self) -> tuple[bool, str]:
        if self.running:
            return True, "Dictation is already running."
        self.error = ""
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="jarvis-dictation", daemon=True)
        self._thread.start()
        return True, "Dictation started. Speak naturally; say 'ponto', 'vírgula', 'nova linha' for punctuation."

    def stop(self) -> str:
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3.0)
        self._thread = None
        return "Dictation stopped."

    def transcribe_once(self, max_seconds: float = 12.0) -> str:
        """Record one phrase and return cleaned, punctuated text (no typing)."""
        import sounddevice as sd
        stt = self._get_stt()
        with sd.InputStream(samplerate=_SR, channels=1, dtype="int16") as stream:
            audio = self._record_phrase(stream)
        if audio is None or len(audio) < _SR * 0.2:
            return ""
        return apply_spoken_punctuation(stt.transcribe(audio))

    def _loop(self) -> None:
        try:
            import sounddevice as sd
            stt = self._get_stt()
            with sd.InputStream(samplerate=_SR, channels=1, dtype="int16") as stream:
                while not self._stop.is_set():
                    audio = self._record_phrase(stream)
                    if audio is None or len(audio) < _SR * 0.2:
                        continue
                    text = apply_spoken_punctuation(stt.transcribe(audio))
                    if not text:
                        continue
                    self.history.append(text)
                    if self.on_text:
                        try:
                            self.on_text(text)
                        except Exception as e:
                            self.error = str(e)
        except Exception as e:
            self.error = str(e)
