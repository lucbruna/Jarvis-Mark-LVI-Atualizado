"""
JARVIS plugin - download a GitHub project into its own folder and set it up.

Teaches the assistant the multi-step job it did not have: "baixa esse projeto
do github, cria a pasta e configura". The flow is deliberately split:

  prepare  git clone (shallow) into ~/JarvisProjects/<repo> (or a folder the
           user names) and ANALYSE what landed - Python/Node/Rust/Go/Docker,
           entrypoint, README title. This only downloads and reads; it never
           executes anything from the cloned code. Runs on a worker thread
           and announces the plan when done.
  setup    executes the install - venv + pip for Python, npm for Node -
           behind the core.confirm gate: a person presses CONFIRM on screen
           before one line of the downloaded project's setup runs. The model
           cannot forge that click, and neither can this plugin.
  run      launches the detected entrypoint (main.py/app.py/run.py via the
           project's venv, or `npm start`), also confirm-gated.
  status   what was downloaded / installed, from .jarvis-analysis.json.

Safety rules enforced here, not left to the prompt: the target must live
under ~/JarvisProjects or somewhere inside the user's home (never a system
path); an existing non-empty folder is refused, never overwritten; and
cloning a repo is the only network/exec step prepare performs.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from core import outcome

_TOOL = "github_project_setup"
BASE_DIR = Path.home() / "JarvisProjects"
ANALYSIS_NAME = ".jarvis-analysis.json"
REPORT_NAME = ".jarvis-setup-report.txt"
_clone_lock = threading.Lock()

PLUGIN = {
    "name": _TOOL,
    "description": (
        "Download a project from GitHub (or any git URL), create its folder and "
        "CONFIGURE it so it is ready to run. Use for: 'baixa esse projeto do "
        "github e configura', 'clona esse repo e instala as dependências', "
        "'download and set up https://github.com/owner/repo', 'cria a pasta e "
        "deixa o projeto rodando', 'instala e configura o que você baixou'. "
        "Actions: 'prepare' clones and analyses (nothing executes), 'setup' "
        "installs dependencies behind the on-screen CONFIRM gate, 'run' "
        "launches the detected entrypoint (also gated), 'status' reports what "
        "is in the folder. Do NOT use for opening apps (open_app), committing "
        "(git_github), or one-off shell commands (command_runner)."
    ),
    "brief": "Clone a GitHub repo into ~/JarvisProjects, analyse it, then install deps and launch it — all confirm-gated.",
    "behavior": "NON_BLOCKING",
    "tier": "extra",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "'prepare' (clone + analyse only), 'setup' (install deps, confirm-gated), 'run' (launch entrypoint, confirm-gated), 'status'.",
                "enum": ["prepare", "setup", "run", "status"],
            },
            "url": {
                "type": "STRING",
                "description": "Repository URL (https://github.com/owner/repo) or a local git path. Required for 'prepare'.",
            },
            "folder": {
                "type": "STRING",
                "description": "Optional target folder name under ~/JarvisProjects, or an absolute path inside the user's home. Refused if it already exists with files.",
            },
            "branch": {
                "type": "STRING",
                "description": "Optional git branch to clone.",
            },
        },
        "required": ["action"],
    },
}


def _log(player, msg: str) -> None:
    try:
        print(msg)
    except Exception:
        pass
    try:
        if player is not None and hasattr(player, "write_log"):
            player.write_log(msg)
    except Exception:
        pass


def _say(player, text: str) -> None:
    """Announce on the conversation when the speech bridge exists."""
    fn = getattr(player, "request_say", None) if player is not None else None
    if callable(fn):
        try:
            fn(text)
            return
        except Exception:
            pass
    _log(player, text)


def _url_error(url: str) -> str:
    u = (url or "").strip()
    if not u:
        return "missing url"
    if any(c in u for c in " \t\r\n;|&$`\"'<>"):
        return "url contains illegal characters"
    if u.startswith(("https://", "http://", "git@", "ssh://git@")):
        return ""
    p = Path(u).expanduser()
    if p.is_dir():
        return ""                      # local repository / mirror path
    return "unsupported url — use an https git URL or a local path"


def _target_path(url: str, folder: str) -> tuple[Path | None, str]:
    """Where the project will live. Pure path computation (no existence
    checks); callers decide whether existing content is an error."""
    base = BASE_DIR.resolve()
    f = (folder or "").strip()
    if f:
        if ".." in Path(f).parts:
            return None, "folder may not contain '..'"
        p = Path(f).expanduser()
        cand = p.resolve() if p.is_absolute() else (base / p).resolve()
        home = Path.home().resolve()
        if cand == home or not str(cand).startswith(str(home)):
            return None, "folder must be inside your home folder"
        # nothing directly in a system root, nothing at drive root
        if len(cand.parts) < 4 and not str(cand).startswith(str(base)):
            return None, "folder is too close to a systemroot — pick a deeper path"
        return cand, ""
    name = (url or "").strip().rstrip("/").removesuffix(".git")
    name = re.sub(r"[^A-Za-z0-9._-]", "-", name.rsplit("/", 1)[-1].rsplit(":", 1)[-1]) or "repo"
    return base / name, ""


def _is_nonempty(p: Path) -> bool:
    try:
        return p.exists() and any(p.iterdir())
    except Exception:
        return False


def _tail(text: str, n: int = 900) -> str:
    t = (text or "").strip()
    return t[-n:] if len(t) > n else t


def _run_cmd(cmd: list[str], cwd: Path | None, timeout: int) -> tuple[int, str]:
    r = subprocess.run(cmd, cwd=str(cwd) if cwd else None,
                       capture_output=True, text=True, timeout=timeout)
    return r.returncode, _tail((r.stdout or "") + (r.stderr or ""), 2500)


def _clone_and_analyse_extract(url: str, target: Path, branch: str, log) -> dict:
    if not shutil.which("git"):
        raise RuntimeError("git is not installed or not on PATH")
    target.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["git", "clone", "--depth", "1"]
    if branch:
        cmd += ["--branch", branch]
    cmd += [url, str(target)]
    log(f"[repo_setup] clonando {url} -> {target}")
    rc, out = _run_cmd(cmd, None, 900)
    if rc != 0:
        raise RuntimeError(f"git clone falhou: {_tail(out, 400)}")
    return _analyse(target, url)


def _analyse(target: Path, url: str = "") -> dict:
    top = {p.name for p in target.iterdir() if p.is_file()}
    stacks: list[str] = []
    a: dict = {"url": url, "target": str(target), "stacks": stacks,
               "analysed_at": datetime.now(timezone.utc).isoformat()}
    if top & {"requirements.txt", "pyproject.toml", "setup.py", "Pipfile"}:
        stacks.append("python")
        if ".python-version" in top:
            try:
                a["python_version"] = (target / ".python-version").read_text(
                    encoding="utf-8", errors="replace").strip().splitlines()[0][:20]
            except Exception:
                pass
    for cand in ("main.py", "app.py", "run.py", "server.py", "__main__.py"):
        if cand in top:
            a["entrypoint"] = cand
            break
    if "package.json" in top:
        stacks.append("node")
        if "package-lock.json" in top:
            a["node_manager"] = "npm"
        elif "yarn.lock" in top:
            a["node_manager"] = "yarn"
        elif "pnpm-lock.yaml" in top:
            a["node_manager"] = "pnpm"
        else:
            a["node_manager"] = "npm"
        try:
            pkg = json.loads((target / "package.json").read_text(encoding="utf-8"))
            a["node_start"] = ((pkg.get("scripts") or {}).get("start") or "")
        except Exception:
            a["node_start"] = ""
    if "Cargo.toml" in top:
        stacks.append("rust")
    if "go.mod" in top:
        stacks.append("go")
    if "Dockerfile" in top or "docker-compose.yml" in top or "compose.yaml" in top:
        stacks.append("docker")
    if ".gitmodules" in top:
        a["submodules"] = True
    for readme in ("README.md", "readme.md", "README.rst", "README.txt"):
        if readme in top:
            try:
                for line in (target / readme).read_text(
                        encoding="utf-8", errors="replace").splitlines():
                    if line.startswith("# "):
                        a["readme_title"] = line[2:].strip()[:80]
                        break
            except Exception:
                pass
            break
    a["top_files"] = sorted(top)[:40]
    return a


def _save_analysis(target: Path, a: dict) -> None:
    try:
        (target / ANALYSIS_NAME).write_text(
            json.dumps(a, indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def _load_analysis(target: Path) -> dict | None:
    try:
        data = json.loads((target / ANALYSIS_NAME).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _venv_python(target: Path) -> Path:
    if sys.platform.startswith("win"):
        return target / ".venv" / "Scripts" / "python.exe"
    return target / ".venv" / "bin" / "python"


def _create_venv(target: Path, log) -> Path:
    vp = _venv_python(target)
    if vp.exists():
        return vp
    cands: list[list[str]] = []
    if sys.platform.startswith("win") and shutil.which("py"):
        cands += [["py", "-3.12"], ["py", "-3.11"], ["py", "-3.13"]]
    cands.append([sys.executable])
    last = ""
    for c in cands:
        log(f"[repo_setup] criando venv com {' '.join(c)}")
        try:
            rc, out = _run_cmd(c + ["-m", "venv", str(target / ".venv")], None, 300)
        except Exception as e:
            last = str(e)
            continue
        if rc == 0 and vp.exists():
            return vp
        last = _tail(out, 300)
    raise RuntimeError(f"não consegui criar o venv: {last}")


def _setup_plan_lines(a: dict) -> list[str]:
    lines = []
    if "python" in a.get("stacks", []):
        lines.append("• Python: criar .venv e instalar dependências (requirements/pyproject)")
    if "node" in a.get("stacks", []):
        lines.append(f"• Node: {a.get('node_manager', 'npm')} install")
    if "docker" in a.get("stacks", []):
        lines.append("• Docker: docker compose up --build (sugerido, não executado automaticamente)")
    if "rust" in a.get("stacks", []):
        lines.append("• Rust: cargo build (executar manualmente se tiver o toolchain)")
    if "go" in a.get("stacks", []):
        lines.append("• Go: go build ./... (executar manualmente se tiver o toolchain)")
    if a.get("submodules"):
        lines.append("• Aviso: o repo tem submódulos — pode precisar de `git submodule update --init`")
    return lines or ["• Nenhuma stack conhecida — nada para instalar automaticamente"]


def _do_setup(target: Path, log) -> str:
    """Install step. Runs ONLY inside core.confirm's worker after the user
    pressed CONFIRM (or in tests calling it directly)."""
    steps: list[str] = []
    try:
        a = _analyse(target)
        if "python" in a["stacks"]:
            vp = _create_venv(target, log)
            steps.append("venv criado")
            top = set(a.get("top_files", []))
            if "requirements.txt" in top:
                log("[repo_setup] pip install -r requirements.txt …")
                rc, out = _run_cmd([str(vp), "-m", "pip", "install", "-r",
                                    str(target / "requirements.txt")], target, 1800)
                if rc != 0:
                    raise RuntimeError(f"pip install falhou: {_tail(out, 500)}")
                steps.append("dependências Python instaladas (requirements.txt)")
            elif top & {"pyproject.toml", "setup.py"}:
                log("[repo_setup] pip install -e . …")
                rc, out = _run_cmd([str(vp), "-m", "pip", "install", "-e", "."],
                                   target, 1800)
                if rc != 0:
                    raise RuntimeError(f"pip install -e . falhou: {_tail(out, 500)}")
                steps.append("projeto instalado em modo editável (pyproject/setup.py)")
            else:
                steps.append("sem arquivo de dependências — venv criado, nada para instalar")
        if "node" in a["stacks"]:
            mgr = a.get("node_manager", "npm")
            if shutil.which(mgr):
                log(f"[repo_setup] {mgr} install …")
                rc, out = _run_cmd([mgr, "install"], target, 1800)
                if rc != 0:
                    raise RuntimeError(f"{mgr} install falhou: {_tail(out, 500)}")
                steps.append(f"dependências Node instaladas ({mgr})")
            else:
                steps.append(f"Node não encontrado nesta máquina — rode `{mgr} install` manualmente")
        for extra in _setup_plan_lines(a):
            if extra.startswith(("• Rust", "• Go", "• Docker")):
                steps.append(extra[2:])
        a["setup_steps"] = steps
        a["setup_at"] = datetime.now(timezone.utc).isoformat()
        _save_analysis(target, a)
        run_hint = _suggested_run(a)
        (target / REPORT_NAME).write_text(
            "JARVIS setup report\n" + "\n".join(f"- {s}" for s in steps) +
            f"\n\nPara rodar: {run_hint}\n", encoding="utf-8")
        return outcome.done(_TOOL, folder=target.name, stacks=",".join(a["stacks"]) or "nenhuma",
                            note="; ".join(steps)[:280])
    except subprocess.TimeoutExpired:
        return outcome.failed(_TOOL, "a operação passou do tempo limite")
    except Exception as e:
        return outcome.failed(_TOOL, str(e)[:350])


def _suggested_run(a: dict) -> str:
    t = a.get("target", "")
    if "python" in a.get("stacks", []) and a.get("entrypoint"):
        vp = _venv_python(Path(t)) if t else Path(".venv999") / "python"
        return f'"{vp}" {a["entrypoint"]}'
    if "node" in a.get("stacks", []):
        return f"{a.get('node_manager', 'npm')} start"
    if "docker" in a.get("stacks", []):
        return "docker compose up --build"
    return "(nenhum entrypoint detectado — veja o README do projeto)"


def _do_run(target: Path, log) -> str:
    try:
        a = _analyse(target)
        if "python" in a["stacks"] and a.get("entrypoint"):
            vp = _venv_python(target)
            if not vp.exists():
                return outcome.failed(_TOOL, "venv não existe — rode 'setup' antes")
            subprocess.Popen([str(vp), a["entrypoint"]], cwd=str(target))
            return outcome.started(_TOOL, folder=target.name,
                                   command=f"{a['entrypoint']} (venv do projeto)")
        if "node" in a["stacks"]:
            mgr = a.get("node_manager", "npm")
            if not shutil.which(mgr):
                return outcome.failed(_TOOL, f"{mgr} não encontrado nesta máquina")
            subprocess.Popen([mgr, "start"], cwd=str(target))
            return outcome.started(_TOOL, folder=target.name, command=f"{mgr} start")
        return outcome.failed(_TOOL, "nenhum entrypoint executável detectado (main.py/app.py/run.py ou npm start)")
    except Exception as e:
        return outcome.failed(_TOOL, str(e)[:300])


def _prepare_worker(url: str, target: Path, branch: str, player) -> None:
    log = lambda m: _log(player, m)  # noqa: E731
    with _clone_lock:
        try:
            if _is_nonempty(target):
                _say(player, f"A pasta {target} já existe e não está vazia — não vou sobrescrevê-la. "
                             "Escolha outro nome de pasta.")
                return
            a = _clone_and_analyse_extract(url, target, branch, log)
            _save_analysis(target, a)
            plan = "; ".join(_setup_plan_lines(a))
            title = a.get("readme_title") or target.name
            _say(player, f"Projeto baixado em {target} ({title}). Stacks: "
                         f"{', '.join(a['stacks']) or 'nenhuma detectada'}. "
                         f"Plano: {plan}. Para instalar e configurar, diga "
                         f"'pode instalar e configurar {target.name}'.")
        except subprocess.TimeoutExpired:
            _say(player, f"O download de {url} passou do tempo limite e foi cancelado.")
        except Exception as e:
            _say(player, f"Não consegui baixar {url}: {str(e)[:300]}")


def run(parameters: dict, player=None, session_memory=None) -> str:
    try:
        params = parameters or {}
        action = (params.get("action") or "prepare").strip().lower()
        url = str(params.get("url") or "")
        folder = str(params.get("folder") or "")
        branch = str(params.get("branch") or "")

        if action in ("prepare", "clone", "download"):
            err = _url_error(url)
            if err:
                return outcome.failed(_TOOL, err)
            target, err2 = _target_path(url, folder)
            if err2:
                return outcome.failed(_TOOL, err2)
            if _is_nonempty(target):
                return outcome.failed(_TOOL, f"folder already exists and is not empty: {target}")
            threading.Thread(target=_prepare_worker, args=(url, target, branch, player),
                             name="jarvis-repo-prepare", daemon=True).start()
            return outcome.started(_TOOL, folder=target.name,
                                   note="clonando em segundo plano; aviso quando terminar")

        target, err2 = _target_path(url, folder) if (url or folder) else (None, "specify a folder (or url) of the downloaded project")
        if err2 or target is None:
            return outcome.failed(_TOOL, err2 or "missing folder")

        if action == "status":
            a = _load_analysis(target)
            if a is None:
                return outcome.failed(_TOOL, f"nenhuma análise encontrada em {target} — rode 'prepare' antes")
            return outcome.done(_TOOL, folder=target.name,
                                stacks=",".join(a.get("stacks", [])) or "nenhuma",
                                entrypoint=a.get("entrypoint", "-"),
                                setup="feito" if a.get("setup_at") else "pendente")

        if action in ("setup", "install", "configure"):
            a = _load_analysis(target)
            if a is None and not target.exists():
                return outcome.ask(_TOOL, f"nada baixado em {target} — rode 'prepare' com a URL do repo antes")
            if a is None:
                a = _analyse(target, url)
                _save_analysis(target, a)
            from core import confirm
            detail = (f"Projeto: {target}\n"
                      f"Stacks: {', '.join(a.get('stacks', [])) or 'nenhuma'}\n"
                      + "\n".join(_setup_plan_lines(a)))
            return confirm.request(
                _TOOL, f"Instalar e configurar {target.name}?",
                detail,
                lambda: _do_setup(target, lambda m: _log(player, m)),
                report=lambda res: _say(player, res))

        if action == "run":
            if not target.exists():
                return outcome.failed(_TOOL, f"folder not found: {target}")
            from core import confirm
            return confirm.request(
                _TOOL, f"Executar o projeto {target.name}?",
                f"Pasta: {target}\nComando sugerido: {_suggested_run(_analyse(target, url))}",
                lambda: _do_run(target, lambda m: _log(player, m)),
                report=lambda res: _say(player, res))

        return outcome.failed(_TOOL, f"unknown action: {action}")
    except Exception as e:
        return outcome.failed(_TOOL, str(e)[:300])
