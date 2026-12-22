"""
plugins/face_auth.py - Offline facial recognition, enrollment and face-unlock.

Enroll a face with the webcam, then identify who is in front of the PC or use
the face as the key to unlock the workstation. Everything runs locally through
core.face_engine (OpenCV LBPH); no image or template leaves the machine.

A salted PBKDF2 PIN hash is kept as a fallback (config/faces/pin.json) so a
bad lighting condition never locks the owner out of their own computer.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from pathlib import Path

from core import face_engine, outcome
from memory.config_manager import get_plugin_config

PLUGIN = {
    "name": "face_auth",
    "description": (
        "Enroll faces from the webcam, identify who is in front of the camera, "
        "set a fallback PIN, lock/unlock the computer using facial recognition, "
        "and watch the camera to unlock automatically when the owner returns. "
        "100% local, no cloud upload. Use for 'enroll my face', 'who is at the "
        "camera', 'unlock with face', 'lock the computer', 'set unlock PIN'."
    ),
    "brief": "Webcam face enrollment, recognition and face-unlock with PIN fallback.",
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "enroll | identify | list | set_pin | lock | unlock | watch | stop_watch",
                "enum": ["enroll", "identify", "list", "set_pin", "lock", "unlock", "watch", "stop_watch"],
            },
            "name": {"type": "STRING", "description": "Person name for enrollment."},
            "samples": {"type": "INTEGER", "description": "Number of face samples to capture (10-40, default 20)."},
            "pin": {"type": "STRING", "description": "Fallback PIN (4-12 digits) for set_pin or unlock."},
            "camera": {"type": "INTEGER", "description": "Camera index, default 0."},
        },
        "required": ["action"],
    },
}

PLUGIN_SETTINGS = {
    "namespace": "face_auth",
    "title": "Face Access & Unlock",
    "fields": [
        {"key": "camera_index", "label": "Camera index", "type": "number", "default": 0},
        {"key": "threshold", "label": "Recognition strictness (LBPH confidence, lower is stricter)", "type": "number", "default": 70},
        {"key": "auto_unlock", "label": "Auto-unlock when owner is seen", "type": "bool", "default": False},
        {"key": "owner_name", "label": "Owner name for auto-unlock", "type": "text", "default": ""},
    ],
}

_PIN_PATH = face_engine.FACES_DIR / "pin.json"
_watch_stop = threading.Event()
_watch_thread: threading.Thread | None = None
_state_lock = threading.Lock()


def _settings() -> dict:
    cfg = get_plugin_config("face_auth") or {}
    out = {"camera_index": 0, "threshold": 70.0, "auto_unlock": False, "owner_name": ""}
    for k in out:
        if k in cfg:
            out[k] = cfg[k]
    try:
        out["camera_index"] = int(str(out["camera_index"]).strip())
    except Exception:
        out["camera_index"] = 0
    try:
        out["threshold"] = float(str(out["threshold"]).strip())
    except Exception:
        out["threshold"] = 70.0
    if isinstance(out["auto_unlock"], str):
        out["auto_unlock"] = out["auto_unlock"].strip().lower() in ("1", "true", "yes", "on")
    return out


def _pin_hash(pin: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", pin.encode(), salt.encode(), 210_000).hex()


def set_pin(pin: str) -> dict:
    pin = str(pin or "").strip()
    if not (4 <= len(pin) <= 12) or not pin.isdigit():
        return {"ok": False, "error": "PIN must be 4 to 12 digits."}
    salt = secrets.token_hex(16)
    _PIN_PATH.parent.mkdir(parents=True, exist_ok=True)
    _PIN_PATH.write_text(json.dumps({"salt": salt, "hash": _pin_hash(pin, salt)}), encoding="utf-8")
    return {"ok": True, "message": "Fallback PIN saved as a salted hash."}


def verify_pin(pin: str) -> bool:
    if not _PIN_PATH.exists():
        return False
    try:
        data = json.loads(_PIN_PATH.read_text(encoding="utf-8"))
        candidate = _pin_hash(str(pin or "").strip(), str(data.get("salt", "")))
        return hmac.compare_digest(candidate, str(data.get("hash", "")))
    except Exception:
        return False


def _lock_workstation() -> tuple[bool, str]:
    import platform
    import subprocess
    os_name = platform.system()
    try:
        if os_name == "Windows":
            subprocess.Popen(["rundll32.exe", "user32.dll,LockWorkStation"])
            return True, "Workstation lock requested."
        if os_name == "Darwin":
            subprocess.Popen(["pmset", "displaysleepnow"])
            subprocess.Popen(["/System/Library/CoreServices/Menu Extras/User.menu/Contents/Resources/CGSession", "-suspend"])
            return True, "Session lock requested."
        for cmd in (["loginctl", "lock-session"], ["xdg-screensaver", "lock"]):
            try:
                r = subprocess.run(cmd, capture_output=True, timeout=4)
                if r.returncode == 0:
                    return True, "Session lock requested."
            except FileNotFoundError:
                continue
        return False, "No supported lock command on this desktop."
    except Exception as e:
        return False, str(e)


def _watch_loop(owner: str, camera: int, threshold: float) -> None:
    while not _watch_stop.is_set():
        res = face_engine.recognize_from_camera(camera_index=camera, timeout_s=3.0, threshold=threshold)
        if res.get("ok") and res.get("recognized") and res.get("name", "").lower() == owner.lower():
            _lock_workstation()
            break
        _watch_stop.wait(0.4)


def run(parameters: dict, player=None, session_memory=None) -> str:
    global _watch_thread
    action = str(parameters.get("action", "identify")).strip().lower()
    cfg = _settings()
    camera = int(parameters.get("camera", cfg["camera_index"]))

    if action == "list":
        info = face_engine.list_enrolled()
        if not info.get("ok"):
            return outcome.failed("face_auth", info.get("error", "error"))
        names = ", ".join(f"{p['name']} ({p['samples']} samples)" for p in info["people"]) or "none"
        return outcome.done("face_auth", enrolled=names, model_ready=info["model_exists"])

    if action == "set_pin":
        pin = parameters.get("pin", "")
        res = set_pin(pin)
        return outcome.done("face_auth", **res) if res["ok"] else outcome.failed("face_auth", res["error"])

    if action == "enroll":
        name = str(parameters.get("name", "")).strip()
        if not name:
            return outcome.ask("face_auth", "Which name should I enroll for this face?")
        samples = max(10, min(40, int(parameters.get("samples", 20))))
        res = face_engine.enroll_from_camera(name, samples=samples, camera_index=camera)
        return outcome.done("face_auth", **res) if res.get("ok") else outcome.failed("face_auth", res.get("error", "error"))

    if action in ("identify", "unlock"):
        res = face_engine.recognize_from_camera(camera_index=camera,
                                                timeout_s=10.0, threshold=cfg["threshold"])
        if not res.get("ok"):
            return outcome.failed("face_auth", res.get("error", "error"))
        if res.get("recognized"):
            if action == "unlock":
                locked, msg = _lock_workstation()
                return outcome.done("face_auth", name=res["name"], confidence=res["confidence"],
                                    unlock_action=msg) if locked else outcome.failed("face_auth", msg)
            return outcome.done("face_auth", identity=res["name"], confidence=round(res["confidence"], 2),
                                matched=True)
        # PIN fallback when unlocking.
        if action == "unlock" and parameters.get("pin") and verify_pin(parameters["pin"]):
            locked, msg = _lock_workstation()
            return outcome.done("face_auth", method="pin", **{"unlock_action": msg}) if locked \
                else outcome.failed("face_auth", msg)
        best = res.get("best")
        detail = f"best={best.get('name')} confidence={round(best.get('confidence', 0), 1)}" if best else "no face detected"
        if action == "unlock":
            return outcome.ask("face_auth", "Face not recognized. Ask the user for their fallback PIN.", detail=detail)
        return outcome.done("face_auth", matched=False, detail=detail)

    if action == "lock":
        locked, msg = _lock_workstation()
        if not locked:
            return outcome.failed("face_auth", msg)
        if cfg["auto_unlock"] and cfg["owner_name"]:
            with _state_lock:
                _watch_stop.clear()
                _watch_thread = threading.Thread(
                    target=_watch_loop,
                    args=(str(cfg["owner_name"]), camera, cfg["threshold"]),
                    name="jarvis-face-watch", daemon=True)
                _watch_thread.start()
        return outcome.done("face_auth", locked=True, auto_unlock=bool(cfg["auto_unlock"]))

    if action == "watch":
        owner = str(cfg["owner_name"] or "").strip()
        if not owner:
            return outcome.ask("face_auth", "Set the owner name in Face Access settings first.")
        with _state_lock:
            _watch_stop.clear()
            _watch_thread = threading.Thread(target=_watch_loop,
                                             args=(owner, camera, cfg["threshold"]),
                                             name="jarvis-face-watch", daemon=True)
            _watch_thread.start()
        return outcome.started("face_auth", watching_for=owner)

    if action == "stop_watch":
        _watch_stop.set()
        return outcome.done("face_auth", watching=False)

    return outcome.failed("face_auth", f"Unknown action '{action}'.")
