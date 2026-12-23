"""
core/gesture_engine.py - Hand gesture recognition for Jarvis.

Primary backend: MediaPipe Hands (21 3D landmarks per hand, ~30 fps on CPU).
Fallback backend: OpenCV optical-flow/motion centroid + skin mask for simple
wave/swipe detection when MediaPipe is not installed. Neither backend requires
a GPU or an internet connection after install.

The engine emits *stable* gesture events with debouncing and cooldown so a
single raised hand does not fire twenty commands. It also reports a smoothed
cursor position driven by the index fingertip, usable for hands-free pointing.

Gestures:
    OPEN_PALM, FIST, POINT, PINCH, PEACE, THUMBS_UP, THUMBS_DOWN, OK,
    WAVE, SWIPE_LEFT, SWIPE_RIGHT, SWIPE_UP, SWIPE_DOWN
"""
from __future__ import annotations

import math
import threading
import time
from collections import deque
from pathlib import Path
from types import SimpleNamespace
from typing import Callable, Optional

try:
    import cv2  # type: ignore
    import numpy as np  # type: ignore
except Exception:  # pragma: no cover
    cv2 = None
    np = None

try:
    import mediapipe as mp  # type: ignore
except Exception:  # pragma: no cover
    mp = None

# MediaPipe hand landmark indices
WRIST = 0
THUMB_TIP, THUMB_IP, THUMB_MCP = 4, 3, 2
INDEX_TIP, INDEX_PIP, INDEX_MCP = 8, 6, 5
MIDDLE_TIP, MIDDLE_PIP = 12, 10
RING_TIP, RING_PIP = 16, 14
PINKY_TIP, PINKY_PIP = 20, 18

FINGER_TIPS = (INDEX_TIP, MIDDLE_TIP, RING_TIP, PINKY_TIP)
FINGER_PIPS = (INDEX_PIP, MIDDLE_PIP, RING_PIP, PINKY_PIP)


# MediaPipe >= 1.x removed the legacy `solutions` API this file was written
# against; its replacement is the Tasks HandLandmarker, which returns the same
# 21-landmark layout classify_landmarks() expects. Prefer solutions when the
# installed MediaPipe still has them, else Tasks with the bundled model file
# (models/hands/hand_landmarker.task). mediapipe_available() is honest about
# both, so a bare `import mediapipe` no longer routes into a dead backend.
_HAND_MODEL = Path(__file__).resolve().parent.parent / "models" / "hands" / "hand_landmarker.task"


class _TasksHands:
    """Hands-shaped wrapper over the Tasks HandLandmarker (IMAGE mode)."""

    def __init__(self, detector):
        self._detector = detector

    def process(self, rgb):
        img = mp.Image(image_format=mp.ImageFormat.SRGB,
                       data=np.ascontiguousarray(rgb, dtype=np.uint8))
        res = self._detector.detect(img)
        hands = getattr(res, "hand_landmarks", None) or []
        return SimpleNamespace(
            multi_hand_landmarks=[SimpleNamespace(landmark=h) for h in hands])

    def close(self):
        try:
            self._detector.close()
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


def _build_hands():
    if hasattr(mp, "solutions"):
        return mp.solutions.hands.Hands(
            static_image_mode=False, max_num_hands=1,
            min_detection_confidence=0.6, min_tracking_confidence=0.55)
    from mediapipe.tasks import python as mp_python
    from mediapipe.tasks.python import vision as mp_vision

    options = mp_vision.HandLandmarkerOptions(
        base_options=mp_python.BaseOptions(model_asset_path=str(_HAND_MODEL)),
        running_mode=mp_vision.RunningMode.IMAGE,
        num_hands=1,
        min_hand_detection_confidence=0.6,
        min_hand_presence_confidence=0.55)
    return _TasksHands(mp_vision.HandLandmarker.create_from_options(options))


def mediapipe_available() -> bool:
    if mp is None or cv2 is None:
        return False
    return hasattr(mp, "solutions") or _HAND_MODEL.exists()


def cv_available() -> bool:
    return cv2 is not None


def _dist(a, b) -> float:
    return math.sqrt((a.x - b.x) ** 2 + (a.y - b.y) ** 2 + (a.z - b.z) ** 2)


