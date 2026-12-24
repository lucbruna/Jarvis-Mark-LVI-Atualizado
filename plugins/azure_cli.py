import os
import shlex
import shutil
import subprocess

PLUGIN = {"name": "azure_cli", "description": "Run an Azure CLI command (requires az configured).", "parameters": {"type": "OBJECT", "properties": {"command": {"type": "STRING"}}, "required": ["command"]}}


def run(parameters, player=None, session_memory=None):
    cmd = (parameters.get("command") or "").strip()
    if not cmd:
        return "No command provided."

    try:
        executable = shutil.which("az")
        if not executable:
            return "az CLI not found."

        args = shlex.split(cmd, posix=True)
        # Windows may resolve CLI launchers to batch files. Python can route
        # those through cmd.exe even with shell=False, so reject shell syntax.
        if os.name == "nt" and executable.lower().endswith((".cmd", ".bat")):
            if any(char in cmd for char in "&|<>^%!\\r\\n"):
                return "Command rejected: shell metacharacters are not allowed."

        def _execute():
            result = subprocess.run(
                [executable, *args], shell=False,
                capture_output=True, text=True, timeout=120,
            )
            output = (result.stdout or result.stderr or "").strip()[:2000]
            if result.returncode:
                return f"az exited {result.returncode}: {output}"
            return output or f"az command completed (no output)."

        from core.gated import gate
        return gate(
            key="azure_cli",
            title="Run AZURE CLI command",
            detail=f"az {cmd}",
            run=_execute,
        )
    except Exception as exc:
        return f"Sir, azure_cli failed: {exc}"
