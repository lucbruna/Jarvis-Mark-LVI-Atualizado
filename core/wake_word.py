"""
Local wake-word detection for JARVIS ("Hey Jarvis").

Design goals:
  ÔÇó ZERO cost when the feature is off ÔÇö openwakeword is imported ONLY inside
    start()/install helpers, never at module load. If the user never enables
    wake word, none of this touches the app.
  ÔÇó ZERO latency on the audio path ÔÇö the microphone callback only ever does a
    cheap, non-blocking queue push (feed()); the actual model inference runs in
    this module's own background thread, so the real-time audio thread and the
    Gemini stream are never slowed.
  ÔÇó Fully local & offline ÔÇö audio fed here never leaves the machine; there is no
    network call except the one-time model download the user triggers from the UI.

openwakeword ships small ONNX models (a few MB each) and runs comfortably on a
CPU. The pretrained wake phrase used here is "Hey Jarvis".
"""
from __future__ import annotations

import queue
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Callable

# Pretrained openwakeword model that listens for "Hey Jarvis".
WAKE_MODEL = "hey_jarvis"
# Score in [0,1]; above this counts as a detection. Tunable per environment.
DEFAULT_THRESHOLD = 0.5
# Mic frames arrive at 16 kHz int16; this is just the detector's input rate.
SAMPLE_RATE = 16000



def _optional_packages_dir() -> Path:
    """Persistent target for opt-in wheels installed outside a one-file EXE."""
    import os
    if sys.platform == "win32":
        root = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        return root / "MarkLVI" / "optional-python"
    return Path.home() / ".local" / "share" / "marklvi" / "optional-python"


def _activate_optional_packages() -> Path:
    target = _optional_packages_dir()
    value = str(target)
    if target.is_dir() and value not in sys.path:
        sys.path.insert(0, value)
    return target

def is_installed() -> bool:
    """True only when openwakeword AND its runtime dependencies can be imported."""
    try:
        _activate_optional_packages()
        import openwakeword  # noqa: F401
        from openwakeword.model import Model  # noqa: F401
        return True
    except Exception:
        return False


def is_ready() -> bool:
    """True if openwakeword is installed AND its model files are present on disk.

    This is a cheap, DETERMINISTIC file-existence check. It deliberately does NOT
    construct a Model to probe readiness ÔÇö doing that is slow and, worse, can clash
    with the detector's own Model when it's already running, which intermittently
    returned False and made the UI flicker to 'not downloaded'. Never raises.
    """
    if not is_installed():
        return False
    try:
        import openwakeword
        models_dir = Path(openwakeword.__file__).resolve().parent / "resources" / "models"
        if not models_dir.is_dir():
            return False
        has_wake = (any(models_dir.glob(f"{WAKE_MODEL}*.onnx"))
                    or any(models_dir.glob(f"{WAKE_MODEL}*.tflite")))
        has_mel = (any(models_dir.glob("melspectrogram*.onnx"))
                   or any(models_dir.glob("melspectrogram*.tflite")))
        has_emb = (any(models_dir.glob("embedding_model*.onnx"))
                   or any(models_dir.glob("embedding_model*.tflite")))
        return bool(has_wake and has_mel and has_emb)
    except Exception:
        return False


def install_and_download(logger: Callable[[str], None] = print,
                         notify: Callable[[str], None] | None = None) -> tuple[bool, str]:
    """
    One-click setup for the UI button: pip-install openwakeword if missing, then
    download the wake model. Returns (ok, message). Never raises ÔÇö every failure
    is reported through the returned message and the logger.
    """
    _tell = notify or (lambda _msg: None)
    try:
        if not is_installed():
            logger("Wake word: installing openwakeword (one-time)ÔÇª")
            _tell("Wake word: installing openwakeword (one-time)ÔÇª")
            # openwakeword depends on onnxruntime. Windows wheels are not
            # available for every Python release, so use compatible Python 3.11.
            # A Nuitka one-file executable is not a Python interpreter either.
            packaged = getattr(sys, "frozen", False) or "__compiled__" in globals()
            candidates: list[list[str]] = []
            launcher = shutil.which("py") if sys.platform == "win32" else None
            if launcher:
                candidates.append([launcher, "-3.11-64", "-m", "pip"])
            if not packaged and sys.version_info[:2] == (3, 11):
                candidates.append([sys.executable, "-m", "pip"])
            if not candidates:
                return False, (
                    "Wake Word requires Python 3.11 (64-bit) on Windows. "
                    "Install Python 3.11 and the Python Launcher, then retry."
                )

            # Install optional wheels outside the one-file bundle.
            target = _optional_packages_dir()
            target.mkdir(parents=True, exist_ok=True)
            command = candidates[0] + [
                "install", "--upgrade", "--only-binary=:all:",
                "--target", str(target), "openwakeword"
            ]
            r = subprocess.run(
                command, capture_output=True, text=True,
                encoding="utf-8", errors="replace",
            )
            if r.returncode != 0:
                # Keep the resolver's conflict explanation; the final pip line
                # alone hides which packages and version ranges are incompatible.
                output = (r.stderr or "").strip() or (r.stdout or "").strip()
                lines = [line.rstrip() for line in output.splitlines() if line.strip()]
                detail = "\n".join(lines[-12:])[-1400:] or (
                    "pip returned a non-zero exit code without diagnostic output."
                )
                logger(
                    "Wake word: pip dependency resolution failed "
                    f"(Python {sys.version.split()[0]}, {sys.platform}):\n{detail}"
                )
                return False, f"pip install failed:\n{detail}"
            _activate_optional_packages()
            if not is_installed():
                return False, (
                    "openwakeword was downloaded, but its runtime dependencies "
                    "could not be imported. Confirm Python 3.11 (64-bit) and "
                    "the ONNX Runtime wheel are available."
                )
        # Download the pretrained melspectrogram/embedding + wake models.
        logger("Wake word: downloading modelsÔÇª")
        _tell("Wake word: downloading modelsÔÇª")
        try:
            import openwakeword.utils as _u
            try:
                _u.download_models([WAKE_MODEL])
            except TypeError:
                _u.download_models()   # older signature downloads the default set
        except Exception as e:
            return False, f"model download failed: {e}"

        if not is_ready():
            return False, "installed, but the wake model could not be loaded."
        logger("Wake word: ready.")
        return True, "Wake word installed and ready."
    except Exception as e:
        return False, f"setup error: {e}"


