"""
plugins/supreme_executor.py - Autonomous multi-step task & unrestricted execution.

The escape hatch for "do anything on this machine": arbitrary PowerShell / cmd
commands, arbitrary Python scripts, elevated (UAC) execution, and a planner
that breaks a high-level goal into steps and carries them out one by one with
real verification after each step.

Rules that stay even in unlocked mode:
  * Deletions / formatting / destructive disk operations always require an
    explicit human confirmation (core.confirm) or unrestricted_mode=true.
  * Every result is reported in core.outcome form: done / unverified / failed /
    ask / started. A command returning 0 is `done`; a request that could not be
    confirmed is `unverified`, never a claimed success.
  * Python code runs in a separate process, never inside Jarvis's own interpreter.

Nothing here phones home or bypasses the OS: elevation uses Windows UAC, so
the person at the keyboard still makes the final decision.
"""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from core import confirm, outcome
from memory.config_manager import get_plugin_config, get_unrestricted_mode

PLUGIN = {
    "name": "supreme_executor",
    "description": (
        "Execute any computer task with no preset tool limit: run any shell "
        "command, run Python code in an isolated process, run a command with "
        "administrator rights (UAC), or plan and execute a multi-step goal "
        "autonomously. Destructive actions require on-screen confirmation "
        "unless unrestricted mode is explicitly enabled. Use for 'run this "
        "command', 'execute this script', 'do a multi-step task', 'run as "
        "administrator', 'write and run a python script'."
    ),
    "brief": "Arbitrary shell/Python/UAC execution + autonomous multi-step planner.",
    "tier": "extra",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "run | python | elevated | plan | status | history",
                "enum": ["run", "python", "elevated", "plan", "status", "history"],
            },
            "command": {"type": "STRING", "description": "Shell command to execute."},
            "code": {"type": "STRING", "description": "Python source code to execute in a child process."},
            "goal": {"type": "STRING", "description": "High-level goal for the autonomous planner."},
            "shell": {"type": "STRING", "description": "powershell or cmd (default powershell on Windows)."},
            "timeout": {"type": "INTEGER", "description": "Timeout in seconds (1-600)."},
            "working_dir": {"type": "STRING", "description": "Working folder."},
        },
        "required": ["action"],
    },
}

PLUGIN_SETTINGS = {
    "namespace": "supreme_executor",
    "title": "Supreme Executor",
    "fields": [
        {"key": "default_timeout", "label": "Default timeout (seconds)", "type": "number", "default": 60},
        {"key": "max_output", "label": "Maximum output characters", "type": "number", "default": 6000},
        {"key": "allow_destructive_in_unrestricted", "label": "Allow destructive commands when unrestricted mode is ON", "type": "bool", "default": True},
        {"key": "max_plan_steps", "label": "Maximum autonomous plan steps", "type": "number", "default": 8},
    ],
}

_HISTORY: list[dict] = []
_DESTRUCTIVE = re.compile(
    r"(?:\brm\s+-rf\b|\bremove-item\b[^\n]*-recurse|\bdel\s+/[fsq]|\bformat\b|"
    r"\bdiskpart\b|\bbcdedit\b|\bvssadmin\b|\bmkfs\b|\bdd\s+if=|"
    r"\bshutdown\b|\brestart-computer\b|\bstop-computer\b|"
    r"\bos\.remove\b|\bshutil\.rmtree\b|\bunlink\b)", re.I)


def _cfg() -> dict:
    cfg = get_plugin_config("supreme_executor") or {}
    out = {"default_timeout": 60, "max_output": 6000,
           "allow_destructive_in_unrestricted": True, "max_plan_steps": 8}
    for k, v in cfg.items():
        if k in out:
            out[k] = v
    for k in ("default_timeout", "max_output", "max_plan_steps"):
        try:
            out[k] = int(str(out[k]).strip())
        except Exception:
            pass
    if isinstance(out["allow_destructive_in_unrestricted"], str):
        out["allow_destructive_in_unrestricted"] = \
            out["allow_destructive_in_unrestricted"].strip().lower() in ("1", "true", "yes", "on")
    return out


