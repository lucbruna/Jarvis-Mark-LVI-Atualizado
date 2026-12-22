"""
plugins/hand_gesture_control.py - Hands-free gesture command & cursor control.

Uses core.gesture_engine (MediaPipe Hands when available, OpenCV motion
fallback otherwise). Gestures are debounced and mapped to actions that the
user can configure in the HUD Plugin Settings:

    OPEN_PALM   -> pause / stop listening
    FIST        -> mute / sleep
    POINT       -> move cursor with index fingertip
    PINCH       -> left click
    PEACE       -> screenshot
    THUMBS_UP   -> confirm / approve
    THUMBS_DOWN -> cancel / reject
    OK          -> wake / start listening
    WAVE        -> greet
    SWIPE_LEFT / SWIPE_RIGHT -> previous / next (volume, track, tab)
"""
from __future__ import annotations

import threading
import time

from core import gesture_engine, outcome
from memory.config_manager import get_plugin_config

PLUGIN = {
    "name": "hand_gesture_control",
    "description": (
        "Control Jarvis and the computer with hand gestures through the webcam. "
        "Start/stop gesture tracking, read the current gesture, or move/click "
        "the cursor hands-free. Supports open palm, fist, point, pinch, peace, "
        "thumbs up/down, OK sign, wave and swipes. Use for 'start gesture "
        "control', 'control with hands', 'stop gestures', 'gesture status'."
    ),
    "brief": "Webcam hand gestures: point, pinch-click, swipe, palm/fist commands.",
    "tier": "extra",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "start | stop | status | cursor | click | calibrate",
                "enum": ["start", "stop", "status", "cursor", "click", "calibrate"],
            },
            "x": {"type": "NUMBER", "description": "Normalised screen X 0..1 for cursor/click."},
            "y": {"type": "NUMBER", "description": "Normalised screen Y 0..1 for cursor/click."},
            "gesture": {"type": "STRING", "description": "Optional gesture to trigger manually for testing."},
        },
        "required": ["action"],
    },
}

PLUGIN_SETTINGS = {
    "namespace": "hand_gesture_control",
    "title": "Hand Gesture Control",
    "fields": [
        {"key": "camera_index", "label": "Camera index", "type": "number", "default": 0},
        {"key": "cursor_control", "label": "Move cursor with pointing finger", "type": "bool", "default": True},
        {"key": "speak_gestures", "label": "Announce detected gestures", "type": "bool", "default": False},
        {"key": "min_hold", "label": "Seconds to hold a gesture before it fires", "type": "number", "default": 0.28},
    ],
}

_engine: gesture_engine.GestureEngine | None = None
_engine_lock = threading.Lock()
_last_event: dict = {"gesture": "", "at": 0.0}


def _cfg() -> dict:
    cfg = get_plugin_config("hand_gesture_control") or {}
    out = {"camera_index": 0, "cursor_control": True, "speak_gestures": False, "min_hold": 0.28}
    for k, v in cfg.items():
        if k in out:
            out[k] = v
    try:
        out["camera_index"] = int(str(out["camera_index"]).strip())
    except Exception:
        out["camera_index"] = 0
    try:
        out["min_hold"] = max(0.08, min(2.0, float(out["min_hold"])))
    except Exception:
        out["min_hold"] = 0.28
    if isinstance(out["cursor_control"], str):
        out["cursor_control"] = out["cursor_control"].strip().lower() in ("1", "true", "yes", "on")
    if isinstance(out["speak_gestures"], str):
        out["speak_gestures"] = out["speak_gestures"].strip().lower() in ("1", "true", "yes", "on")
    return out


def _pyautogui():
    try:
        import pyautogui
        pyautogui.FAILSAFE = False
        return pyautogui
    except Exception:
        return None


def _move_cursor(nx: float, ny: float) -> bool:
    pg = _pyautogui()
    if pg is None:
        return False
    w, h = pg.size()
    pg.moveTo(max(0, min(w - 1, int(nx * w))), max(0, min(h - 1, int(ny * h))), duration=0.06)
    return True


