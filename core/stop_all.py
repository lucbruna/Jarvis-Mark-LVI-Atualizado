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
    """Wire the built-in sensors/gates once. Safe to call repeatedly.

    LVIII adaptation of the fork original: LVIII's confirm has no
    cancel_pending(), so the pending question is withdrawn by its key;
    tasks are cancelled individually (reversible decision per task, the
    engine itself keeps running); the gesture camera joins the watchers.
    """
    from core import confirm

    def _cancel_confirm() -> None:
        try:
            p = getattr(confirm, "_pending", None)
            key = getattr(p, "key", None)
            if key:
                confirm.withdraw(key)
        except Exception:
            pass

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

    def _stop_gesture() -> None:
        try:
            from plugins import hand_gesture_control as _hg
            eng = getattr(_hg, "_engine", None)
            if eng is not None and eng.running:
                eng.stop()
        except Exception:
            pass

    def _cancel_tasks() -> None:
        try:
            from core.tasks import desktop as _td
            eng = _td.engine()
            if eng is None:
                return
            for t in eng.list(limit=100):
                tid = t.get("id") or t.get("task_id")
                if tid and str(t.get("status", "")) in ("running", "queued", "pending", "waiting"):
                    eng.cancel(tid)
        except Exception:
            pass

    register("confirmations", _cancel_confirm)
    register("face_watch", _stop_face_watch)
    register("webcam_watch", _stop_webcam_watch)
    register("gesture_camera", _stop_gesture)
    register("background_tasks", _cancel_tasks)
