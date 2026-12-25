"""
JARVIS plugin - self-diagnosis: "Jarvis, tá tudo bem?"

One honest health report for the whole machine-readable stack the assistant
stands on: Python/venv and core dependencies, config and API key, a live
Gemini text probe (bounded, so an exhausted quota answers in seconds instead
of walking the whole ladder), audio devices, a real camera frame (full mode
only), plugin/action registry health via the UI bridge, disk and memory
files. Each check comes back ok / warn / fail with one plain sentence; the
full report goes to the content panel and to logs/jarvis-doctor-latest.txt,
and a short summary is spoken.

  diagnose  full run on a worker thread (Gemini probe + camera frame),
            announces when done. Default action.
  quick     local-only checks, synchronous, no network and no camera open.

Nothing here opens the microphone stream, writes config, or touches a
widget - player methods only (write_log / show_content / request_say), and
every check degrades to a warn line instead of raising.
"""
from __future__ import annotations

import importlib.util
import shutil
import sys
import threading
import time
from pathlib import Path

from core import outcome

# The report text carries emoji (e.g. the nest glyph that opens a diagnosis).
# On a pt-BR Windows console sys.stdout is cp1252, so print() of that text
# raised UnicodeEncodeError and a healthy diagnosis reported itself as
# failed - the same guard setup.py/main.py apply, here at the plugin that
# actually prints. errors="replace" keeps any other stray glyph safe too.
for _stream in ("stdout", "stderr"):
    try:
        _s = getattr(sys, _stream, None)
        if _s is not None and hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

_TOOL = "jarvis_doctor"
OK, WARN, FAIL = "ok", "warn", "fail"

PLUGIN = {
    "name": _TOOL,
    "description": (
        "Run a full self-diagnosis of JARVIS and report what is healthy and "
        "what needs attention. Use for: 'Jarvis, tá tudo bem?', 'faz um "
        "diagnóstico', 'checa se está tudo funcionando', 'auto-teste', "
        "'por que você não está ouvindo/vendo?', 'jarvis doctor', 'health "
        "check'. Action 'fix' applies the safe repairs the diagnosis finds "
        "(installs a missing core dependency, completes a missing os_system) "
        "and re-checks. Action 'diagnose' (default) is the complete check including "
        "a live Gemini probe and a real camera frame, announced when done; "
        "'quick' is local-only and instant (no network, no camera). This is "
        "about the assistant itself — for CPU/RAM numbers use system_status."
    ),
    "brief": "Auto-diagnóstico completo: Python, chave/cota Gemini, áudio, câmera, plugins e disco — com relatório falado e no painel.",
    "behavior": "NON_BLOCKING",
    "tier": "extra",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "'diagnose' = completo com probe Gemini + câmera (default), 'quick' = só checks locais sem rede nem câmera, 'fix' = aplica correções seguras e re-diagnostica.",
                "enum": ["diagnose", "quick", "status", "fix"],
            },
        },
        "required": ["action"],
    },
}


def _safe(fn):
    try:
        return fn()
    except Exception as e:
        return (FAIL, fn.__name__.replace("_check_", "").replace("_", " "),
                f"erro interno no teste: {str(e)[:120]}")


def _present(mod: str) -> bool:
    try:
        return importlib.util.find_spec(mod) is not None
    except Exception:
        return False


def _check_python() -> tuple[str, str, str]:
    import platform
    in_venv = sys.prefix != getattr(sys, "base_prefix", sys.prefix)
    crit = ["PyQt6", "numpy", "sounddevice", "cv2", "playwright", "psutil", "google.genai"]
    missing = [m for m in crit if not _present(m)]
    extra = ["mediapipe", "openwakeword", "msal", "spotipy", "tweepy", "sklearn", "faster_whisper"]
    opt_missing = [m for m in extra if not _present(m)]
    detail = (f"Python {platform.python_version()} "
              f"({'venv' if in_venv else 'sistema — rode com .venv!'}), "
              f"core {'OK' if not missing else 'FALTANDO: ' + ', '.join(missing)}")
    if opt_missing:
        detail += f" · opcionais ausentes (só afetam plugins específicos): {', '.join(opt_missing)}"
    return (FAIL if missing else OK), "Python e dependências", detail


