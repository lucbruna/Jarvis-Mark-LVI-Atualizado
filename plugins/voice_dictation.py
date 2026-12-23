"""
plugins/voice_dictation.py - Write into any program by speaking.

Start continuous dictation, capture one sentence, or paste dictated text into
the focused window. Spoken punctuation works in Portuguese, English and
Spanish ('ponto', 'vírgula', 'nova linha', 'period', 'comma', 'new line').
Uses local faster-whisper so nothing is sent to a cloud STT service.
"""
from __future__ import annotations

from core import dictation, outcome
from memory.config_manager import get_plugin_config

PLUGIN = {
    "name": "voice_dictation",
    "description": (
        "Write text into the focused program by voice. Start/stop continuous "
        "dictation, dictate a single sentence, or paste text. Understands "
        "spoken punctuation in Portuguese, English and Spanish ('ponto', "
        "'vírgula', 'nova linha', 'period', 'comma'). Local Whisper STT. "
        "Use for 'write by voice', 'dictate this', 'start dictation', "
        "'stop dictation', 'type what I say'."
    ),
    "brief": "Voice-to-text dictation into any app, with spoken punctuation.",
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "start | stop | once | status | paste | punctuation",
                "enum": ["start", "stop", "once", "status", "paste", "punctuation"],
            },
            "text": {"type": "STRING", "description": "Text for paste or punctuation actions."},
            "language": {"type": "STRING", "description": "Optional Whisper language code, e.g. pt, en, es, auto."},
        },
        "required": ["action"],
    },
}

PLUGIN_SETTINGS = {
    "namespace": "voice_dictation",
    "title": "Voice Dictation",
    "fields": [
        {"key": "language", "label": "Language (pt, en, es, auto)", "type": "text", "default": "auto"},
        {"key": "model_size", "label": "Whisper model (tiny, base, small)", "type": "text", "default": "base"},
        {"key": "silence_ms", "label": "End-of-phrase silence in ms", "type": "number", "default": 750},
        {"key": "auto_type", "label": "Type into focused window automatically", "type": "bool", "default": True},
    ],
}

_engine: dictation.DictationEngine | None = None


def _cfg() -> dict:
    cfg = get_plugin_config("voice_dictation") or {}
    out = {"language": "auto", "model_size": "base", "silence_ms": 750, "auto_type": True}
    for k, v in cfg.items():
        if k in out:
            out[k] = v
    try:
        out["silence_ms"] = max(250, min(3000, int(str(out["silence_ms"]).strip())))
    except Exception:
        out["silence_ms"] = 750
    if isinstance(out["auto_type"], str):
        out["auto_type"] = out["auto_type"].strip().lower() in ("1", "true", "yes", "on")
    return out


def _make_engine(cfg: dict) -> dictation.DictationEngine:
    lang = cfg["language"] if cfg["language"] != "auto" else None
    return dictation.DictationEngine(
        on_text=lambda text: dictation.type_text(text) if cfg["auto_type"] else None,
        language=lang, model_size=str(cfg["model_size"]), silence_ms=cfg["silence_ms"])


def run(parameters: dict, player=None, session_memory=None) -> str:
    global _engine
    cfg = _cfg()
    action = str(parameters.get("action", "once")).strip().lower()
    lang = parameters.get("language") or cfg["language"]
    if lang == "auto":
        lang = None

    if action == "status":
        eng = _engine
        return outcome.done("voice_dictation", running=bool(eng and eng.running),
                            phrases=len(eng.history) if eng else 0,
                            error=eng.error if eng else "")

    if action == "stop":
        if _engine is None:
            return outcome.done("voice_dictation", running=False)
        msg = _engine.stop()
        return outcome.done("voice_dictation", running=False, message=msg)

    if action == "paste":
        text = str(parameters.get("text", ""))
        ok = dictation.type_text(text)
        return outcome.done("voice_dictation", typed=True, verified=ok) if ok \
            else outcome.failed("voice_dictation", "Could not type into the focused window")

    if action == "punctuation":
        raw = str(parameters.get("text", ""))
        return outcome.done("voice_dictation", original=raw,
                            cleaned=dictation.apply_spoken_punctuation(raw))

    if action == "start":
        if _engine is not None and _engine.running:
            return outcome.done("voice_dictation", running=True, note="already running")
        _engine = _make_engine(cfg)
        if lang:
            _engine.language = lang
        ok, msg = _engine.start()
        return outcome.done("voice_dictation", running=ok, message=msg) if ok \
            else outcome.failed("voice_dictation", msg)

    if action == "once":
        eng = dictation.DictationEngine(language=lang, model_size=str(cfg["model_size"]),
                                        silence_ms=cfg["silence_ms"])
        try:
            text = eng.transcribe_once()
        except Exception as e:
            return outcome.failed("voice_dictation", str(e))
        if not text:
            return outcome.failed("voice_dictation", "Nothing was heard.")
        typed = dictation.type_text(text) if cfg["auto_type"] else False
        return outcome.done("voice_dictation", text=text, typed=typed)

    return outcome.failed("voice_dictation", f"Unknown action '{action}'.")
