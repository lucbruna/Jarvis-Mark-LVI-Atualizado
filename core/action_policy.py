"""Central, explicit confirmation policy for high-impact plugin operations.

Only operations listed here are intercepted. Reversible everyday actions keep
their existing undo-first behavior; plugins with their own gate remain unchanged.
"""
from __future__ import annotations

from core import confirm


def request_plugin_confirmation(name: str, parameters: dict, run) -> str | None:
    """Return a pending/blocked message for protected plugin operations.

    The callback is the actual already-validated plugin invocation. No model
    supplied boolean or token can approve it.
    """
    params = dict(parameters or {})
    title = detail = key = ""
    if name == "package_install":
        package = str(params.get("package") or "").strip()
        if not package:
            return None
        key = "plugin-package-install"
        title = f"Instalar programa: {package[:100]}"
        manager = str(params.get("manager") or "auto").strip().lower()
        detail = (
            f"O Jarvis vai solicitar a instalação do pacote '{package[:100]}' "
            f"usando o gerenciador '{manager[:20]}'. Isso altera os programas "
            "instalados neste computador."
        )
    elif name == "residential_vision" and str(params.get("action") or "").strip().lower() == "remove":
        camera_id = str(params.get("camera_id") or "").strip()
        if not camera_id:
            return None
        key = "plugin-camera-remove"
        title = "Remover câmera da segurança residencial"
        detail = (
            f"A câmera identificada como '{camera_id[:100]}' será removida "
            "da configuração do Jarvis. Isso não restaura automaticamente "
            "a configuração nem as credenciais."
        )
    else:
        return None

    if confirm.pending_title():
        return (
            "[CONFIRMATION_PENDING] Já existe outra confirmação aguardando "
            "resposta na interface. Peça ao usuário que resolva essa confirmação "
            "antes de iniciar outra operação."
        )
    return confirm.request(
        key=key,
        title=title,
        detail=detail,
        run=run,
        force=True,
    )
