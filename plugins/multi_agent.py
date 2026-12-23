"""JARVIS plugin - orquestração de agentes especializados."""
from __future__ import annotations

from core import gemini, multi_agent, outcome


PLUGIN = {
    "name": "multi_agent",
    "description": ("Divide uma tarefa complexa entre agentes especializados "
                    "(pesquisa, código, arquivos, automação, análise, visão, voz, "
                    "planejamento), executa em paralelo com contexto controlado e "
                    "guarda histórico. Ações: run | history | roles."),
    "brief": "Agentes especializados em paralelo, com histórico e confirmação.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "description": "run|history|roles (default run)"},
            "task": {"type": "STRING", "description": "Tarefa de alto nível (run)."},
            "roles": {"type": "STRING", "description": "Papéis separados por vírgula (opcional)."},
            "max_agents": {"type": "INTEGER", "description": "Máximo de agentes paralelos (default 4)."},
            "limit": {"type": "INTEGER", "description": "Quantas execuções mostrar (history, default 5)."},
            "context": {"type": "STRING", "description": "JSON com contexto compartilhado (opcional)."},
        },
        "required": [],
    },
    "tier": "extra",
}


def _worker(role: str, instruction: str, context: dict) -> str:
    persona = multi_agent.ROLES.get(role, {}).get("persona", "")
    prompt = f"[{persona}]\n\n{instruction}"
    if context:
        prompt += "\n\nContexto autorizado: " + ", ".join(
            f"{k}={str(v)[:300]}" for k, v in context.items())
    try:
        resp = gemini.call(prompt, tier=gemini.SMART, timeout_ms=30000)
        return getattr(resp, "text", "sem resposta") if resp else "sem resposta"
    except Exception as e:
        # Não repassa a mensagem crua: pode conter chave ou URL do provedor.
        raise RuntimeError(f"falha no agente {role}: {type(e).__name__}") from None


def _confirm(text: str) -> bool:
    """Ações sensíveis só prosseguem com autorização explícita.

    O portão de confirmação do HUD é assíncrono; como o agente roda em thread,
    a política segura é bloquear e devolver o pedido ao usuário em vez de
    executar sem consentimento (ou burlar o portão)."""
    return False


def run(parameters: dict, player=None, session_memory=None) -> str:
    params = parameters or {}
    action = str(params.get("action") or "run").strip().lower()
    try:
        import json
        from memory.config_manager import get_unrestricted_mode
    except Exception:
        get_unrestricted_mode = lambda: False

    if action == "roles":
        roles = ", ".join(
            f"{name} ({', '.join(spec['tags'])})"
            for name, spec in multi_agent.ROLES.items())
        return outcome.done("multi_agent", note="agentes disponíveis", output=roles)

    if action == "history":
        orch = multi_agent.AgentOrchestrator(_worker)
        entries = orch.history(int(params.get("limit") or 5))
        if not entries:
            return outcome.done("multi_agent", note="nenhuma execução registrada")
        lines = [
            f"- {e['id']} [{e['status']}] {e['task'][:100]} "
            f"({len(e.get('tasks', []))} agentes)"
            for e in entries
        ]
        return outcome.done("multi_agent", note="histórico de agentes",
                            output="\n".join(lines))

    if action != "run":
        return outcome.failed("multi_agent", f"ação desconhecida: {action}")

    task = str(params.get("task") or "").strip()
    if not task:
        return outcome.failed("multi_agent", "informe a tarefa para os agentes")

    raw_roles = params.get("roles")
    if isinstance(raw_roles, str):
        roles = [r.strip().lower() for r in raw_roles.split(",") if r.strip()]
    elif isinstance(raw_roles, list):
        roles = [str(r).strip().lower() for r in raw_roles]
    else:
        roles = None
    if roles:
        invalid = [r for r in roles if r not in multi_agent.ROLES]
        if invalid:
            return outcome.failed("multi_agent",
                                  f"papéis inválidos: {', '.join(invalid)}")

    shared_context = {}
    raw_ctx = params.get("context")
    if isinstance(raw_ctx, dict):
        shared_context = raw_ctx
    elif isinstance(raw_ctx, str) and raw_ctx.strip():
        try:
            parsed = json.loads(raw_ctx)
            if isinstance(parsed, dict):
                shared_context = parsed
        except Exception:
            return outcome.failed("multi_agent", "contexto JSON inválido")

    max_agents = max(1, min(9, int(params.get("max_agents") or 4)))
    try:
        orch = multi_agent.AgentOrchestrator(
            _worker,
            max_workers=max_agents,
            confirm_sensitive=None if get_unrestricted_mode() else _confirm,
        )
        run = orch.run(task, roles=roles, shared_context=shared_context)
    except Exception as e:
        return outcome.failed("multi_agent", f"falha na orquestração: {type(e).__name__}")

    lines = [f"{t.role}: [{t.status}] {t.result[:260] or t.error or ''}"
             for t in run.tasks]
    summary = "\n".join(lines)
    if player:
        try:
            player.write_log(f"JARVIS agentes [{run.status}]: {summary[:400]}")
        except Exception:
            pass
    if run.status == "failed":
        return outcome.failed("multi_agent", note=summary[:500])
    return outcome.done("multi_agent", note=summary[:500],
                        run_id=run.id, status=run.status, results=run.to_dict())