def classify_landmarks(lm) -> tuple[str, dict]:
    """Classify 21 MediaPipe hand landmarks into (gesture, metadata).

    Pure function - unit-testable without a camera.
    """
    def up(tip, pip, mcp=None) -> bool:
        # In image coordinates y grows downward, so a raised finger has tip.y < pip.y.
        return lm[tip].y < lm[pip].y - 0.015

    fingers = [up(INDEX_TIP, INDEX_PIP), up(MIDDLE_TIP, MIDDLE_PIP),
               up(RING_TIP, RING_PIP), up(PINKY_TIP, PINKY_PIP)]
    # Handedness-independent thumb extension: compare the thumb tip's distance
    # from the palm centre against the thumb IP joint. Works for left and right
    # hands and any camera mirror setting.
    palm_x = sum(lm[i].x for i in (WRIST, INDEX_MCP, 9, 13, 17)) / 5.0
    palm_y = sum(lm[i].y for i in (WRIST, INDEX_MCP, 9, 13, 17)) / 5.0
    d_tip = math.hypot(lm[THUMB_TIP].x - palm_x, lm[THUMB_TIP].y - palm_y)
    d_ip = math.hypot(lm[THUMB_IP].x - palm_x, lm[THUMB_IP].y - palm_y)
    thumb_up = d_tip > d_ip + 0.035
    raised = sum(fingers)
    palm = lm[WRIST]
    idx = lm[INDEX_TIP]

    meta = {
        "fingers": fingers,
        "thumb_up": bool(thumb_up),
        "cursor": [round(float(idx.x), 4), round(float(idx.y), 4)],
        "pinch_dist": round(_dist(lm[THUMB_TIP], lm[INDEX_TIP]), 4),
        "palm": [round(float(palm.x), 4), round(float(palm.y), 4)],
    }

    pinch = _dist(lm[THUMB_TIP], lm[INDEX_TIP]) < 0.052
    if pinch and not fingers[1] and not fingers[2]:
        return "PINCH", meta
    if raised == 4 and thumb_up:
        return "OPEN_PALM", meta
    if raised == 0 and not thumb_up:
        return "FIST", meta
    if fingers[0] and not any(fingers[1:]):
        return "POINT", meta
    if fingers[0] and fingers[1] and not fingers[2] and not fingers[3]:
        return "PEACE", meta
    if not fingers[0] and all(fingers[1:]):
        return "OK", meta
    if thumb_up and raised == 0:
        return "THUMBS_UP", meta
    if not thumb_up and raised == 0 and lm[THUMB_TIP].y > lm[THUMB_MCP].y + 0.03:
        return "THUMBS_DOWN", meta
    if raised >= 3:
        return "OPEN_PALM", meta
    if raised == 1 and fingers[1]:
        return "POINT", meta
    return "UNKNOWN", meta


