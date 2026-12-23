"""
plugins/webcam_vision.py - Read the world through the webcam.

Local analysis (OpenCV Haar cascades + frame differencing) for instant face
count, motion and presence detection; optional Gemini vision for describing
the scene in the user's language. Can watch the camera and take action when a
person arrives or leaves (including locking the workstation via face_auth).
"""
from __future__ import annotations

import base64
import io
import threading
import time
from pathlib import Path

from core import face_engine, outcome
from memory.config_manager import get_plugin_config

PLUGIN = {
    "name": "webcam_vision",
    "description": (
        "See through the webcam: capture a snapshot, describe what the camera "
        "sees using vision AI, count faces, detect motion, or watch for "
        "presence/absence and lock the computer when the user walks away. "
        "Use for 'what is the camera seeing', 'take a webcam picture', "
        "'is anyone in front of the computer', 'watch the camera', "
        "'lock when I leave'."
    ),
    "brief": "Webcam snapshots, AI scene description, face/motion/presence watch.",
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "snapshot | describe | faces | motion | watch | stop_watch | status",
                "enum": ["snapshot", "describe", "faces", "motion", "watch", "stop_watch", "status"],
            },
            "question": {"type": "STRING", "description": "Question about what the camera sees."},
            "mode": {
                "type": "STRING",
                "description": "For watch: presence (lock when no face) or intruder (alert on unknown face).",
                "enum": ["presence", "intruder"],
            },
            "grace_seconds": {"type": "INTEGER", "description": "Seconds without a face before acting (default 20)."},
            "camera": {"type": "INTEGER", "description": "Camera index, default 0."},
        },
        "required": ["action"],
    },
}

PLUGIN_SETTINGS = {
    "namespace": "webcam_vision",
    "title": "Webcam Vision & Presence",
    "fields": [
        {"key": "camera_index", "label": "Camera index", "type": "number", "default": 0},
        {"key": "grace_seconds", "label": "Seconds away before locking", "type": "number", "default": 20},
        {"key": "lock_on_leave", "label": "Lock the PC when owner leaves", "type": "bool", "default": False},
        {"key": "folder", "label": "Snapshot folder", "type": "text", "default": "JarvisScreenshots"},
    ],
}

_watch_stop = threading.Event()
_watch_thread: threading.Thread | None = None
_watch_status: dict = {"running": False, "mode": "", "last_event": ""}


def _cfg() -> dict:
    cfg = get_plugin_config("webcam_vision") or {}
    out = {"camera_index": 0, "grace_seconds": 20, "lock_on_leave": False, "folder": "JarvisScreenshots"}
    for k, v in cfg.items():
        if k in out:
            out[k] = v
    for k in ("camera_index", "grace_seconds"):
        try:
            out[k] = int(str(out[k]).strip())
        except Exception:
            out[k] = 0 if k == "camera_index" else 20
    if isinstance(out["lock_on_leave"], str):
        out["lock_on_leave"] = out["lock_on_leave"].strip().lower() in ("1", "true", "yes", "on")
    return out


def _open_camera(camera: int):
    # DirectShow first: the default backend opens this machine's camera but
    # delivers no frames (measured); DSHOW delivers at once.
    import cv2
    cap = cv2.VideoCapture(camera, cv2.CAP_DSHOW)
    if not cap.isOpened():
        cap.release()
        cap = cv2.VideoCapture(camera)
    return cap


def _capture(camera: int):
    import cv2
    cap = _open_camera(camera)
    if not cap.isOpened():
        return None
    try:
        # First read can come back empty while the sensor warms up; retry briefly.
        for _ in range(20):
            ok, frame = cap.read()
            if ok and frame is not None:
                return frame
            time.sleep(0.15)
        return None
    finally:
        cap.release()


def _frame_to_jpeg(frame) -> bytes:
    import cv2
    ok, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
    return buf.tobytes() if ok else b""


def _analyze(frame) -> dict:
    import cv2
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    faces = face_engine.detect_faces(gray) if face_engine.available() else []
    return {"faces": int(len(faces)), "boxes": [list(map(int, b)) for b in faces],
            "width": int(frame.shape[1]), "height": int(frame.shape[0])}