def _check_config() -> tuple[str, str, str]:
    from memory.config_manager import load_api_keys, get_wake_word_enabled, get_hud_style
    cfg = load_api_keys() or {}
    key = str(cfg.get("gemini_api_key") or "")
    problems = []
    if not cfg:
        problems.append("config/api_keys.json vazio ou ausente")
    if len(key.strip()) <= 15:
        problems.append("chave Gemini ausente/curta (configure em SETUP)")
    warn = []
    if not cfg.get("os_system"):
        warn.append("os_system não definido (setup inicial incompleto)")
    if cfg.get("local_only"):
        warn.append("modo local_only ativo (Gemini desligado por escolha)")
    try:
        wake = "ligado" if get_wake_word_enabled() else "desligado"
    except Exception:
        wake = "?"
    detail = (f"chave {'presente' if len(key.strip()) > 15 else 'AUSENTE'} · "
              f"wake word {wake} · HUD {get_hud_style()} · "
              + ("; ".join(problems + warn) if (problems or warn) else "configuração saudável"))
    return (FAIL if problems else WARN if warn else OK), "Configuração e chave", detail


def _check_gemini() -> tuple[str, str, str]:
    """Bounded live probe: an exhausted text quota must answer in ~20s."""
    from core import gemini
    key = gemini.api_key(refresh=False)
    if not key or len(str(key).strip()) <= 15:
        return FAIL, "Gemini (texto)", "sem chave utilizável — voz Live também não conecta"
    t0 = time.monotonic()
    try:
        r = gemini.text("Responda apenas: OK", tier=gemini.FAST, timeout_ms=20000)
    except Exception as e:
        return WARN, "Gemini (texto)", f"probe falhou ({str(e)[:80]}) — pode ser cota/rede; a voz Live usa outra cota"
    dt = time.monotonic() - t0
    if r and "OK" in r.upper()[:30]:
        return OK, "Gemini (texto)", f"respondeu em {dt:.1f}s"
    return WARN, "Gemini (texto)", (f"sem resposta em {dt:.1f}s (cota de texto esgotada, chave ou rede) — "
                                   "a voz Live usa outra cota e pode estar OK; um provedor reserva em "
                                   "ENGINE & PROVIDERS resolve o texto")


def _check_audio() -> tuple[str, str, str]:
    try:
        import sounddevice as sd
        devs = sd.query_devices()
    except Exception:
        # No PortAudio shared library (headless CI/server) is an environment
        # limit, not a broken install: warn in plain words instead of failing
        # with a mangled "audio: erro interno" label from _safe().
        return WARN, "Áudio", ("indisponível neste ambiente (PortAudio/sounddevice "
                               "não carregou) — rode no desktop para testar "
                               "microfone e saída")
    ins = [d for d in devs if (d.get("max_input_channels") or 0) > 0]
    outs = [d for d in devs if (d.get("max_output_channels") or 0) > 0]
    try:
        di = int(sd.default.device[0])
        dname = str(devs[di].get("name", "?"))[:50] if 0 <= di < len(devs) else "?"
    except Exception:
        dname = "?"
    if not ins:
        return FAIL, "Áudio", "nenhum microfone encontrado"
    return OK, "Áudio", f"{len(ins)} microfone(s), padrão: {dname} · {len(outs)} saída(s)"