def _on_gesture(gesture: str, meta: dict) -> None:
    global _last_event
    _last_event = {"gesture": gesture, "at": time.time(), "meta": meta}
    cfg = _cfg()

    try:
        from core import confirm
        from actions import computer_control, desktop, screen_processor
    except Exception:
        computer_control = desktop = screen_processor = confirm = None

    if cfg["cursor_control"] and "cursor" in meta and gesture in ("POINT", "PINCH"):
        _move_cursor(float(meta["cursor"][0]), float(meta["cursor"][1]))
    if gesture == "PINCH":
        pg = _pyautogui()
        if pg:
            pg.click()

    if cfg["speak_gestures"]:
        try:
            from core.confirm import _log_cb
            if _log_cb:
                _log_cb(f"GESTURE: {gesture}")
        except Exception:
            pass

    # Confirm / cancel through the model-independent gate where sensible.
    if gesture == "THUMBS_UP" and confirm:
        try:
            if confirm.pending_title():
                confirm.resolve(True)
        except Exception:
            pass
    elif gesture == "THUMBS_DOWN" and confirm:
        try:
            if confirm.pending_title():
                confirm.resolve(False)
        except Exception:
            pass
    elif gesture == "PEACE" and screen_processor:
        try:
            screen_processor.screenshot()
        except Exception:
            pass
    elif gesture in ("SWIPE_LEFT", "SWIPE_RIGHT") and computer_control:
        try:
            computer_control.volume_control(action="volume_down" if gesture == "SWIPE_LEFT" else "volume_up", amount=10)
        except Exception:
            pass
    elif gesture == "OPEN_PALM":
        try:
            from main import _JARVIS_INSTANCE  # set by main() when running
            if _JARVIS_INSTANCE is not None:
                _JARVIS_INSTANCE.sleep("open palm gesture")
        except Exception:
            pass
    elif gesture in ("OK", "WAVE"):
        try:
            from main import _JARVIS_INSTANCE
            if _JARVIS_INSTANCE is not None:
                _JARVIS_INSTANCE.wake("hand gesture")
        except Exception:
            pass


def run(parameters: dict, player=None, session_memory=None) -> str:
    global _engine
    action = str(parameters.get("action", "status")).strip().lower()
    cfg = _cfg()

    with _engine_lock:
        if action == "start":
            if _engine is not None and _engine.running:
                return outcome.done("hand_gesture_control", running=True, note="already running")
            _engine = gesture_engine.GestureEngine(
                camera_index=cfg["camera_index"],
                on_gesture=_on_gesture,
                min_hold=cfg["min_hold"])
            ok, msg = _engine.start()
            return outcome.done("hand_gesture_control", running=ok, message=msg) if ok \
                else outcome.failed("hand_gesture_control", msg)
        if action == "stop":
            if _engine is None:
                return outcome.done("hand_gesture_control", running=False)
            msg = _engine.stop()
            return outcome.done("hand_gesture_control", running=False, message=msg)
        if action == "status":
            eng = _engine
            running = bool(eng and eng.running)
            return outcome.done("hand_gesture_control", running=running,
                                last_gesture=_last_event.get("gesture", "none"),
                                backend="mediapipe" if gesture_engine.mediapipe_available() else "opencv",
                                cursor=eng.cursor if eng else [0.5, 0.5],
                                error=eng.last_error if eng else "")
        if action == "cursor":
            nx = float(parameters.get("x", 0.5))
            ny = float(parameters.get("y", 0.5))
            ok = _move_cursor(nx, ny)
            return outcome.done("hand_gesture_control", cursor=[nx, ny], verified=ok) if ok \
                else outcome.failed("hand_gesture_control", "pyautogui is not available")
        if action == "click":
            pg = _pyautogui()
            if pg is None:
                return outcome.failed("hand_gesture_control", "pyautogui is not available")
            x, y = parameters.get("x"), parameters.get("y")
            if x is not None and y is not None:
                _move_cursor(float(x), float(y))
            pg.click()
            return outcome.unverified("hand_gesture_control", "click sent, target not read back")
        if action == "calibrate":
            g = str(parameters.get("gesture", "")).strip().upper()
            if not g:
                return outcome.ask("hand_gesture_control", "Which gesture should I test?")
            _on_gesture(g, {"cursor": [0.5, 0.5], "palm": [0.5, 0.5]})
            return outcome.done("hand_gesture_control", triggered=g)
    return outcome.failed("hand_gesture_control", f"Unknown action '{action}'.")
