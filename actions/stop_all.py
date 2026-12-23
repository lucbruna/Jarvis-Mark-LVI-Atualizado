"""
Emergency stop for everything the assistant has running that should never
run unattended: pending confirmation prompts, face/webcam watchers, the
hand-gesture camera, and background tasks. One shared flag
(core/stop_all) plus registered stoppers; 'resume' clears the flag (things
that were stopped are restarted by asking again — nothing auto-resumes a
camera the user told to stop).
"""
from __future__ import annotations


def emergency_stop(parameters=None, response=None, player=None,
                   session_memory=None) -> str:
    from core import outcome, stop_all

    action = ((parameters or {}).get("action") or "stop").strip().lower()
    if action in ("resume", "continue", "reset"):
        stop_all.reset()
        if player is not None:
            try:
                player.write_log("SYS: Stop-all cleared (resume).")
            except Exception:
                pass
        return outcome.done("emergency_stop",
                            note="stop-all cleared; cameras/watchers restart when asked again")
    if action in ("status", "check"):
        if stop_all.is_stopped():
            return outcome.done("emergency_stop", state="STOPPED",
                                reason=stop_all.last_reason() or "Stop All")
        return outcome.done("emergency_stop", state="running")
    # stop (default)
    res = stop_all.request_stop("voice command")
    stopped = res.get("stopped", [])
    if player is not None:
        try:
            player.write_log("SYS: STOP ALL — " + (", ".join(stopped) or "nothing was running"))
        except Exception:
            pass
    return outcome.done(
        "emergency_stop",
        stopped=",".join(stopped) if stopped else "nothing",
        note="everything registered has been stopped")


TOOL = {
    "name": "emergency_stop",
    "description": (
        "EMERGENCY STOP everything JARVIS has running: pending confirmation "
        "prompts, face/webcam watchers, the gesture camera and background "
        "tasks. Use for: 'para tudo', 'stop everything', 'emergency stop', "
        "'para já', 'cancela tudo'. Action 'resume' clears the stop flag "
        "('pode continuar', 'resume'). This stops background activity — it "
        "does not mute the mic (that is the mute button) and does not close "
        "the assistant (that is shutdown_jarvis)."
    ),
    "brief": "Para tudo de emergência: confirmações pendentes, vigilâncias de câmera e tarefas em segundo plano.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "'stop' (default), 'resume' to clear the flag, 'status'.",
                "enum": ["stop", "resume", "status"],
            },
        },
        "required": ["action"],
    },
    "tier": "core",
    "handler": emergency_stop,
}