class WakeWordDetector:
    """
    Runs the wake model in a dedicated thread. The mic thread calls feed() with
    raw int16 frames; detections invoke on_detect() (called from this thread ÔÇö
    the callback must marshal to whatever loop/UI it needs).
    """

    def __init__(self, on_detect: Callable[[], None],
                 threshold: float = DEFAULT_THRESHOLD,
                 logger: Callable[[str], None] = print,
                 notify: Callable[[str], None] | None = None):
        self._on_detect = on_detect
        self._threshold = threshold
        self._logger    = logger
        # See PluginRegistry: `logger` is the console and gets everything,
        # `notify` is the activity log and gets only what the user must act on.
        self._notify    = notify or (lambda _msg: None)
        self._queue: queue.Queue = queue.Queue(maxsize=50)
        self._thread: threading.Thread | None = None
        self._running = False
        self._model = None
        self._ready = False

    def start(self) -> bool:
        """Load the model and spawn the inference thread. Returns True on success.
        Safe to call again ÔÇö a no-op if already running. Never raises."""
        if self._running:
            return True
        try:
            from openwakeword.model import Model
            self._model = Model(wakeword_models=[WAKE_MODEL], inference_framework="onnx")
        except Exception as e:
            self._logger(f"Wake word: could not load model ÔÇö {e}")
            self._notify("Wake word unavailable ÔÇö use the WAKE NOW button.")
            self._model = None
            return False
        self._running = True
        self._ready = True
        self._thread = threading.Thread(target=self._loop, daemon=True, name="WakeWordThread")
        self._thread.start()
        self._logger("Wake word: listening for 'Hey Jarvis'.")
        return True

    def stop(self) -> None:
        self._running = False
        # unblock the thread if it's waiting on the queue
        try:
            self._queue.put_nowait(None)
        except Exception:
            pass
        self._model = None
        self._ready = False

    @property
    def ready(self) -> bool:
        return self._ready

    def feed(self, frame_int16) -> None:
        """Called from the mic callback (real-time thread). Must stay cheap and
        never block ÔÇö the frame is copied and dropped if the queue is backed up."""
        if not self._running:
            return
        try:
            # frame_int16 is a numpy int16 array (possibly 2-D mono) ÔÇö flatten to 1-D
            data = frame_int16[:, 0].copy() if getattr(frame_int16, "ndim", 1) > 1 else frame_int16.copy()
            self._queue.put_nowait(data)
        except queue.Full:
            pass
        except Exception:
            pass

    def _loop(self) -> None:
        import numpy as np
        while self._running:
            try:
                frame = self._queue.get()
                if frame is None or not self._running:
                    break
                scores = self._model.predict(np.asarray(frame, dtype=np.int16))
                score = 0.0
                if isinstance(scores, dict):
                    # match the jarvis model regardless of exact key suffix
                    for k, v in scores.items():
                        if "jarvis" in k.lower():
                            score = max(score, float(v))
                    if score == 0.0 and scores:
                        score = max(float(v) for v in scores.values())
                if score >= self._threshold:
                    # drain any backlog so we don't double-fire on the same utterance
                    self._drain()
                    try:
                        self._on_detect()
                    except Exception as e:
                        self._logger(f"Wake word: on_detect error ÔÇö {e}")
            except Exception as e:
                self._logger(f"Wake word: inference error ÔÇö {e}")

    def _drain(self) -> None:
        try:
            while True:
                self._queue.get_nowait()
        except Exception:
            pass