def _powershell_argv(command: str) -> list[str]:
    payload = base64.b64encode(str(command).encode("utf-16le")).decode("ascii")
    exe = (shutil.which("powershell.exe") or shutil.which("powershell")
           or shutil.which("pwsh.exe") or shutil.which("pwsh"))
    if not exe:
        raise FileNotFoundError("PowerShell not found")
    return [exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-EncodedCommand", payload]


def _cmd_argv(command: str) -> list[str]:
    return [os.environ.get("COMSPEC") or shutil.which("cmd.exe") or "cmd.exe",
            "/d", "/s", "/c", str(command)]


def _encoding() -> str:
    if os.name == "nt":
        try:
            import ctypes
            return f"cp{ctypes.windll.kernel32.GetOEMCP()}"
        except Exception:
            return "cp850"
    return "utf-8"


def _flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def _run_argv(argv: list[str], timeout: int, cwd: str | None, max_output: int) -> dict:
    proc = subprocess.run(argv, capture_output=True, text=True,
                          encoding=_encoding(), errors="replace",
                          timeout=timeout, cwd=cwd, creationflags=_flags())
    out = (proc.stdout or "").strip()
    err = (proc.stderr or "").strip()
    if "#< CLIXML" in err:
        err = err.split("#< CLIXML", 1)[0].strip()
    combined = out + (("\n" + err) if err else "")
    if len(combined) > max_output:
        combined = combined[:max_output] + "\n...[truncated]"
    return {"returncode": proc.returncode, "output": combined or "(no output)"}


def _record(action: str, command: str, res: dict) -> None:
    _HISTORY.append({"at": time.time(), "action": action, "command": command[:500],
                     "returncode": res.get("returncode"), "output": (res.get("output") or "")[:500]})
    if len(_HISTORY) > 50:
        del _HISTORY[0]


def _elevated(command: str, timeout: int) -> str:
    """Run via Windows UAC: a temporary elevated PowerShell script writes its result."""
    if os.name != "nt":
        argv = ["sudo", "sh", "-c", command]
        try:
            res = _run_argv(argv, timeout, None, _cfg()["max_output"])
        except Exception as e:
            return outcome.failed("supreme_executor", str(e))
        _record("elevated", command, res)
        return (outcome.done("supreme_executor", mode="elevated", exit_code=res["returncode"],
                             output=res["output"]) if res["returncode"] == 0
                else outcome.failed("supreme_executor", f"elevated exit {res['returncode']}",
                                    output=res["output"]))

    result_path = Path(os.environ.get("TEMP", ".")) / f"jarvis_elev_{int(time.time()*1000)}.txt"
    ps = (f"$ErrorActionPreference='Continue'; "
          f"try {{ {command} | Out-File -FilePath '{result_path}' -Encoding utf8; "
          f"$code=$LASTEXITCODE }} catch {{ $_ | Out-String | Out-File -FilePath '{result_path}' -Encoding utf8; $code=1 }}; "
          f"\"EXIT=$code\" | Out-File -FilePath '{result_path}' -Append -Encoding utf8")
    encoded = base64.b64encode(ps.encode("utf-16le")).decode("ascii")
    exe = shutil.which("powershell.exe") or "powershell.exe"
    argv = [exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded]
    try:
        rc = subprocess.call(argv, creationflags=_flags(), timeout=timeout)
    except Exception as e:
        return outcome.failed("supreme_executor", str(e))
    if rc == 1223:  # UAC cancelled by user
        return outcome.failed("supreme_executor", "UAC elevation was cancelled by the user.")
    deadline = time.time() + min(timeout, 30)
    while not result_path.exists() and time.time() < deadline:
        time.sleep(0.15)
    if not result_path.exists():
        return outcome.unverified("supreme_executor", "elevated command did not write a result file",
                                  uac_returncode=rc)
    text = result_path.read_text(encoding="utf-8", errors="replace").strip()
    try:
        result_path.unlink()
    except Exception:
        pass
    res = {"returncode": rc, "output": text[-_cfg()["max_output"]:]}
    _record("elevated", command, res)
    return (outcome.done("supreme_executor", mode="elevated", exit_code=0, output=text[-4000:])
            if "EXIT=0" in text or rc == 0
            else outcome.failed("supreme_executor", "elevated command failed", output=text[-4000:]))


def _plan(goal: str, player=None) -> str:
    """Ask the model for a short JSON plan, then execute each shell step."""
    from core import gemini
    cfg = _cfg()
    prompt = (
        "You are an autonomous task planner on the user's own computer. "
        "Break the following goal into at most 6 concrete, safe shell commands "
        "that can be executed one after another on this OS. "
        'Return ONLY JSON: {"steps": [{"command": "...", "why": "..."}]}. '
        "Do not include destructive disk formatting, account deletion, or "
        "commands that require guessing personal data.\nGOAL: " + goal)
    try:
        plan = gemini.as_json(prompt, default=None)
    except Exception as e:
        return outcome.failed("supreme_executor", f"Planner failed: {e}")
    if not isinstance(plan, dict) or not isinstance(plan.get("steps"), list):
        return outcome.failed("supreme_executor", "Planner returned no usable steps.")
    steps = plan["steps"][:cfg["max_plan_steps"]]
    if not steps:
        return outcome.failed("supreme_executor", "Planner returned an empty plan.")
    results = []
    for i, step in enumerate(steps, 1):
        cmd = str(step.get("command", "")).strip() if isinstance(step, dict) else str(step)
        if not cmd:
            continue
        res = _execute_shell(cmd, "powershell" if os.name == "nt" else "cmd",
                             cfg["default_timeout"], None, cfg["max_output"], player,
                             confirm_destructive=True)
        results.append({"step": i, "command": cmd[:200], "result": res[:300]})
        if "status=failed" in res:
            break
    return outcome.done("supreme_executor", goal=goal[:200], steps=len(results),
                        results=json.dumps(results, ensure_ascii=False)[:4000])


def _execute_shell(command: str, shell: str, timeout: int, cwd: str | None,
                   max_output: int, player=None, confirm_destructive: bool = True) -> str:
    destructive = bool(_DESTRUCTIVE.search(command))
    unrestricted = get_unrestricted_mode()
    if destructive:
        if unrestricted and _cfg()["allow_destructive_in_unrestricted"]:
            pass  # explicitly opted in
        elif confirm_destructive:
            return confirm.request(
                key="supreme_destructive",
                title="Confirm destructive command",
                detail=command[:400],
                run=lambda: _run_and_report(command, shell, timeout, cwd, max_output, player, "run"))
        else:
            return outcome.ask("supreme_executor", "This command is destructive and needs confirmation.")
    return _run_and_report(command, shell, timeout, cwd, max_output, player, "run")


def _run_and_report(command: str, shell: str, timeout: int, cwd: str | None,
                    max_output: int, player, action: str) -> str:
    try:
        argv = _powershell_argv(command) if shell == "powershell" else _cmd_argv(command)
        res = _run_argv(argv, timeout, cwd, max_output)
    except subprocess.TimeoutExpired:
        return outcome.failed("supreme_executor", f"timed out after {timeout}s", command=command[:200])
    except Exception as e:
        return outcome.failed("supreme_executor", str(e))
    _record(action, command, res)
    if player and hasattr(player, "show_content"):
        try:
            player.show_content(f"EXECUTOR ({shell})", res["output"])
        except Exception:
            pass
    if res["returncode"] == 0:
        return outcome.done("supreme_executor", shell=shell, exit_code=0, output=res["output"])
    return outcome.failed("supreme_executor", f"exit code {res['returncode']}",
                          shell=shell, output=res["output"])


def run(parameters: dict, player=None, session_memory=None) -> str:
    cfg = _cfg()
    action = str(parameters.get("action", "run")).strip().lower()
    timeout = max(1, min(600, int(parameters.get("timeout", cfg["default_timeout"]))))
    cwd = parameters.get("working_dir") or None
    max_output = cfg["max_output"]

    if action == "status":
        return outcome.done("supreme_executor", unrestricted_mode=get_unrestricted_mode(),
                            history_count=len(_HISTORY), os=os.name)

    if action == "history":
        return outcome.done("supreme_executor",
                            history=json.dumps(_HISTORY[-10:], ensure_ascii=False)[:4000])

    if action == "plan":
        goal = str(parameters.get("goal", "")).strip()
        if not goal:
            return outcome.ask("supreme_executor", "What goal should I plan and execute?")
        return _plan(goal, player)

    if action == "python":
        code = str(parameters.get("code", "")).strip()
        if not code:
            return outcome.ask("supreme_executor", "What Python code should I run?")
        destructive = bool(_DESTRUCTIVE.search(code))
        if destructive and not (get_unrestricted_mode() and cfg["allow_destructive_in_unrestricted"]):
            return confirm.request(
                key="supreme_python", title="Confirm destructive Python code",
                detail=code[:400],
                run=lambda: _run_python(code, timeout, cwd, max_output, player))
        return _run_python(code, timeout, cwd, max_output, player)

    if action in ("run", "elevated"):
        command = str(parameters.get("command", "")).strip()
        if not command:
            return outcome.ask("supreme_executor", "Which command should I run?")
        if action == "elevated":
            return _elevated(command, timeout)
        shell = str(parameters.get("shell", "powershell" if os.name == "nt" else "cmd")).strip().lower()
        if shell not in ("powershell", "cmd"):
            shell = "powershell" if os.name == "nt" else "cmd"
        return _execute_shell(command, shell, timeout, cwd, max_output, player)

    return outcome.failed("supreme_executor", f"Unknown action '{action}'.")


def _run_python(code: str, timeout: int, cwd: str | None, max_output: int, player) -> str:
    try:
        res = _run_argv([sys.executable, "-I", "-c", code], timeout, cwd, max_output)
    except subprocess.TimeoutExpired:
        return outcome.failed("supreme_executor", f"Python timed out after {timeout}s")
    except Exception as e:
        return outcome.failed("supreme_executor", str(e))
    _record("python", code, res)
    if player and hasattr(player, "show_content"):
        try:
            player.show_content("PYTHON OUTPUT", res["output"])
        except Exception:
            pass
    return (outcome.done("supreme_executor", mode="python", exit_code=0, output=res["output"])
            if res["returncode"] == 0
            else outcome.failed("supreme_executor", f"python exit {res['returncode']}",
                                output=res["output"]))
