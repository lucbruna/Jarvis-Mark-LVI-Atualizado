"""
JARVIS plugin - update this project from the upstream Mark-LVIII, safely.

The fork's updater patched a compiled .exe from its own release channel;
that model does not fit a source checkout people actually modify. This one
works like a careful collaborator instead:

  check  fetches upstream (FatihMakes/Mark-LVIII) and reports how many
         commits it has that we don't, how many local-only commits we have,
         and which files would change. Read-only.
  apply  behind the core.confirm gate: creates a backup branch of the
         current HEAD, then merges upstream/main --no-commit. On conflict
         it aborts the merge, leaves the tree exactly as it was, and lists
         the conflicted files. On success it commits the merge and asks for
         a restart. Your local commits and plugins are never force-reset.

Refusals are deliberate: a dirty tracked tree blocks apply (commit or stash
first), and the only remote ever added automatically is the canonical
upstream.

Action `auto` configures the opt-in automatic FULL updater (core/auto_updater):
`on`, `off`, `status` or `now`. When on, a background thread polls this fork on
GitHub and replaces the entire code tree whenever the branch tip changes,
backing up config/ and memory/ first and restarting the app.
"""
from __future__ import annotations

import subprocess
import threading
import time
from pathlib import Path

from core import outcome

_TOOL = "jarvis_updater"
REPO_ROOT = Path(__file__).resolve().parent.parent
UPSTREAM_URL = "https://github.com/FatihMakes/Mark-LVIII.git"


def _git(repo: Path, *args: str, timeout: int = 180) -> tuple[int, str]:
    r = subprocess.run(["git", *args], cwd=str(repo), capture_output=True,
                       text=True, timeout=timeout)
    return r.returncode, ((r.stdout or "") + (r.stderr or "")).strip()


def _log(player, msg: str) -> None:
    print(msg)
    try:
        if player is not None and hasattr(player, "write_log"):
            player.write_log(msg)
    except Exception:
        pass


def _say(player, text: str) -> None:
    fn = getattr(player, "request_say", None) if player is not None else None
    if callable(fn):
        try:
            fn(text)
            return
        except Exception:
            pass
    _log(player, text)


def _ensure_upstream(repo: Path) -> str:
    """'' when usable, else why not. Auto-adds the canonical upstream only
    for this project's own checkout."""
    rc, out = _git(repo, "remote")
    if rc != 0:
        return "not a git repository"
    if "upstream" in out.split():
        return ""
    if repo.resolve() == REPO_ROOT.resolve():
        rc2, out2 = _git(repo, "remote", "add", "upstream", UPSTREAM_URL)
        return "" if rc2 == 0 else f"could not add upstream remote: {out2[:200]}"
    return "no 'upstream' remote configured"


def _fetch_upstream(repo: Path) -> str:
    err = _ensure_upstream(repo)
    if err:
        return err
    rc, out = _git(repo, "fetch", "upstream", "main", timeout=300)
    return "" if rc == 0 else f"git fetch failed: {out[-300:]}"


def _check(repo: Path) -> dict:
    """Read-only status vs upstream/main. Caller fetches first if wanted."""
    rc, behind = _git(repo, "rev-list", "--count", "HEAD..upstream/main")
    rc2, ahead = _git(repo, "rev-list", "--count", "upstream/main..HEAD")
    rc3, files = _git(repo, "diff", "--name-only", "HEAD", "upstream/main")
    rc4, subject = _git(repo, "log", "-1", "--format=%s", "upstream/main")
    return {
        "behind": int(behind) if behind.isdigit() else 0,
        "ahead": int(ahead) if ahead.isdigit() else 0,
        "changed_files": [f for f in files.splitlines() if f] if rc3 == 0 else [],
        "upstream_tip": subject[:120],
    }


