"""JARVIS plugin - verificação e aplicação de atualização incremental."""
from __future__ import annotations

from core import outcome, updater

PLUGIN = {
    "name": "updater",
    "description": (
        "Check and apply incremental updates for Mark LVI from GitHub: "
        "git fast-forward for source installs, bsdiff delta for the packaged exe. "
        "Use for 'verificar atualizações', 'atualizar o Jarvis', 'status da atualização'."
    ),
    "brief": "Checks and applies incremental Mark LVI updates from GitHub.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "status | check | apply",
                "enum": ["status", "check", "apply"],
            },
        },
        "required": [],
    },
    "tier": "extra",
}


def run(parameters: dict, player=None, session_memory=None) -> str:
    action = str((parameters or {}).get("action") or "check").strip().lower()
    try:
        if action == "status":
            st = updater.get_status()
            note = (f"Modo {st['mode']} · auto_apply={st['auto_apply']} · "
                    f"repo {st['repo']}")
            return outcome.done("updater", note=note, **st)

        if action == "apply":
            res = updater.apply_update()
            note = res.get("message", "")
            if player is not None:
                try:
                    player.write_log(f"JARVIS: {note}")
                except Exception:
                    pass
            if not res.get("ok"):
                return outcome.failed("updater", note)
            return outcome.done("updater", note=note, **res)

        info = updater.check_for_update()
        if info is None:
            return outcome.failed("updater", "Não foi possível consultar o GitHub (offline?).")
        if not info.get("available"):
            return outcome.done("updater", note="Já está na versão mais recente.", **info)
        kind = "patch incremental disponível" if info.get("delta_available") \
            else "atualização disponível"
        note = f"Nova versão disponível ({info['latest']}): {kind}."
        if player is not None:
            try:
                player.write_log(f"JARVIS: {note}")
            except Exception:
                pass
        return outcome.done("updater", note=note, **info)
    except Exception as e:
        return outcome.failed("updater", updater._safe_message(e))