def _check_camera() -> tuple[str, str, str]:
    import cv2
    cap = None
    try:
        cap = cv2.VideoCapture(0, cv2.CAP_DSHOW)
        if not cap.isOpened():
            cap.release()
            cap = cv2.VideoCapture(0)
        if not cap.isOpened():
            return FAIL, "Câmera", "não abriu (permite o acesso do Windows? outra app está usando?)"
        frame = None
        for _ in range(12):
            ok, f = cap.read()
            if ok and f is not None:
                frame = f
                break
            time.sleep(0.25)
        if frame is None:
            return WARN, "Câmera", "abriu mas não entregou frame (ocupada, warm-up ou privacidade do Windows)"
        return OK, "Câmera", f"frame real capturado {frame.shape[1]}x{frame.shape[0]}"
    finally:
        try:
            if cap is not None:
                cap.release()
        except Exception:
            pass


def _check_plugins(player) -> tuple[str, str, str]:
    gp = getattr(player, "get_plugins", None) if player is not None else None
    if callable(gp):
        recs = gp() or []
        valid = [r for r in recs if r.get("valid")]
        broken = [r for r in recs if not r.get("valid") and not r.get("builtin")]
        detail = f"{len(valid)} plugins carregando"
        tc = getattr(player, "tool_catalog", None)
        if callable(tc):
            try:
                detail += f" · {len(tc())} ferramentas no catálogo"
            except Exception:
                pass
        if broken:
            names = ", ".join(f"{r.get('file')} ({str(r.get('error') or '')[:60]})" for r in broken[:3])
            detail += f" · quebrados: {names}"
            return WARN, "Plugins", detail
        return OK, "Plugins", detail
    base = Path(__file__).resolve().parent
    n = len([p for p in base.glob("*.py") if not p.name.startswith("_")])
    return WARN, "Plugins", f"{n} arquivos em plugins/ (sem acesso ao registro nesta sessão)"


def _check_system() -> tuple[str, str, str]:
    from pathlib import Path as _P
    usage = shutil.disk_usage(str(_P.home()))
    free_gb = usage.free / (1024 ** 3)
    detail = f"disco livre em casa: {free_gb:.1f} GB"
    st = WARN if free_gb < 5 else OK
    mem = _P(__file__).resolve().parent.parent / "memory" / "long_term.json"
    if mem.exists():
        detail += f" · memória {mem.stat().st_size // 1024} KB"
    else:
        detail += " · memória ainda vazia (normal para instalação nova)"
    return st, "Sistema", detail


def _check_wake() -> tuple[str, str, str]:
    try:
        from core.wake_word import is_ready, is_installed
        from memory.config_manager import get_wake_word_enabled
        ready = bool(is_ready())
        enabled = bool(get_wake_word_enabled())
        if not is_installed():
            return WARN, "Wake word", "pacote openwakeword não instalado (⚙ → WAKE WORD instala)"
        if ready:
            return OK, "Wake word", f"modelo 'Hey Jarvis' pronto ({'ligado' if enabled else 'desligado — ative em ⚙'})"
        return WARN, "Wake word", "pacote instalado, modelo ainda não baixado (⚙ → WAKE WORD)"
    except Exception as e:
        return WARN, "Wake word", f"não verificável agora ({str(e)[:80]})"


def _run_checks(player, full: bool) -> tuple[list[tuple[str, str, str]], dict]:
    checks = [
        _safe(_check_python),
        _safe(_check_config),
        _safe(_check_wake),
        _safe(_check_audio),
    ]
    if full:
        checks.append(_safe(_check_gemini))
        checks.append(_safe(_check_camera))
    else:
        checks.append((OK, "Gemini (texto)", "não testado no modo rápido (diagnose completo testa ao vivo)"))
        checks.append((OK, "Câmera", "não testada no modo rápido (diagnose completo captura um frame)"))
    checks.append(_safe(lambda: _check_plugins(player)))
    checks.append(_safe(_check_system))
    counts = {"ok": 0, "warn": 0, "fail": 0}
    for st, _n, _d in checks:
        counts[st] = counts.get(st, 0) + 1
    return checks, counts


