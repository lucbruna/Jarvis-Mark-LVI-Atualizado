"""core/auto_updater.py — opt-in automatic FULL update of JARVIS from GitHub.

When `auto_update` is enabled in config/api_keys.json, a background daemon
thread polls the configured GitHub repository/branch for its commit SHA. Every
time the remote tip differs from the locally installed SHA, it applies a
complete update of the code tree:

  * git checkout — creates a backup branch, backs up config/ and memory/,
    fetches the branch directly from GitHub by URL (no remote added, no
    credentials needed for a public repo) and resets the tree to that tip.
    A dirty tracked tree is refused so local edits are never destroyed.
  * plain folder (no .git) — backs up config/ and memory/, downloads the
    branch ZIP, overwrites every upstream file, removes files that were part
    of the previous upstream snapshot but were deleted upstream, and never
    touches protected user data paths.

After a successful update the app can restart itself once (`auto_update_restart`,
default true). The applied SHA is recorded in config/auto_update_state.json so
the restart does not trigger another update.

Settings in config/api_keys.json (all optional):
    auto_update: false                       # opt-in
    auto_update_repo: lucbruna/Jarvis-Mark-LVI-Atualizado
    auto_update_branch: main
    auto_update_interval: 5                  # minutes between polls
    auto_update_restart: true
"""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

from memory import config_manager

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_REPO = "lucbruna/Jarvis-Mark-LVI-Atualizado"
DEFAULT_BRANCH = "main"
STATUS_FILE = "auto_update_state.json"
_PROTECTED = frozenset({
    "config", "memory", ".git", ".auto_update_backups", "uploads",
    "__pycache__", ".venv", "venv", "Output",
})
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_BRANCH_RE = re.compile(r"^[A-Za-z0-9_./-]+$")

_watcher: threading.Thread | None = None


def settings() -> dict:
    return config_manager.get_auto_update_config()


def set_enabled(enabled: bool) -> dict:
    """Turn the automatic updater on or off and return the new settings."""
    config_manager.save_auto_update_config(auto_update=bool(enabled))
    return settings()


def _git(root: Path, *args: str, timeout: int = 180) -> tuple[int, str]:
    try:
        r = subprocess.run(["git", *args], cwd=str(root), capture_output=True,
                           text=True, timeout=timeout)
        return r.returncode, ((r.stdout or "") + (r.stderr or "")).strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)


def _state_path(root: Path) -> Path:
    return root / "config" / STATUS_FILE


def _state(root: Path) -> dict:
    try:
        data = json.loads(_state_path(root).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_state(root: Path, **values) -> None:
    path = _state_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = _state(root)
    data.update(values)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def local_sha(root: Path = ROOT) -> str:
    """Installed commit: git HEAD when available, else the recorded update SHA."""
    if (root / ".git").exists():
        rc, out = _git(root, "rev-parse", "HEAD")
        sha = out.strip().lower()
        if rc == 0 and _SHA_RE.match(sha):
            return sha
    return str(_state(root).get("sha") or "").lower()


def remote_sha(repo: str, branch: str, urlopen=None) -> str:
    """Current tip SHA from GitHub's commits API. `urlopen` is injectable for tests."""
    if not _REPO_RE.match(repo or "") or not _BRANCH_RE.match(branch or ""):
        raise ValueError("invalid repository or branch name")
    url = f"https://api.github.com/repos/{repo}/commits/{branch}"
    req = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json",
        "Cache-Control": "no-cache",  # avoid a stale CDN SHA right after a push
        "User-Agent": "JarvisAutoUpdater/1",
    })
    opener = urlopen or urllib.request.urlopen
    with opener(req, timeout=12) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    sha = str(data.get("sha") or "").lower()
    if not _SHA_RE.match(sha):
        raise ValueError("GitHub returned no valid commit SHA")
    return sha


def check(root: Path = ROOT, urlopen=None) -> dict:
    """Read-only comparison against GitHub. Never modifies any file."""
    cfg = settings()
    local = local_sha(root)
    try:
        remote = remote_sha(cfg["repo"], cfg["branch"], urlopen=urlopen)
        error = ""
    except Exception as e:
        remote, error = "", str(e)[:200]
    return {
        "enabled": cfg["enabled"],
        "repo": cfg["repo"],
        "branch": cfg["branch"],
        "interval": cfg["interval"],
        "restart": cfg["restart"],
        "local_sha": local,
        "remote_sha": remote,
        "update_available": bool(remote and remote != local),
        "error": error,
    }


