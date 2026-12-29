"""core/updater.py - atualização automática INCREMENTAL do Mark LVI.

Dois modos, detectados automaticamente:

* **Código-fonte (git clone):** consulta `origin/main` e aplica somente os
  objetos novos com `git fetch` + `git merge --ff-only`. Roda `pip install -r
  requirements.txt` apenas quando `requirements.txt` mudou (o cache do pip
  evita baixar pacotes já presentes). Se houver alterações locais rastreadas,
  NÃO aplica nada e avisa — nunca descarta trabalho do usuário.
* **Executável empacotado (Nuitka/Inno Setup):** consulta o manifesto
  `update-manifest.json` do último GitHub Release e baixa somente o patch
  binário bsdiff correspondente ao SHA-256 do exe atual. Valida o SHA-256 do
  resultado antes de trocar o arquivo; se não houver delta aplicável, faz
  fallback para o exe completo.

A verificação roda em thread daemon (ao abrir e a cada 24h por padrão), é
silenciosa quando offline e aplica automaticamente salvo opt-out em
`config/updater.json` (``{"auto_apply": false}``). Nenhuma credencial entra
em logs ou no manifesto.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Optional
from urllib.request import Request, urlopen

REPO = "lucbruna/Jarvis-Mark-LVI-Atualizado"
APP_VERSION = "1.0.0"
DEFAULT_INTERVAL = 24 * 3600
BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = BASE_DIR / "config" / "updater.json"
MANIFEST_NAME = "update-manifest.json"
_GITHUB_API = "https://api.github.com"
_STATUS_LOCK = threading.RLock()
_STATUS: dict = {"last_check": 0.0, "last_result": None, "last_error": ""}


# ── Utilitários ──────────────────────────────────────────────────────────────

def _hide_flags() -> dict:
    if os.name == "nt":
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        return {"creationflags": flags} if flags else {}
    return {}


def _run(args: list[str], cwd: Optional[Path] = None, timeout: float = 60.0
         ) -> subprocess.CompletedProcess:
    return subprocess.run(
        args, cwd=str(cwd) if cwd else None, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=max(1.0, float(timeout)),
        check=False, **_hide_flags(),
    )


def _http_get(url: str, timeout: float = 15.0,
              accept: str = "application/json") -> bytes:
    req = Request(str(url), headers={
        "User-Agent": f"MarkLVI-Updater/{APP_VERSION}",
        "Accept": accept,
    })
    with urlopen(req, timeout=max(1.0, float(timeout))) as resp:
        return resp.read()


def _http_json(url: str, timeout: float = 15.0):
    return json.loads(_http_get(url, timeout).decode("utf-8"))


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _config() -> dict:
    defaults = {"auto_apply": True, "check_interval_hours": 24}
    try:
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            defaults.update({k: v for k, v in data.items()
                             if k in ("auto_apply", "check_interval_hours")})
            defaults["auto_apply"] = bool(defaults["auto_apply"])
            defaults["check_interval_hours"] = max(
                1, int(float(defaults["check_interval_hours"])))
    except Exception:
        pass
    return defaults


def _safe_message(text) -> str:
    """Remove linhas que possam expor credenciais antes de registrar erros."""
    sensitive_markers = (
        "token=", "password=", "authorization:", "bearer ",
        "api_key=", "secret=", "client_secret=",
    )
    safe_lines = [
        line for line in str(text or "").strip().splitlines()
        if not any(marker in line.lower() for marker in sensitive_markers)
    ]
    return "\n".join(safe_lines)[:300]


def _log(ui, message: str) -> None:
    if ui is None:
        return
    try:
        ui.write_log(message)
    except Exception:
        pass


# ── Modo código-fonte (git checkout) ────────────────────────────────────────

def _is_git_checkout(root: Optional[Path] = None) -> bool:
    root = root or BASE_DIR
    try:
        return _run(["git", "rev-parse", "--is-inside-work-tree"],
                    cwd=root, timeout=10).stdout.strip() == "true"
    except Exception:
        return False


def _local_head(root: Optional[Path] = None) -> str:
    root = root or BASE_DIR
    try:
        return _run(["git", "rev-parse", "HEAD"], cwd=root,
                    timeout=10).stdout.strip()
    except Exception:
        return ""


def _remote_head(root: Optional[Path] = None, timeout: float = 10.0) -> str:
    """HEAD de origin/main; fallback para API pública se o remote falhar."""
    root = root or BASE_DIR
    try:
        res = _run(["git", "ls-remote", "origin", "refs/heads/main"],
                   cwd=root, timeout=timeout)
        if res.returncode == 0:
            for line in res.stdout.splitlines():
                sha = line.split()[0] if line.split() else ""
                if len(sha) == 40:
                    return sha
    except Exception:
        pass
    try:
        data = _http_json(f"{_GITHUB_API}/repos/{REPO}/commits/main", timeout)
        sha = str(data.get("sha") or "")
        return sha if len(sha) == 40 else ""
    except Exception:
        return ""


def _has_tracked_changes(root: Optional[Path] = None) -> bool:
    """True se há mudanças em arquivos rastreados (ignora arquivos ??)."""
    root = root or BASE_DIR
    try:
        res = _run(["git", "status", "--porcelain"], cwd=root, timeout=10)
        for line in res.stdout.splitlines():
            if line and not line.startswith("??"):
                return True
    except Exception:
        return True  # fail-safe: não aplicar se não foi possível inspecionar
    return False


def _requirements_bytes(root: Optional[Path] = None) -> bytes:
    root = root or BASE_DIR
    try:
        return (root / "requirements.txt").read_bytes()
    except OSError:
        return b""


def _apply_source(root: Optional[Path] = None, timeout: float = 60.0) -> dict:
    root = root or BASE_DIR
    before = _local_head(root)
    if _has_tracked_changes(root):
        return {
            "ok": False, "changed": False, "restart_required": False,
            "mode": "source", "current": before,
            "message": "Há alterações locais; atualização automática ignorada.",
        }
    fetch = _run(["git", "fetch", "origin", "main"], cwd=root, timeout=timeout)
    if fetch.returncode != 0:
        return {
            "ok": False, "changed": False, "restart_required": False,
            "mode": "source", "current": before,
            "message": "Não foi possível consultar origin/main (offline?).",
        }
    merge = _run(["git", "merge", "--ff-only", "origin/main"],
                 cwd=root, timeout=timeout)
    if merge.returncode != 0:
        return {
            "ok": False, "changed": False, "restart_required": False,
            "mode": "source", "current": before,
            "message": "Atualização não é fast-forward; aplicação manual necessária.",
        }
    after = _local_head(root)
    if after == before:
        return {
            "ok": True, "changed": False, "restart_required": False,
            "mode": "source", "current": after, "message": "Já está atualizado.",
        }
    req_changed = False
    pip_error = ""
    if _requirements_bytes(root) != _requirements_before:
        req_changed = True
        pip = _run([sys.executable, "-m", "pip", "install", "-r",
                    str(root / "requirements.txt")], cwd=root,
                   timeout=max(120.0, timeout))
        if pip.returncode != 0:
            pip_error = _safe_message(pip.stderr or pip.stdout)
    msg = (f"Atualização incremental aplicada ({before[:7]} → {after[:7]}). "
           "Reinicie para carregar o código novo.")
    if req_changed:
        msg += (" Dependências atualizadas." if not pip_error
                else f" Aviso ao atualizar dependências: {pip_error}")
    return {
        "ok": not pip_error, "changed": True, "restart_required": True,
        "mode": "source", "current": after, "from": before, "to": after,
        "requirements_updated": req_changed, "message": msg,
    }


_requirements_before = b""


# ── Modo executável empacotado (delta bsdiff) ───────────────────────────────

def _current_exe(exe_path: Optional[str] = None) -> Path:
    if exe_path:
        return Path(exe_path)
    if getattr(sys, "frozen", False):
        return Path(sys.executable)
    packaged = BASE_DIR / "dist_nuitka" / "Mark-LVI.exe"
    if packaged.exists():
        return packaged
    return Path(sys.executable)


def _release_info(timeout: float = 15.0) -> dict:
    data = _http_json(f"{_GITHUB_API}/repos/{REPO}/releases/latest", timeout)
    assets = data.get("assets") or []
    manifest = None
    for asset in assets:
        if asset.get("name") == MANIFEST_NAME:
            try:
                manifest = _http_json(
                    asset.get("browser_download_url"), timeout,
                    accept="application/json")
            except Exception:
                manifest = None
            break
    exe_asset = _find_exe_asset(assets, manifest or {})
    return {
        "tag": str(data.get("tag_name") or ""),
        "manifest": manifest if isinstance(manifest, dict) else None,
        "exe_asset": exe_asset,
    }


def _find_exe_asset(assets: list, manifest: dict) -> Optional[dict]:
    """Select the app executable by manifest name, never the installer .exe."""
    expected = str((manifest or {}).get("exe_name") or "Mark-LVI.exe").strip()
    if not expected:
        return None
    return next((asset for asset in assets
                 if str(asset.get("name") or "").casefold() == expected.casefold()),
                None)


def _matching_delta(manifest: dict, current_sha: str) -> Optional[dict]:
    target = str(manifest.get("exe_sha256") or "").lower()
    for item in manifest.get("deltas") or []:
        if not isinstance(item, dict):
            continue
        if (str(item.get("from") or "").lower() == current_sha.lower()
                and str(item.get("to") or "").lower() == target
                and len(str(item.get("name") or "")) > 0):
            return item
    return None


def _windows_replace_script(exe: Path, new_exe: Path, pid: int) -> str:
    """Batch helper that waits for this process and rolls back a failed move."""
    target = str(exe)
    staged = str(new_exe)
    backup = str(exe.with_name(exe.name + ".bak"))
    return (
        "@echo off\r\n"
        "setlocal\r\n"
        f'set "TARGET_PID={int(pid)}"\r\n'
        ":wait_for_exit\r\n"
        'tasklist /FI "PID eq %TARGET_PID%" /NH | find "%TARGET_PID%" >nul\r\n'
        "if not errorlevel 1 (\r\n"
        "  timeout /t 1 /nobreak >nul\r\n"
        "  goto wait_for_exit\r\n"
        ")\r\n"
        f'if exist "{backup}" del /f /q "{backup}" >nul 2>&1\r\n'
        f'move /y "{target}" "{backup}" >nul\r\n'
        "if errorlevel 1 goto failed\r\n"
        f'move /y "{staged}" "{target}" >nul\r\n'
        "if errorlevel 1 (\r\n"
        f'  move /y "{backup}" "{target}" >nul\r\n'
        "  goto failed\r\n"
        ")\r\n"
        f'start "" "{target}"\r\n'
        'del "%~f0"\r\n'
        "exit /b 0\r\n"
        ":failed\r\n"
        "exit /b 1\r\n"
    )


def _schedule_replace(exe: Path, new_data: bytes) -> None:
    """Stage the verified exe and replace it only after this process exits."""
    text = str(exe)
    new_exe = exe.with_name(exe.name + ".new")
    new_text = str(new_exe)
    for value in (text, new_text):
        if any(ch in value for ch in ('"', "\r", "\n", "%")):
            raise ValueError("Caminho do executável inválido para atualização.")
    new_exe.write_bytes(new_data)
    if os.name != "nt":
        os.replace(new_exe, exe)
        try:
            os.chmod(exe, 0o755)
        except OSError:
            pass
        return
    bat = Path(tempfile.gettempdir()) / f"marklvi_update_{os.getpid()}.bat"
    bat.write_text(_windows_replace_script(exe, new_exe, os.getpid()),
                   encoding="ascii")
    subprocess.Popen(
        ["cmd", "/c", "start", "", str(bat)],
        **_hide_flags(),
    )


def _apply_frozen(exe_path: Optional[str] = None, timeout: float = 30.0) -> dict:
    exe = _current_exe(exe_path)
    if not exe.exists():
        return {"ok": False, "changed": False, "restart_required": False,
                "mode": "frozen", "message": "Executável não encontrado."}
    current_sha = _sha256_file(exe)
    info = _release_info(timeout)
    manifest = info["manifest"]
    target_sha = str((manifest or {}).get("exe_sha256") or "").lower()
    new_data = None
    used_delta = False

    if manifest and current_sha == target_sha:
        return {"ok": True, "changed": False, "restart_required": False,
                "mode": "frozen", "current": current_sha,
                "message": "Já está na versão mais recente."}

    if manifest:
        delta = _matching_delta(manifest, current_sha)
        asset = None
        if delta:
            assets = _http_json(
                f"{_GITHUB_API}/repos/{REPO}/releases/latest", timeout
            ).get("assets") or []
            asset = next((a for a in assets
                          if a.get("name") == delta.get("name")), None)
        if asset:
            try:
                patch = _http_get(asset["browser_download_url"], timeout,
                                  accept="application/octet-stream")
                if _sha256_bytes(patch) == str(delta["sha256"]).lower():
                    import bsdiff4
                    candidate = bsdiff4.patch(exe.read_bytes(), patch)
                    if _sha256_bytes(candidate) == target_sha:
                        new_data = candidate
                        used_delta = True
            except Exception:
                new_data = None  # fallback para o exe completo

    if new_data is None:
        asset = info["exe_asset"]
        if not asset:
            return {"ok": False, "changed": False, "restart_required": False,
                    "mode": "frozen", "message": "Nenhum executável publicado."}
        new_data = _http_get(asset["browser_download_url"], timeout,
                             accept="application/octet-stream")
        if target_sha and _sha256_bytes(new_data) != target_sha:
            return {"ok": False, "changed": False, "restart_required": False,
                    "mode": "frozen",
                    "message": "Falha de integridade: SHA-256 do exe não confere."}

    _schedule_replace(exe, new_data)
    label = "patch incremental" if used_delta else "executável completo"
    return {
        "ok": True, "changed": True, "restart_required": True,
        "mode": "frozen", "delta_applied": used_delta,
        "from": current_sha, "to": _sha256_bytes(new_data),
        "message": (f"Atualização aplicada via {label} e verificada por SHA-256. "
                    "Reinicie para concluir."),
    }


# ── API pública ─────────────────────────────────────────────────────────────

def check_for_update(timeout: float = 10.0) -> Optional[dict]:
    """Verifica se há versão mais nova; None quando offline ou erro de rede."""
    if _is_git_checkout():
        local = _local_head()
        remote = _remote_head(timeout=timeout)
        if not remote:
            return None
        return {
            "available": bool(local and remote != local),
            "mode": "source", "current": local, "latest": remote,
            "reason": "", "delta_available": False,
        }
    try:
        info = _release_info(timeout)
        manifest = info["manifest"]
        if not manifest:
            return None
        current_sha = _sha256_file(_current_exe())
        target_sha = str(manifest.get("exe_sha256") or "").lower()
        return {
            "available": current_sha != target_sha,
            "mode": "frozen", "current": current_sha,
            "latest": str(manifest.get("tag") or info["tag"]),
            "reason": "",
            "delta_available": bool(_matching_delta(manifest, current_sha)),
        }
    except Exception:
        return None


def check_once(ui=None, current: str = "") -> Optional[str]:
    """Compatibilidade: avisa no log se houver nova versão e devolve o alvo."""
    info = check_for_update()
    if not info or not info.get("available"):
        return None
    latest = str(info.get("latest") or "")
    if current and latest == current:
        return None
    tag = latest[:7] if info["mode"] == "source" else latest
    _log(ui, f"SYS: Nova versão disponível: {tag}")
    return latest


def apply_update(exe_path: Optional[str] = None, auto: bool = False) -> dict:
    """Aplica a atualização incremental no modo detectado. Nunca levanta."""
    global _requirements_before
    mode = "frozen" if exe_path else ("source" if _is_git_checkout() else "frozen")
    try:
        if exe_path:
            return _apply_frozen(exe_path)
        if mode == "source":
            _requirements_before = _requirements_bytes()
            return _apply_source()
        return _apply_frozen()
    except Exception as e:
        return {
            "ok": False, "changed": False, "restart_required": False,
            "mode": mode, "message": _safe_message(e),
        }


def get_status() -> dict:
    with _STATUS_LOCK:
        snapshot = dict(_STATUS)
    cfg = _config()
    return {
        "repo": REPO, "version": APP_VERSION,
        "mode": "source" if _is_git_checkout() else "frozen",
        "current": _local_head() if _is_git_checkout() else str(_current_exe()),
        "auto_apply": cfg["auto_apply"],
        "check_interval_hours": cfg["check_interval_hours"],
        "last_check": snapshot["last_check"],
        "last_result": snapshot["last_result"],
        "last_error": snapshot["last_error"],
    }


def run_once(ui=None, auto_apply: Optional[bool] = None) -> dict:
    """Um ciclo de checagem + aplicação automática (usado pela thread e CLI)."""
    cfg = _config()
    should_apply = cfg["auto_apply"] if auto_apply is None else bool(auto_apply)
    result = {"ok": True, "changed": False, "restart_required": False,
              "message": "Sem atualização.", "mode": get_status()["mode"]}
    try:
        info = check_for_update()
        if info and info.get("available"):
            tag = str(info.get("latest") or "")[:7]
            if should_apply:
                result = apply_update()
                if result.get("changed"):
                    _log(ui, f"SYS: {result.get('message')}")
                elif not result.get("ok"):
                    _log(ui, f"SYS: Aviso de atualização: {result.get('message')}")
            else:
                result = {"ok": True, "changed": False,
                          "restart_required": False, "mode": info["mode"],
                          "message": f"Atualização disponível: {tag} (aplicação manual)."}
                _log(ui, f"SYS: Nova versão disponível: {tag}")
        with _STATUS_LOCK:
            _STATUS["last_check"] = time.time()
            _STATUS["last_result"] = result
            _STATUS["last_error"] = ""
    except Exception as e:
        msg = _safe_message(e)
        with _STATUS_LOCK:
            _STATUS["last_check"] = time.time()
            _STATUS["last_error"] = msg
        result = {"ok": False, "changed": False, "restart_required": False,
                  "message": msg, "mode": get_status()["mode"]}
    return result


def _request_ui_restart(ui=None, on_restart=None) -> bool:
    """Ask the UI thread to close so the process can exit before exe replacement."""
    try:
        if callable(on_restart):
            on_restart()
            return True
        root = getattr(ui, "root", None)
        after = getattr(root, "after", None)
        destroy = getattr(root, "destroy", None)
        if callable(after) and callable(destroy):
            after(0, destroy)
            return True
    except Exception as e:
        _log(ui, f"SYS: Não foi possível reiniciar após atualização: {_safe_message(e)}")
    return False


def start_background(ui=None, current: str = "",
                     interval: float = DEFAULT_INTERVAL,
                     auto_apply: Optional[bool] = None,
                     on_restart=None) -> threading.Thread:
    """Thread daemon: checks on launch and periodically; closes UI after a staged update."""
    cfg = _config()
    hours = float(cfg.get("check_interval_hours", 24))
    wait_s = float(interval) if interval else max(1.0, hours * 3600.0)
    apply_flag = cfg["auto_apply"] if auto_apply is None else bool(auto_apply)

    def loop() -> None:
        while True:
            try:
                result = run_once(ui=ui, auto_apply=apply_flag)
                if result.get("changed") and result.get("restart_required"):
                    if not _request_ui_restart(ui, on_restart):
                        _log(ui, "SYS: Atualização baixada; feche o Jarvis para concluir a troca do executável.")
                    return
            except Exception as e:
                _log(ui, f"SYS: Verificação de atualização falhou: {_safe_message(e)}")
            time.sleep(max(5.0, wait_s))

    t = threading.Thread(target=loop, daemon=True, name="MarkLVIAutoUpdater")
    t.start()
    return t


def _main(argv: Optional[list[str]] = None) -> int:
    import argparse
    parser = argparse.ArgumentParser(description="Atualizador incremental Mark LVI")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--status", action="store_true")
    args = parser.parse_args(argv)
    if args.check:
        print(json.dumps(check_for_update() or {"available": False, "reason": "offline"},
                         ensure_ascii=False, indent=2))
    elif args.apply:
        print(json.dumps(apply_update(), ensure_ascii=False, indent=2))
    else:
        print(json.dumps(get_status(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