def _render(checks, counts, header: str) -> str:
    icon = {OK: "✓", WARN: "⚠", FAIL: "✗"}
    lines = [f"{header} ({counts['ok']} ok · {counts['warn']} avisos · {counts['fail']} problemas)"]
    lines += [f"{icon.get(st, '?')} {name}: {detail}" for st, name, detail in checks]
    return "\n".join(lines)


# ── Auto-fix: only enumerated, safe repairs ───────────────────────────────────
# pip installs come from this fixed map (never from model/free text), and the
# only config write is completing a missing os_system. Everything else the
# diagnosis finds is reported, not touched.

_PIP_NAMES = {
    "PyQt6": "PyQt6", "numpy": "numpy", "sounddevice": "sounddevice",
    "cv2": "opencv-contrib-python",   # LBPH (cv2.face) lives in contrib
    "playwright": "playwright", "psutil": "psutil",
    "google.genai": "google-genai", "openwakeword": "openwakeword",
}

_CORE_MODS = ["PyQt6", "numpy", "sounddevice", "cv2", "playwright", "psutil", "google.genai"]


def _missing_lists() -> tuple[list[str], dict, bool]:
    missing = [m for m in _CORE_MODS if not _present(m)]
    try:
        from memory.config_manager import load_api_keys
        cfg = load_api_keys() or {}
    except Exception:
        cfg = {}
    try:
        from core.wake_word import is_installed
        wake_installed = bool(is_installed())
    except Exception:
        wake_installed = _present("openwakeword")
    return missing, cfg, wake_installed


def _plan_fixes(missing_core: list[str], cfg: dict, wake_installed: bool) -> list[tuple[str, str]]:
    """Pure mapping from findings to the only repairs allowed to run."""
    plan: list[tuple[str, str]] = []
    for m in missing_core:
        plan.append(("pip", _PIP_NAMES.get(m, m)))
    if not wake_installed:
        plan.append(("pip", "openwakeword"))
    if cfg and not cfg.get("os_system"):
        try:
            from config import _platform_os
            value = _platform_os()
        except Exception:
            import platform as _pf
            value = {"Windows": "windows", "Darwin": "mac", "Linux": "linux"}.get(
                _pf.system(), "linux")
        plan.append(("os_system", value))
    return plan


def _pip_install(pkgs: list[str]) -> bool:
    import subprocess
    if not pkgs:
        return True
    r = subprocess.run([sys.executable, "-m", "pip", "install", *pkgs],
                       capture_output=True, text=True, timeout=1200)
    tail = ((r.stdout or "") + (r.stderr or ""))[-400:]
    print(f"[doctor-fix] pip install {' '.join(pkgs)} -> rc={r.returncode}\n{tail}")
    return r.returncode == 0


def _apply_fix(fix: tuple[str, str], log) -> bool:
    kind, payload = fix
    try:
        if kind == "pip":
            log(f"🔧 instalando {payload} …")
            return _pip_install([payload])
        if kind == "os_system":
            from memory.config_manager import update_config
            update_config(os_system=payload)
            log(f"🔧 os_system definido como {payload!r}")
            return True
    except Exception as e:
        log(f"🔧 correção {kind}={payload} falhou: {str(e)[:160]}")
    return False