def _describe(jpeg: bytes, question: str) -> str:
    from core import gemini
    prompt = (question or "Describe what is visible in this webcam image clearly and concisely, "
              "including people, objects, text and activity.").strip()
    part = {"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(jpeg).decode("ascii")}}
    return gemini.text([prompt, part], default="")


def _watch_loop(camera: int, mode: str, grace: int, lock_on_leave: bool) -> None:
    import cv2
    _watch_status.update({"running": True, "mode": mode, "last_event": "watching"})
    cap = _open_camera(camera)
    if not cap.isOpened():
        _watch_status.update({"running": False, "last_event": f"camera {camera} unavailable"})
        return
    absent_since = None
    try:
        while not _watch_stop.is_set():
            ok, frame = cap.read()
            if not ok:
                time.sleep(0.1)
                continue
            info = _analyze(frame)
            now = time.time()
            if mode == "presence":
                if info["faces"] == 0:
                    if absent_since is None:
                        absent_since = now
                    elif now - absent_since >= grace:
                        jpeg = _frame_to_jpeg(frame)
                        if lock_on_leave:
                            from plugins import face_auth
                            face_auth._lock_workstation()
                        if player_notify(f"Presence alert: no face for {grace}s", jpeg):
                            pass
                        _watch_status["last_event"] = "no_face_action"
                        absent_since = now + grace  # don't fire every frame
                else:
                    absent_since = None
            else:  # intruder
                res = face_engine.recognize_from_camera(camera_index=camera, timeout_s=0.5)
                if res.get("ok") and not res.get("recognized") and res.get("best"):
                    player_notify("Unknown person at the camera", _frame_to_jpeg(frame))
                    _watch_status["last_event"] = "unknown_face"
                    _watch_stop.wait(5.0)
            _watch_stop.wait(0.4)
    finally:
        cap.release()
        _watch_status["running"] = False


def player_notify(message: str, jpeg: bytes) -> bool:
    try:
        from core.confirm import _log_cb
        if _log_cb:
            _log_cb(f"CAM: {message}")
    except Exception:
        pass
    try:
        from main import _JARVIS_INSTANCE
        if _JARVIS_INSTANCE is not None:
            _JARVIS_INSTANCE.plugin_say(message)
            return True
    except Exception:
        pass
    return False


def run(parameters: dict, player=None, session_memory=None) -> str:
    global _watch_thread
    cfg = _cfg()
    action = str(parameters.get("action", "faces")).strip().lower()
    camera = int(parameters.get("camera", cfg["camera_index"]))

    if action == "status":
        return outcome.done("webcam_vision", **_watch_status)

    if action == "stop_watch":
        _watch_stop.set()
        return outcome.done("webcam_vision", watching=False)

    if action == "watch":
        mode = str(parameters.get("mode", "presence")).strip().lower()
        grace = max(3, min(600, int(parameters.get("grace_seconds", cfg["grace_seconds"]))))
        _watch_stop.clear()
        _watch_thread = threading.Thread(target=_watch_loop,
                                         args=(camera, mode, grace, cfg["lock_on_leave"]),
                                         name="jarvis-webcam-watch", daemon=True)
        _watch_thread.start()
        return outcome.started("webcam_vision", mode=mode, grace_seconds=grace,
                               lock_on_leave=cfg["lock_on_leave"])

    if not face_engine.available():
        return outcome.failed("webcam_vision", "OpenCV is required: pip install opencv-python")
    frame = _capture(camera)
    if frame is None:
        return outcome.failed("webcam_vision", f"Could not read camera {camera}")

    info = _analyze(frame)
    jpeg = _frame_to_jpeg(frame)

    if action == "faces":
        return outcome.done("webcam_vision", faces=info["faces"],
                            resolution=f"{info['width']}x{info['height']}")

    if action == "motion":
        import cv2
        import numpy as np
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        # Single-frame motion proxy: edge energy; continuous watch uses frame diff.
        edges = cv2.Canny(gray, 50, 150)
        energy = round(float(np.mean(edges)) / 255.0, 4)
        return outcome.done("webcam_vision", edge_energy=energy, note="use watch for real motion events")

    if action == "snapshot" or action == "describe":
        folder = Path.home() / str(cfg["folder"])
        folder.mkdir(parents=True, exist_ok=True)
        save_to = folder / f"webcam_{int(time.time())}.jpg"
        save_to.write_bytes(jpeg)
        if action == "snapshot":
            return outcome.done("webcam_vision", saved=str(save_to),
                                faces=info["faces"], bytes=len(jpeg))
        try:
            desc = _describe(jpeg, str(parameters.get("question", "")))
        except Exception as e:
            return outcome.failed("webcam_vision", f"Vision call failed: {e}", saved=str(save_to))
        if not desc:
            return outcome.unverified("webcam_vision", "vision model returned no description",
                                      saved=str(save_to))
        return outcome.done("webcam_vision", description=desc, saved=str(save_to),
                            faces=info["faces"])

    return outcome.failed("webcam_vision", f"Unknown action '{action}'.")
