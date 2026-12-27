"""core/risk.py — the one table that decides what always asks, and where.

Two columns, one question each:

    PC      only what cannot be taken back is asked. Everything else runs at
            once, with an entry on the undo stack when it can be undone. An
            assistant that asks before every click is one nobody uses.
    PHONE   every step that touches the computer is asked, and a phone turn may
            chain at most MAX_PHONE_CHAIN of them, so a lost phone or a scripted
            message cannot walk the user through ten confirmations.

Levels:
    IRREVERSIBLE  cannot be undone (power, deletion, payment, sending a message,
                  switching off the link JARVIS is talking over). Always asked —
                  even in unrestricted mode.
    SENSITIVE     can be undone, but hurts (closing every app, running code).
                  Asked at the computer only if it is a doorway to the first
                  level; always asked from the phone.
    SAFE          not in this table. Runs immediately.

The keys are the confirmation key a caller passes to core/confirm.request(), or
a tool name. `classify()` accepts either, plus a little text, so a caller that
only has a title still lands in the right row.
"""
from __future__ import annotations

import threading

PC = "pc"
PHONE = "phone"

SAFE = 0
SENSITIVE = 2
IRREVERSIBLE = 3

# How many risky steps one phone turn may chain before the third is refused.
MAX_PHONE_CHAIN = 2

# key -> level, asked at the computer, asked from the phone, what it does.
TABLE: dict[str, dict] = {
    # ── cannot be taken back ────────────────────────────────────────────────
    "shutdown":        {"level": IRREVERSIBLE, "pc": True,  "phone": True,
                        "what": "shut the computer down"},
    "restart":         {"level": IRREVERSIBLE, "pc": True,  "phone": True,
                        "what": "restart the computer"},
    "toggle_wifi":     {"level": IRREVERSIBLE, "pc": True,  "phone": True,
                        "what": "switch WiFi off or on"},
    "delete_files":    {"level": IRREVERSIBLE, "pc": True,  "phone": True,
                        "what": "delete files"},
    "delete":          {"level": IRREVERSIBLE, "pc": True,  "phone": True,
                        "what": "delete something"},
    "send_message":    {"level": IRREVERSIBLE, "pc": True,  "phone": True,
                        "what": "send a message"},
    "send_email":      {"level": IRREVERSIBLE, "pc": True,  "phone": True,
                        "what": "send an email"},
    "payment":         {"level": IRREVERSIBLE, "pc": True,  "phone": True,
                        "what": "pay or transfer money"},
    "force_push":      {"level": IRREVERSIBLE, "pc": True,  "phone": True,
                        "what": "overwrite commits on a remote"},
    # ── can be undone, but hurts ───────────────────────────────────────────
    "close_others":    {"level": SENSITIVE,    "pc": False, "phone": True,
                        "what": "close every other app"},
    "supreme_python":  {"level": SENSITIVE,    "pc": False, "phone": True,
                        "what": "run Python chosen by a model"},
    "command_runner":  {"level": SENSITIVE,    "pc": False, "phone": True,
                        "what": "run a shell command"},
    "download_install":{"level": SENSITIVE,    "pc": False, "phone": True,
                        "what": "download and run an installer"},
}

# Words that put an unknown key into a row. Checked in order, first match wins.
_KEYWORDS: tuple[tuple[int, tuple[str, ...]], ...] = (
    (IRREVERSIBLE, ("shutdown", "power off", "desligar", "restart", "reiniciar",
                    "delete", "apagar", "excluir", "format", "wipe", "payment",
                    "pagar", "transfer", "send", "enviar", "post", "publish",
                    "publicar", "wipe", "uninstall", "desinstalar")),
    (SENSITIVE,    ("close all", "fechar tudo", "run code", "executar código",
                    "shell", "install", "instalar", "kill")),
)

_decided: dict[str, dict] = {}     # classify() cache: text -> row


def _normalise(value) -> str:
    text = str(value or "").strip().lower()
    return text.replace(" ", "_").replace("-", "_")


def level_of(key) -> int:
    """Level of this confirmation key or tool name. SAFE when unknown."""
    row = TABLE.get(_normalise(key))
    return row["level"] if row else SAFE


def describe(key) -> str:
    row = TABLE.get(_normalise(key))
    return row["what"] if row else ""


def always_asks(key) -> bool:
    """True for IRREVERSIBLE rows: asked even in unrestricted mode."""
    return level_of(key) >= IRREVERSIBLE


def needs_gate(key, origin: str = PC) -> bool:
    """Should this step be asked, at this place?

    Unknown keys are SAFE: this table only ever adds a question, it never takes
    the decision away from a tool that already asks for one.
    """
    name = _normalise(key)
    row = TABLE.get(name)
    if row is None:
        row = classify(name)
    if not row:
        return False
    if str(origin or PC).lower() == PHONE:
        return bool(row["phone"])
    return bool(row["pc"])


def classify(text) -> dict:
    """The table row for a key, a tool name, or a sentence. {} when nothing fits."""
    name = _normalise(text)
    row = TABLE.get(name)
    if row is not None:
        return row
    if name in _decided:
        return _decided[name]
    found: dict = {}
    for level, words in _KEYWORDS:
        if any(word in name.replace("_", " ") for word in words):
            found = {"level": level, "pc": level >= IRREVERSIBLE,
                     "phone": True, "what": name.replace("_", " ")}
            break
    if len(_decided) < 512:            # a cache, not a leak
        _decided[name] = found
    return found


# ── phone chain ─────────────────────────────────────────────────────────────
# Counted per turn. A turn that never touches this module cannot chain at all,
# which is the safe default: only a caller that knows it is serving a phone turn
# calls note_step().

_chain: dict[str, int] = {}
_chain_lock = threading.Lock()


def begin_turn(origin: str = PHONE) -> None:
    """A new turn from this place: the chain starts again."""
    with _chain_lock:
        _chain[_normalise(origin) or PHONE] = 0


def note_step(origin: str = PHONE) -> bool:
    """Count one risky step. False when this turn is already at the limit."""
    key = _normalise(origin) or PHONE
    with _chain_lock:
        used = _chain.get(key, 0)
        if used >= MAX_PHONE_CHAIN:
            return False
        _chain[key] = used + 1
        return True


def chain_count(origin: str = PHONE) -> int:
    with _chain_lock:
        return _chain.get(_normalise(origin) or PHONE, 0)
