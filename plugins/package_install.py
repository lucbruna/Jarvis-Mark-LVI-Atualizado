"""Install a named package through a supported package manager.

Package IDs are validated and passed as argv (never interpolated into a shell).
The plugin registry requires a human confirmation before invoking this module.
"""
import re
import shlex
import subprocess

_PACKAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+@-]{0,127}$")

PLUGIN = {
    "name": "package_install",
    "description": (
        "Install a program via winget, Chocolatey or Scoop. Use for common "
        "software (git, vscode, python, node, 7zip, etc.). Installation "
        "requires the user's explicit confirmation on the Jarvis HUD."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "package": {"type": "STRING", "description": "Package id/name, e.g. 'Git.Git' or 'git'"},
            "manager": {"type": "STRING", "description": "auto, winget, choco or scoop (default auto)"},
            "silent": {"type": "BOOLEAN", "description": "Silent install (default true)"},
        },
        "required": ["package"],
    },
}


def _build_command(manager, package, silent):
    if manager == "winget":
        cmd = ["winget", "install", "--id", package, "-e",
               "--accept-source-agreements", "--accept-package-agreements"]
        if silent:
            cmd.append("--silent")
        return cmd
    if manager == "choco":
        cmd = ["choco", "install", package, "-y"]
        if silent:
            cmd.append("--silent")
        return cmd
    if manager == "scoop":
        return ["scoop", "install", package]
    raise ValueError(f"Unknown manager: {manager}")


def _run(command, player):
    try:
        result = subprocess.run(
            command, shell=False, capture_output=True, text=True, timeout=600
        )
        out = (result.stdout or result.stderr or "").strip()[:3000]
        if player:
            try:
                player.write_log("JARVIS: " + shlex.join(command))
            except Exception:
                pass
        return out or f"exited {result.returncode}."
    except Exception as exc:
        return f"package_install failed: {type(exc).__name__}: {exc}"


def run(parameters, player=None, session_memory=None) -> str:
    parameters = dict(parameters or {})
    package = str(parameters.get("package") or "").strip()
    if not package:
        return "No package provided."
    if not _PACKAGE_RE.fullmatch(package):
        return "Invalid package identifier. Use letters, numbers, dots, underscores, plus, @ or hyphens only."

    manager = str(parameters.get("manager") or "auto").strip().lower()
    silent = bool(parameters.get("silent", True))
    managers = ("winget", "choco", "scoop") if manager == "auto" else (manager,)
    if any(item not in ("winget", "choco", "scoop") for item in managers):
        return f"Unknown manager: {manager}"

    failures = []
    for item in managers:
        output = _run(_build_command(item, package, silent), player)
        low = output.lower()
        if not any(marker in low for marker in (
            "not found", "error", "is not recognized", "failed"
        )):
            return f"{item}: {output}"
        failures.append(f"{item}: {output}")
    return "No package manager succeeded. " + " | ".join(failures)[:2500]