class GestureEngine:
    """Camera gesture loop with debouncing, swipe detection and cursor tracking."""

    def __init__(self, camera_index: int = 0, on_gesture: Optional[Callable[[str, dict], None]] = None,
                 min_hold: float = 0.28, cooldown: float = 0.9,
                 cursor_smoothing: float = 0.45, swipe_threshold: float = 0.14):
        self.camera_index = camera_index
        self.on_gesture = on_gesture
        self.min_hold = min_hold
        self.cooldown = cooldown
        self.cursor_smoothing = cursor_smoothing
        self.swipe_threshold = swipe_threshold
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._cursor = [0.5, 0.5]
        self._last_fire: dict[str, float] = {}
        self._stable: Optional[str] = None
        self._stable_since = 0.0
        self._palm_history: deque = deque(maxlen=12)
        self.last_error: str = ""

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and not self._stop.is_set()

    @property
    def cursor(self) -> list[float]:
        return list(self._cursor)

    def start(self) -> tuple[bool, str]:
        if self.running:
            return True, "Gesture camera is already running."
        if not cv_available():
            return False, "OpenCV is required: pip install opencv-python"
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="jarvis-gestures", daemon=True)
        self._thread.start()
        backend = "MediaPipe Hands" if mediapipe_available() else "OpenCV motion fallback"
        return True, f"Gesture control started ({backend})."

    def stop(self) -> str:
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread = None
        return "Gesture control stopped."

    def _emit(self, gesture: str, meta: dict) -> None:
        now = time.monotonic()
        if now - self._last_fire.get(gesture, -99.0) < self.cooldown:
            return
        self._last_fire[gesture] = now
        if self.on_gesture:
            try:
                self.on_gesture(gesture, meta)
            except Exception as e:
                self.last_error = str(e)

    def _handle(self, gesture: str, meta: dict) -> None:
        now = time.monotonic()
        if "cursor" in meta:
            a = self.cursor_smoothing
            self._cursor[0] = self._cursor[0] * (1 - a) + meta["cursor"][0] * a
            self._cursor[1] = self._cursor[1] * (1 - a) + meta["cursor"][1] * a

        # Swipe from palm trajectory (independent of held pose).
        if "palm" in meta:
            self._palm_history.append((now, meta["palm"][0], meta["palm"][1]))
            if len(self._palm_history) >= 6:
                t0, x0, y0 = self._palm_history[0]
                t1, x1, y1 = self._palm_history[-1]
                if 0.08 <= (t1 - t0) <= 0.8:
                    dx, dy = x1 - x0, y1 - y0
                    if abs(dx) > self.swipe_threshold and abs(dx) > abs(dy) * 1.3:
                        self._emit("SWIPE_RIGHT" if dx > 0 else "SWIPE_LEFT", meta)
                        self._palm_history.clear()
                    elif abs(dy) > self.swipe_threshold and abs(dy) > abs(dx) * 1.3:
                        self._emit("SWIPE_DOWN" if dy > 0 else "SWIPE_UP", meta)
                        self._palm_history.clear()

        # Stable-pose debounce.
        if gesture != self._stable:
            self._stable = gesture
            self._stable_since = now
            return
        if gesture in ("UNKNOWN", ""):
            return
        if now - self._stable_since >= self.min_hold:
            self._emit(gesture, meta)
            self._stable_since = now + self.cooldown

    def _loop(self) -> None:
        cap = None
        hands = None
        try:
            # DirectShow first: on this machine the default backend opens the
            # camera but delivers no frames (measured); DSHOW works at once.
            # Non-Windows builds simply fail to open and fall through.
            cap = cv2.VideoCapture(self.camera_index, cv2.CAP_DSHOW)
            if not cap.isOpened():
                cap.release()
                cap = cv2.VideoCapture(self.camera_index)
            if not cap.isOpened():
                self.last_error = f"Could not open camera {self.camera_index}."
                return
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
            if mediapipe_available():
                hands = _build_hands()
            prev_gray = None
            last_motion_emit = 0.0
            while not self._stop.is_set():
                ok, frame = cap.read()
                if not ok:
                    time.sleep(0.05)
                    continue
                if hands is not None:
                    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                    res = hands.process(rgb)
                    if res.multi_hand_landmarks:
                        gesture, meta = classify_landmarks(res.multi_hand_landmarks[0].landmark)
                        self._handle(gesture, meta)
                    else:
                        self._handle("UNKNOWN", {})
                else:
                    # Fallback: motion centroid from frame differencing -> WAVE.
                    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                    gray = cv2.resize(gray, (160, 120))
                    if prev_gray is not None:
                        diff = cv2.absdiff(gray, prev_gray)
                        _, mask = cv2.threshold(diff, 25, 255, cv2.THRESH_BINARY)
                        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
                        big = [c for c in contours if cv2.contourArea(c) > 220]
                        now = time.monotonic()
                        if big and now - last_motion_emit > 1.2:
                            M = cv2.moments(max(big, key=cv2.contourArea))
                            if M["m00"]:
                                cx = (M["m10"] / M["m00"]) / 160.0
                                cy = (M["m01"] / M["m00"]) / 120.0
                                last_motion_emit = now
                                self._emit("WAVE", {"cursor": [cx, cy], "backend": "motion"})
                    prev_gray = gray
                if cv2.waitKey(1) & 0xFF == 27:
                    break
        except Exception as e:
            self.last_error = str(e)
        finally:
            if hands is not None:
                try:
                    hands.close()
                except Exception:
                    pass
            if cap is not None:
                cap.release()
            try:
                cv2.destroyAllWindows()
            except Exception:
                pass
