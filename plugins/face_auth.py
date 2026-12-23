"""
plugins/face_auth.py - Offline facial identity recognition (OpenCV LBPH).

WHAT THIS DOES AND DOES NOT DO
    This plugin recognizes faces locally with core.face_engine (LBPH) and can
    lock the workstation on explicit request. It does NOT unlock Windows.
    Unlocking the Windows session requires a supported OS integration such as
    Windows Hello or a Credential Provider; calling an app-level function
    cannot unlock a locked desktop, and calling LockWorkStation on a "face
    unlock" command only re-locks the machine.

    LBPH is convenience identity recognition, NOT strong authentication: it has
    no liveness detection and can be fooled by a photo or video shown to the
    camera. The optional salted PBKDF2 PIN is a local identity fallback for
    this plugin, never a Windows password replacement.

No image or template leaves the machine.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import threading
from pathlib import Path

from core import face_engine, outcome
from memory.config_manager import get_plugin_config

PLUGIN = {
    "name": "face_auth",
    "description": (
        "Enroll faces from the webcam, identify who is in front of the camera, "
        "set a local identity PIN, or lock the workstation. Facial recognition "
        "is offline OpenCV LBPH (convenience only, NOT strong authentication, "
        "no liveness/anti-photo protection) and CANNOT unlock Windows — for "
        "real Windows unlock use Windows Hello / a Credential Provider. "
        "Use for 'enroll my face', 'who is at the camera', 'lock the computer'."
    ),
    "brief": "Offline webcam face enrollment/identification and workstation lock (no Windows unlock).",
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "enroll | identify | list | set_pin | verify_pin | lock | watch | stop_watch",
                "enum": ["enroll", "identify", "list", "set_pin", "verify_pin", "lock", "watch", "stop_watch"],
            },
            "name": {"type": "STRING", "description": "Person name for enrollment."},
            "samples": {"type": "INTEGER", "description": "Number of face samples to capture (10-40, default 20)."},
            "pin": {"type": "STRING", "description": "Local identity PIN (4-12 digits) for set_pin or verify_pin."},
            "camera": {"type": "INTEGER", "description": "Camera index, default 0."},
        },
        "required": ["action"],
    },
}

PLUGIN_SETTINGS = {
    "namespace": "face_auth",
    "title": "Face Identity & Lock (no Windows unlock)",
    "fields": [
        {"key": "camera_index", "label": "Camera index", "type": "number", "default": 0},
        {"key": "threshold", "label": "Recognition strictness (LBPH confidence, lower is stricter)", "type": "number", "default": 70},
        {"key": "owner_name", "label": "Owner name for presence monitoring", "type": "text", "default": ""},
    ],
}

_UNLOCK_UNSUPPORTED = (
    "Desbloqueio facial do Windows não é suportado por este aplicativo. "
    "O reconhecimento LBPH é apenas identidade local (sem proteção contra "
    "foto ou vídeo) e não pode desbloquear uma sessão bloqueada do Windows; "
    "para isso use Windows Hello ou um Credential Provider. "
    "Windows face unlock is not supported here: use Windows Hello / a "
    "Credential Provider. You can use 'identify' or 'lock' instead."
)

_PIN_PATH = face_engine.FACES_DIR / "pin.json"
_watch_stop = threading.Event()
_watch_thread: threading.Thread | None = None
_state_lock = threading.Lock()


def _settings() -> dict:
    cfg = get_plugin_config("face_auth") or {}
    out = {"camera_index": 0, "threshold": 70.0, "owner_name": ""}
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
    return {"ok": True, "message": "Local identity PIN saved as a salted hash (does not unlock Windows)."}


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
    """Lock the workstation. ONLY called by the explicit `lock` action and by
    the intentional 'lock on leave' presence sensor in webcam_vision."""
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
    """Presence monitoring: log identity when the owner appears. Never locks."""
    from core.confirm import _log_cb
    while not _watch_stop.is_set():
        res = face_engine.recognize_from_camera(camera_index=camera, timeout_s=3.0, threshold=threshold)
        if res.get("ok") and res.get("recognized") and res.get("name", "").lower() == owner.lower():
            if _log_cb:
                try:
                    _log_cb(f"SYS: Presença reconhecida: {res['name']} (monitoramento passivo; sem desbloqueio).")
                except Exception:
                    pass
            break
        _watch_stop.wait(0.4)


def run(parameters: dict, player=None, session_memory=None) -> str:
    global _watch_thread
    action = str((parameters or {}).get("action", "identify")).strip().lower()
    cfg = _settings()
    camera = int((parameters or {}).get("camera", cfg["camera_index"]))

    if action == "unlock":
        return outcome.failed("face_auth", _UNLOCK_UNSUPPORTED)

    if action == "list":
        info = face_engine.list_enrolled()
        if not info.get("ok"):
            return outcome.failed("face_auth", info.get("error", "error"))
        names = ", ".join(f"{p['name']} ({p['samples']} samples)" for p in info["people"]) or "none"
        return outcome.done("face_auth", enrolled=names, model_ready=info["model_exists"])

    if action == "set_pin":
        res = set_pin((parameters or {}).get("pin", ""))
        return outcome.done("face_auth", **res) if res["ok"] else outcome.failed("face_auth", res["error"])

    if action == "verify_pin":
        ok = verify_pin((parameters or {}).get("pin", ""))
        return outcome.done("face_auth", local_pin_verified=ok, windows_unlock=False)

    if action == "enroll":
        name = str((parameters or {}).get("name", "")).strip()
        if not name:
            return outcome.ask("face_auth", "Which name should I enroll for this face?")
        samples = max(10, min(40, int((parameters or {}).get("samples", 20))))
        res = face_engine.enroll_from_camera(name, samples=samples, camera_index=camera)
        return outcome.done("face_auth", **res) if res.get("ok") else outcome.failed("face_auth", res.get("error", "error"))

    if action == "identify":
        res = face_engine.recognize_from_camera(camera_index=camera,
                                                timeout_s=10.0, threshold=cfg["threshold"])
        if not res.get("ok"):
            return outcome.failed("face_auth", res.get("error", "error"))
        if res.get("recognized"):
            return outcome.done("face_auth", identity=res["name"],
                                confidence=round(res["confidence"], 2),
                                matched=True, strong_auth=False)
        best = res.get("best")
        detail = f"best={best.get('name')} confidence={round(best.get('confidence', 0), 1)}" if best else "no face detected"
        return outcome.done("face_auth", matched=False, detail=detail)

    if action == "lock":
        locked, msg = _lock_workstation()
        return outcome.done("face_auth", locked=True) if locked else outcome.failed("face_auth", msg)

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
        return outcome.started("face_auth", watching_for=owner, unlock_enabled=False)

    if action == "stop_watch":
        _watch_stop.set()
        return outcome.done("face_auth", watching=False)

    return outcome.failed("face_auth", f"Unknown action '{action}'.")