def _backup_user_data(root: Path, stamp: str) -> Path:
    dest = root / ".auto_update_backups" / f"update-{stamp}"
    dest.mkdir(parents=True, exist_ok=True)
    for name in ("config", "memory"):
        src = root / name
        if src.is_dir():
            shutil.copytree(src, dest / name, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    return dest


def _apply_git(root: Path, git_url: str, branch: str, stamp: str) -> str:
    rc, status = _git(root, "status", "--porcelain")
    if rc != 0:
        raise RuntimeError("not a usable git checkout")
    dirty = [ln[3:] for ln in status.splitlines()
             if ln and not ln.startswith("??")]
    if dirty:
        raise RuntimeError("tracked files have local edits — commit or stash them before updating: "
                           + ", ".join(dirty[:5]))
    backup = f"backup/auto-update-{stamp}"
    rc, out = _git(root, "branch", backup, "HEAD")
    if rc != 0:
        raise RuntimeError(f"could not create backup branch: {out[-200:]}")
    rc, out = _git(root, "fetch", git_url, branch, timeout=300)
    if rc != 0:
        raise RuntimeError(f"git fetch failed: {out[-250:]}")
    rc, out = _git(root, "reset", "--hard", "FETCH_HEAD", timeout=180)
    if rc != 0:
        raise RuntimeError(f"git reset failed (backup at {backup}): {out[-250:]}")
    return backup


def _protected(rel: str) -> bool:
    parts = Path(rel).parts
    return (not parts or parts[0] in _PROTECTED
            or any(part in ("..", "") or part == "__pycache__"
                   or part.endswith(".pyc") for part in parts))


def _apply_zip(root: Path, repo: str, branch: str, urlopen=None) -> list[str]:
    url = f"https://codeload.github.com/{repo}/zip/refs/heads/{branch}"
    req = urllib.request.Request(url, headers={"User-Agent": "JarvisAutoUpdater/1"})
    opener = urlopen or urllib.request.urlopen
    with opener(req, timeout=120) as resp:
        blob = resp.read()
    old_managed = set(_state(root).get("managed_files") or [])
    new_managed: set[str] = set()
    with zipfile.ZipFile(io.BytesIO(blob)) as zf:
        names = [n for n in zf.namelist() if not n.endswith("/")]
        if not names:
            raise RuntimeError("GitHub archive is empty")
        prefix = names[0].split("/")[0] + "/"
        with tempfile.TemporaryDirectory() as td:
            zf.extractall(td)
            extracted = Path(td) / prefix.rstrip("/")
            for entry in names:
                rel = entry[len(prefix):] if entry.startswith(prefix) else entry
                if not rel or _protected(rel):
                    continue
                src = Path(td) / entry
                if not src.is_file():
                    continue
                dest = root / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dest)
                new_managed.add(rel.replace("\\", "/"))
    # Only remove files that a previous upstream snapshot owned; custom user
    # plugins and personal data are untouched.
    for rel in old_managed - new_managed:
        if _protected(rel):
            continue
        (root / rel).unlink(missing_ok=True)
    return sorted(new_managed)


def apply_full(root: Path = ROOT, expected_sha: str = "", urlopen=None,
               git_url: str = "") -> dict:
    """Apply a complete update from GitHub. Returns a status dict, never raises."""
    root = Path(root).resolve()
    cfg = settings()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    try:
        sha = expected_sha or remote_sha(cfg["repo"], cfg["branch"], urlopen=urlopen)
        local = local_sha(root)
        if sha and sha == local:
            return {"ok": True, "up_to_date": True, "sha": sha, "restart": False}

        backup_dir = _backup_user_data(root, stamp)
        backup_branch = ""
        if (root / ".git").exists():
            backup_branch = _apply_git(
                root, git_url or f"https://github.com/{cfg['repo']}.git",
                cfg["branch"], stamp)
            rc, files = _git(root, "ls-files")
            managed = [f for f in files.splitlines() if f and not _protected(f)]
        else:
            managed = _apply_zip(root, cfg["repo"], cfg["branch"], urlopen=urlopen)

        _save_state(root, sha=sha, applied_at=time.time(),
                    backup=str(backup_dir), backup_branch=backup_branch,
                    managed_files=managed)
        return {"ok": True, "sha": sha, "backup": str(backup_dir),
                "backup_branch": backup_branch, "restart": cfg["restart"]}
    except Exception as e:
        return {"ok": False, "error": str(e)[:300]}


def restart_app(root: Path = ROOT) -> None:
    """Launch a fresh copy of JARVIS and end this process."""
    root = Path(root)
    args = [sys.executable]
    if (root / "main.py").is_file():
        args.append(str(root / "main.py"))
    flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen(args, cwd=str(root), close_fds=True, creationflags=flags)
    time.sleep(0.3)
    os._exit(0)


def start_watcher(root: Path = ROOT, on_update=None) -> threading.Thread | None:
    """Start the opt-in background update watcher. No-op when disabled."""
    global _watcher
    if not settings()["enabled"]:
        return None
    if _watcher is not None and _watcher.is_alive():
        return _watcher
    root = Path(root).resolve()

    def loop() -> None:
        while True:
            time.sleep(20)
            cfg = settings()
            if not cfg["enabled"]:
                continue
            try:
                info = check(root)
                if info["error"]:
                    print(f"[AutoUpdate] {info['error']}")
                elif info["update_available"]:
                    print(f"[AutoUpdate] GitHub has {info['remote_sha'][:7]} "
                          f"(local {info['local_sha'][:7] or 'none'}) — updating completely")
                    res = apply_full(root, expected_sha=info["remote_sha"])
                    print(f"[AutoUpdate] {res}")
                    if res["ok"]:
                        if on_update is not None:
                            on_update(res)
                        elif cfg["restart"]:
                            restart_app(root)
            except Exception as e:
                print(f"[AutoUpdate] {e}")
            time.sleep(max(10, settings()["interval"] * 60 - 20))

    _watcher = threading.Thread(target=loop, name="JarvisAutoUpdate", daemon=True)
    _watcher.start()
    return _watcher
