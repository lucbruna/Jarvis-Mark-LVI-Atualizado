"""Checklist assistido por ADB para validação física do Jarvis Android.

Não executa ações destrutivas; apenas lê estado do dispositivo quando ADB existe.
"""
from __future__ import annotations

import shutil
import subprocess
import sys


def run(cmd):
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    return p.returncode, (p.stdout or "") + (("\n" + p.stderr) if p.stderr else "")


def main():
    adb = shutil.which("adb")
    if not adb:
        print("ADB nao encontrado. Instale Android Platform Tools e rode: adb devices")
        return 2
    code, out = run([adb, "devices", "-l"])
    print(out.strip())
    if code != 0 or "\tdevice" not in out:
        print("\nNenhum aparelho em estado 'device'. Ative depuracao USB e autorize o PC.")
        return 1
    print("\n== Pacotes/servicos (filtro jarvis) ==")
    for cmd in (
        [adb, "shell", "dumpsys", "activity", "services"],
        [adb, "shell", "dumpsys", "notification", "--noredact"],
    ):
        _, text = run(cmd)
        for line in text.splitlines():
            if "jarvis" in line.lower() or "desktopcommand" in line.lower():
                print(line[:300])
    print("\n== Ultimos logs (filtro) ==")
    _, logs = run([adb, "logcat", "-d"])
    hits = [l for l in logs.splitlines() if any(k in l.lower() for k in ("jarvis", "desktopcommand", "gemini", "ssl", "exception"))]
    for line in hits[-120:]:
        print(line[:400])
    print("\nChecklist manual: docs/VALIDACAO_ANDROID_FISICA.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
