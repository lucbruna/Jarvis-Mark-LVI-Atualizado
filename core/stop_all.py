"""core/stop_all.py - global emergency stop for agents, tasks and sensors.

One shared event plus a small callback registry. Pressing Stop All (HUD button
or authenticated dashboard endpoint) sets the event and invokes registered
stoppers: pending confirmations, face/presence watchers, background agents and
queued dashboard commands. Call `reset()` only when explicitly resuming work.
"""
from __future__ import annotations

import threading

_lock = threading.RLock()
_event = threading.Event()
_callbacks: list[tuple[str, object]] = []
_last_reason = ""


def register(name: str, callback) -> None:
    """Register a zero-argument stopper; duplicates by name are replaced."""
    with _lock:
        _callbacks[:] = [(n, cb) for n, cb in _callbacks if n != name]
        _callbacks.append((name, callback))


def unregister(name: str) -> None:
    with _lock:
        _callbacks[:] = [(n, cb) for n, cb in _callbacks if n != name]


def is_stopped() -> bool:
    return _event.is_set()


def last_reason() -> str:
    with _lock:
        return _last_reason


def event() -> threading.Event:
    return _event


def request_stop(reason: str = "Stop All") -> dict:
    """Stop everything registered. Idempotent; never raises."""
    global _last_reason
    with _lock:
        _last_reason = str(reason or "Stop All")[:200]
        _event.set()
        cbs = list(_callbacks)
    stopped: list[str] = []
    errors: list[str] = []
    for name, cb in cbs:
        try:
            cb()
            stopped.append(name)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{name}: {type(e).__name__}")
    return {"ok": True, "stopped": stopped, "errors": errors, "reason": _last_reason}


def reset() -> None:
    """Clear the stop flag when the user explicitly resumes."""
    global _last_reason
    with _lock:
        _last_reason = ""
    _event.clear()


def register_builtins() -> None:
    """Wire the built-in sensors/gates once. Safe to call repeatedly."""
    from core import confirm

    def _cancel_confirm() -> None:
        confirm.cancel_pending("Stop All")

    def _stop_face_watch() -> None:
        try:
            from plugins import face_auth
            face_auth._watch_stop.set()
        except Exception:
            pass

    def _stop_webcam_watch() -> None:
        try:
            from plugins import webcam_vision
            webcam_vision._watch_stop.set()
        except Exception:
            pass

    register("confirmations", _cancel_confirm)
    register("face_watch", _stop_face_watch)
    register("webcam_watch", _stop_webcam_watch)