def _apply_merge(repo: Path, log) -> str:
    """Backup branch + conflict-safe merge. Runs only inside the confirm
    gate's worker (or in tests calling it directly)."""
    try:
        err = _fetch_upstream(repo)
        if err:
            return outcome.failed(_TOOL, err)
        rc, status = _git(repo, "status", "--porcelain")
        tracked_dirty = [ln for ln in status.splitlines()
                         if ln and not ln.startswith("??")]
        if tracked_dirty:
            return outcome.failed(
                _TOOL, "working tree has uncommitted changes — commit or stash them before updating")
        info = _check(repo)
        if info["behind"] == 0:
            return outcome.done(_TOOL, note="already up to date with upstream")
        stamp = time.strftime("%Y%m%d-%H%M%S")
        backup = f"backup/pre-update-{stamp}"
        rc, out = _git(repo, "branch", backup, "HEAD")
        if rc != 0:
            return outcome.failed(_TOOL, f"could not create backup branch: {out[:250]}")
        log(f"[updater] backup branch criada: {backup}")
        rc, out = _git(repo, "merge", "--no-commit", "--no-ff", "upstream/main", timeout=300)
        if rc != 0:
            _rc2, conflicts = _git(repo, "diff", "--name-only", "--diff-filter=U")
            _git(repo, "merge", "--abort")
            names = ", ".join(conflicts.splitlines()[:8]) or "desconhecidos"
            return outcome.failed(
                _TOOL,
                f"conflitos em: {names}. Merge abortado, nada mudou. "
                f"Sua cópia segura está na branch {backup}.")
        rc, out = _git(repo, "commit", "--no-edit", timeout=120)
        if rc != 0:
            _git(repo, "merge", "--abort")
            return outcome.failed(_TOOL, f"o commit do merge falhou e foi abortado: {out[-300:]}")
        return outcome.done(
            _TOOL, backup=backup, upstream_new=str(info["behind"]),
            changed=str(len(info["changed_files"])),
            note="atualização aplicada — reinicie o JARVIS (iniciar.bat) para usar a nova versão")
    except subprocess.TimeoutExpired:
        try:
            _git(repo, "merge", "--abort")
        except Exception:
            pass
        return outcome.failed(_TOOL, "a operação passou do tempo limite; merge abortado se estava em curso")
    except Exception as e:
        return outcome.failed(_TOOL, str(e)[:320])


PLUGIN = {
    "name": _TOOL,
    "description": (
        "Update JARVIS itself from the upstream Mark-LVIII repository, safely. "
        "Use for: 'atualiza o jarvis', 'tem versão nova?', 'check for updates', "
        "'sincroniza com o upstream do Fatih', 'traz as novidades do Mark-LVIII'. "
        "Action 'check' compares with upstream read-only (how many new commits, "
        "which files would change). Action 'apply' merges upstream behind the "
        "on-screen CONFIRM gate, after creating a backup branch; conflicts abort "
        "the merge cleanly and nothing is lost. Restart JARVIS afterwards. Do "
        "NOT use for updating a plugin or for pushing your own repo (git_github). "
        "Action 'auto' turns on/off or runs the automatic full update from this "
        "fork on GitHub (mode: 'on', 'off', 'status', 'now')."
    ),
    "brief": "Atualiza o JARVIS do upstream/GitHub com backup; liga ou desliga a atualização automática completa.",
    "tier": "extra",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "'check' = só compara, 'apply' = merge com backup, 'auto' = atualização automática completa.",
                "enum": ["check", "apply", "auto"],
            },
            "mode": {
                "type": "STRING",
                "description": "For action 'auto': 'on' (ativar), 'off' (desativar), 'status' (consultar), 'now' (aplicar agora).",
                "enum": ["on", "off", "status", "now"],
            },
            "repo": {
                "type": "STRING",
                "description": "Optional path of the JARVIS checkout for 'check'/'apply' (omit normally — defaults to this project).",
            },
        },
        "required": ["action"],
    },
}


def _resolve_repo(params: dict) -> tuple[Path | None, str]:
    raw = str(params.get("repo") or "").strip()
    if not raw:
        return REPO_ROOT, ""
    p = Path(raw).expanduser().resolve()
    home = Path.home().resolve()
    if not str(p).startswith(str(home)):
        return None, "repo must be inside your home folder"
    if not (p / ".git").exists():
        return None, f"not a git checkout: {p}"
    return p, ""