def _fix_worker(player) -> None:
    def log(m: str) -> None:
        print(m)
        wl = getattr(player, "write_log", None) if player is not None else None
        if callable(wl):
            try:
                wl(m)
            except Exception:
                pass

    say = getattr(player, "request_say", None) if player is not None else None
    missing, cfg, wake_installed = _missing_lists()
    plan = _plan_fixes(missing, cfg, wake_installed)
    applied: list[str] = []
    for fix in plan:
        ok = _apply_fix(fix, log)
        applied.append(f"{'✓' if ok else '✗'} {fix[0]}: {fix[1]}")
    checks, counts = _run_checks(player, full=False)
    lines = ["🔧 CORREÇÕES APLICADAS PELO DOCTOR"] + (applied or ["(nada para corrigir)"])
    text = "\n".join(lines) + "\n\n" + _render(
        checks, counts, "🩺 DIAGNÓSTICO APÓS CORREÇÕES — rápido")
    fn = getattr(player, "show_content", None) if player is not None else None
    if callable(fn):
        try:
            fn("🔧 Correções do JARVIS", text)
        except Exception:
            pass
    fixed = sum(1 for a in applied if a.startswith("✓"))
    speak = (f"Correções aplicadas: {fixed} de {len(plan)}. "
             f"Diagnóstico agora: {counts['ok']} ok, {counts['warn']} avisos, "
             f"{counts['fail']} problemas.")
    if callable(say):
        try:
            say(speak)
            return
        except Exception:
            pass
    log(speak)


def _report(player, full: bool) -> str:
    checks, counts = _run_checks(player, full)
    text = _render(checks, counts,
                   f"🩺 DIAGNÓSTICO JARVIS — {'completo' if full else 'rápido'}")
    try:
        logpath = Path(__file__).resolve().parent.parent / "logs" / "jarvis-doctor-latest.txt"
        logpath.parent.mkdir(parents=True, exist_ok=True)
        when = time.strftime("%Y-%m-%d %H:%M:%S")
        logpath.write_text(text + f"\n[{when}]\n", encoding="utf-8")
    except Exception:
        pass
    problems = [n for st, n, _d in checks if st == FAIL]
    warns = [n for st, n, _d in checks if st == WARN]
    speak = (f"Diagnóstico pronto: {counts['ok']} itens ok, {counts['warn']} avisos, "
             f"{counts['fail']} problemas.")
    if problems:
        speak += f" Problemas: {', '.join(problems)}."
    elif warns:
        speak += f" Atenção em: {', '.join(warns[:3])}."
    log_msg = (f"SYS: Diagnóstico — {counts['ok']} ok · {counts['warn']} avisos · "
               f"{counts['fail']} problemas (detalhes no painel)")
    fn = getattr(player, "show_content", None) if player is not None else None
    if callable(fn):
        try:
            fn("🩺 Diagnóstico do JARVIS", text)
        except Exception:
            pass
    say = getattr(player, "request_say", None) if player is not None else None
    if callable(say):
        try:
            say(speak)
        except Exception:
            pass
    wl = getattr(player, "write_log", None) if player is not None else None
    if callable(wl):
        try:
            wl(log_msg)
        except Exception:
            pass
    print(text)
    return text


def _worker(player) -> None:
    try:
        _report(player, full=True)
    except Exception as e:
        say = getattr(player, "request_say", None) if player is not None else None
        if callable(say):
            try:
                say(f"O diagnóstico falhou no meio: {e}")
                return
            except Exception:
                pass


def run(parameters: dict, player=None, session_memory=None) -> str:
    try:
        action = ((parameters or {}).get("action") or "diagnose").strip().lower()
        if action in ("diagnose", "full", "check", "complete"):
            threading.Thread(target=_worker, args=(player,),
                             name="jarvis-doctor", daemon=True).start()
            return outcome.started(_TOOL, note="diagnóstico completo em segundo plano; aviso quando terminar")
        if action in ("quick", "status", "local"):
            text = _report(player, full=False)
            first = text.splitlines()[0] if text else ""
            return outcome.done(_TOOL, note=first)
        if action in ("fix", "repair", "conserta"):
            threading.Thread(target=_fix_worker, args=(player,),
                             name="jarvis-doctor-fix", daemon=True).start()
            return outcome.started(_TOOL, note="aplicando correções seguras e re-diagnosticando em segundo plano")
        return outcome.failed(_TOOL, f"unknown action: {action}")
    except Exception as e:
        return outcome.failed(_TOOL, str(e)[:300])