def _auto(params: dict, player) -> str:
    """Configure / inspect / trigger the automatic full update from GitHub."""
    from core import auto_updater as au
    mode = str(params.get("mode") or "status").strip().lower()
    if mode == "on":
        cfg = au.set_enabled(True)
        au.start_watcher()
        return outcome.done(
            _TOOL, auto_update="on", repo=cfg["repo"],
            branch=cfg["branch"], interval_min=str(cfg["interval"]),
            note="atualização automática ativada; toda alteração no GitHub será aplicada por completo")
    if mode == "off":
        cfg = au.set_enabled(False)
        return outcome.done(_TOOL, auto_update="off", repo=cfg["repo"],
                            note="atualização automática desativada")
    info = au.check()
    if mode == "status":
        return outcome.done(
            _TOOL, auto_update="on" if info["enabled"] else "off",
            repo=f"{info['repo']}@{info['branch']}",
            local_sha=info["local_sha"][:7] or "-",
            remote_sha=info["remote_sha"][:7] or "-",
            update="available" if info["update_available"] else "up to date",
            note=info["error"] or "intervalo de verificação: "
                 f"{info['interval']} min")
    if mode == "now":
        if not info["update_available"]:
            return outcome.done(_TOOL, note="já está atualizado com o GitHub")
        from core import confirm
        detail = (f"Repo: {info['repo']}@{info['branch']}\n"
                  f"Local: {info['local_sha'][:7] or 'não instalado via git'}\n"
                  f"GitHub: {info['remote_sha'][:7]}\n\n"
                  "Será feita uma atualização COMPLETA (backup de config/ e memory/ "
                  "antes; branch de backup se for um checkout git).")
        return confirm.request(
            _TOOL, "Aplicar a atualização completa do GitHub agora?",
            detail,
            lambda: au.apply_full(expected_sha=info["remote_sha"]),
            report=lambda res: _say(player, res))
    return outcome.failed(_TOOL, f"unknown auto mode: {mode}")


def run(parameters: dict, player=None, session_memory=None) -> str:
    try:
        params = parameters or {}
        action = (params.get("action") or "check").strip().lower()
        if action == "auto":
            return _auto(params, player)
        repo, err = _resolve_repo(params)
        if err or repo is None:
            return outcome.failed(_TOOL, err or "missing repo")
        if action == "check":
            ferr = _fetch_upstream(repo)
            if ferr:
                return outcome.failed(_TOOL, ferr)
            info = _check(repo)
            files = ", ".join(info["changed_files"][:8])
            return outcome.done(
                _TOOL, upstream_new=str(info["behind"]), local_only=str(info["ahead"]),
                changed_files=files or "-",
                note=(f"upstream tip: {info['upstream_tip']}" if info["upstream_tip"] else "sem info"))
        if action == "apply":
            ferr = _fetch_upstream(repo)
            if ferr:
                return outcome.failed(_TOOL, ferr)
            info = _check(repo)
            if info["behind"] == 0:
                return outcome.done(_TOOL, note="already up to date with upstream")
            from core import confirm
            detail = (f"Repo: {repo}\n"
                      f"Commits novos do upstream: {info['behind']} · seus commits locais: {info['ahead']}\n"
                      f"Arquivos que mudariam: {len(info['changed_files'])}\n"
                      + ", ".join(info["changed_files"][:10])
                      + "\n\nSerá criada uma branch de backup antes do merge.")
            return confirm.request(
                _TOOL, "Atualizar o JARVIS a partir do upstream?",
                detail,
                lambda: _apply_merge(repo, lambda m: _log(player, m)),
                report=lambda res: _say(player, res))
        return outcome.failed(_TOOL, f"unknown action: {action}")
    except Exception as e:
        return outcome.failed(_TOOL, str(e)[:320])
