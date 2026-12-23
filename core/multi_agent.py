"""core/multi_agent.py - Orquestração leve de agentes especializados.

Mantém a API antiga (``decompose`` e ``run_parallel``) e acrescenta um
orquestrador com papéis especializados, compartilhamento controlado de
contexto, confirmação de ações sensíveis, recuperação de falhas, monitoramento
de status e histórico persistido de forma atômica.

Nenhum modelo local pesado é carregado: cada agente chama o mesmo provedor de
linguagem configurado no app, com um persona curto e só as chaves de contexto
explicitamente liberadas para aquele papel.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

_BASE_DIR = Path(__file__).resolve().parent.parent
HISTORY_PATH = _BASE_DIR / "memory" / "agent_history.json"
_HISTORY_LOCK = threading.Lock()
_LAST_RUN: "AgentRun | None" = None


def last_run() -> "AgentRun | None":
    """Última execução concluída (somente leitura, para indicadores de status)."""
    return _LAST_RUN

# Persona curta, tags de capacidade e chaves de contexto liberadas para cada
# papel. Nenhuma chave de API ou segredo entra nessa lista.
ROLES: dict[str, dict] = {
    "coordinator": {
        "persona": "Coordena o plano geral, divide responsabilidades e sintetiza o resultado final.",
        "tags": ("planning", "coordination"),
        "context_keys": ("task", "goal", "language"),
        "sensitive": False,
    },
    "research": {
        "persona": "Pesquisa informações, fontes e fatos; relata apenas o que conseguiu verificar.",
        "tags": ("research", "web"),
        "context_keys": ("task", "goal", "language", "notes"),
        "sensitive": False,
    },
    "coding": {
        "persona": "Escreve e revisa código com foco em clareza, compatibilidade e testes.",
        "tags": ("coding", "review"),
        "context_keys": ("task", "goal", "language", "repo_path"),
        "sensitive": False,
    },
    "files": {
        "persona": "Organiza, localiza e resume arquivos e documentos.",
        "tags": ("files", "documents"),
        "context_keys": ("task", "goal", "language", "repo_path"),
        "sensitive": True,
    },
    "automation": {
        "persona": "Planeja rotinas e ações no sistema; nunca executa nada destrutivo sem confirmação.",
        "tags": ("automation", "windows"),
        "context_keys": ("task", "goal", "language", "notes"),
        "sensitive": True,
    },
    "analysis": {
        "persona": "Analisa dados, compara opções e aponta riscos e trade-offs.",
        "tags": ("analysis", "data"),
        "context_keys": ("task", "goal", "language", "notes"),
        "sensitive": False,
    },
    "vision": {
        "persona": "Interpreta imagens, telas e cenas quando uma imagem for fornecida.",
        "tags": ("vision", "images"),
        "context_keys": ("task", "goal", "language", "image_path"),
        "sensitive": False,
    },
    "voice": {
        "persona": "Redige respostas faladas naturais e concisas em português.",
        "tags": ("voice", "language"),
        "context_keys": ("task", "goal", "language"),
        "sensitive": False,
    },
    "planning": {
        "persona": "Detalha etapas, dependências e critérios de aceite para tarefas complexas.",
        "tags": ("planning", "strategy"),
        "context_keys": ("task", "goal", "language", "notes"),
        "sensitive": False,
    },
}

SPECIALIST_ROLES = tuple(r for r in ROLES if r != "coordinator")
SENSITIVE_MARKERS = ("apagar", "deletar", "remover", "excluir", "formatar",
                     "destrutiv", "shutdown", "apagar arquivo", "delete ", "rm -")


def decompose(task: str, n: int = 4) -> list[str]:
    """Ask Gemini to split a task into up to n independent sub-tasks."""
    try:
        from core import gemini
        prompt = (f"Break this task into up to {n} independent sub-tasks that can be "
                  f"executed in parallel. Return a JSON array of strings.\n\nTask: {task}")
        resp = gemini.call(prompt, tier=gemini.FAST, timeout_ms=20000)
        raw = getattr(resp, "text", "[]") if resp else "[]"
        m = re.search(r"\[.*\]", raw, re.DOTALL)
        if m:
            items = json.loads(m.group(0))
            if isinstance(items, list):
                parsed = [str(x).strip() for x in items if str(x).strip()]
                if parsed:
                    return parsed[:n]
    except Exception:
        pass
    return [task]


def run_parallel(subtasks: list[str], worker: Callable[[str], str], max_workers: int = 4) -> list[tuple[str, str]]:
    results = []
    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        fut = {ex.submit(worker, st): st for st in subtasks}
        for f in as_completed(fut):
            st = fut[f]
            try:
                results.append((st, f.result()))
            except Exception as e:
                results.append((st, f"error: {type(e).__name__}"))
    return results


@dataclass
class AgentTask:
    id: str
    role: str
    instruction: str
    context: dict = field(default_factory=dict)
    status: str = "pending"          # pending|running|done|failed|blocked
    result: str = ""
    error: str = ""
    attempts: int = 0
    started_at: float = 0.0
    finished_at: float = 0.0

    def to_dict(self) -> dict:
        return {
            "id": self.id, "role": self.role, "instruction": self.instruction,
            "status": self.status, "result": self.result[:2000],
            "error": self.error, "attempts": self.attempts,
            "started_at": self.started_at, "finished_at": self.finished_at,
        }


@dataclass
class AgentRun:
    id: str
    task: str
    status: str = "running"          # running|done|partial|failed
    tasks: list[AgentTask] = field(default_factory=list)
    started_at: float = 0.0
    finished_at: float = 0.0

    def to_dict(self) -> dict:
        return {
            "id": self.id, "task": self.task[:500], "status": self.status,
            "started_at": self.started_at, "finished_at": self.finished_at,
            "tasks": [t.to_dict() for t in self.tasks],
        }


def _atomic_write_json(path: Path, payload: dict | list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _is_sensitive(instruction: str, role: str) -> bool:
    text = str(instruction or "").lower()
    return ROLES.get(role, {}).get("sensitive", False) and any(
        marker in text for marker in SENSITIVE_MARKERS)


class AgentOrchestrator:
    """Coordena agentes especializados sem duplicar ações nem vazar contexto."""

    def __init__(self, worker: Callable[[str, str, dict], str], *,
                 clock: Callable[[], float] | None = None,
                 max_workers: int = 4, retries: int = 1,
                 confirm_sensitive: Callable[[str], bool] | None = None,
                 history_path: Path | None = None,
                 max_history: int = 50):
        self.worker = worker
        self._clock = clock or time.time
        self.max_workers = max(1, int(max_workers or 1))
        self.retries = max(0, int(retries or 0))
        self.confirm_sensitive = confirm_sensitive
        self.history_path = Path(history_path) if history_path else HISTORY_PATH
        self.max_history = max(1, int(max_history or 50))
        self.last_run: AgentRun | None = None

    def allowed_context(self, role: str, shared_context: dict | None) -> dict:
        """Só repassa as chaves explicitamente liberadas para o papel."""
        keys = ROLES.get(role, {}).get("context_keys", ())
        ctx = shared_context or {}
        return {k: ctx[k] for k in keys if k in ctx}

    def plan(self, task: str, roles: list[str] | None = None) -> list[AgentTask]:
        """Cria tarefas por papel. Sem LLM: dividição determinística por papel."""
        clean_roles = [r for r in (roles or SPECIALIST_ROLES) if r in ROLES]
        if not clean_roles:
            clean_roles = list(SPECIALIST_ROLES)
        if len(clean_roles) == 1:
            instructions = [task]
        else:
            parts = decompose(task, n=len(clean_roles)) or [task]
            instructions = [
                f"{parts[i % len(parts)]} "
                f"(responsabilidade: {ROLES[role]['persona']})"
                for i, role in enumerate(clean_roles)
            ]
        now = self._clock()
        return [
            AgentTask(id=uuid.uuid4().hex[:8], role=role,
                      instruction=instruction, started_at=now)
            for role, instruction in zip(clean_roles, instructions)
        ]

    def _execute(self, run: AgentRun, item: AgentTask,
                 shared_context: dict | None) -> None:
        item.status = "running"
        item.started_at = self._clock()
        if _is_sensitive(item.instruction, item.role) and self.confirm_sensitive:
            try:
                approved = bool(self.confirm_sensitive(item.instruction))
            except Exception:
                approved = False
            if not approved:
                item.status = "blocked"
                item.error = "confirmation_denied"
                item.finished_at = self._clock()
                return
        context = self.allowed_context(item.role, shared_context)
        last_err = ""
        for attempt in range(self.retries + 1):
            item.attempts += 1
            instruction = item.instruction
            if last_err:
                instruction += f"\n\nTentativa de recuperação após falha ({last_err})."
            try:
                result = self.worker(item.role, instruction, dict(context))
                item.result = str(result or "")
                item.status = "done"
                item.error = ""
                break
            except Exception as exc:
                # Só o tipo do erro é guardado: mensagens podem conter segredos.
                last_err = type(exc).__name__
                item.status = "failed"
                item.error = last_err
        item.finished_at = self._clock()

    def run(self, task: str, *, roles: list[str] | None = None,
            shared_context: dict | None = None,
            tasks: list[AgentTask] | None = None) -> AgentRun:
        run = AgentRun(id=uuid.uuid4().hex[:10], task=task,
                       started_at=self._clock())
        run.tasks = list(tasks) if tasks is not None else self.plan(task, roles)
        if not run.tasks:
            run.status = "failed"
            run.finished_at = self._clock()
            return run

        with ThreadPoolExecutor(max_workers=self.max_workers) as ex:
            futures = {ex.submit(self._execute, run, item, shared_context): item
                       for item in run.tasks}
            for f in as_completed(futures):
                try:
                    f.result()
                except Exception as exc:
                    item = futures[f]
                    item.status = "failed"
                    item.error = type(exc).__name__
                    item.finished_at = self._clock()

        statuses = [t.status for t in run.tasks]
        run.status = ("done" if all(s == "done" for s in statuses)
                      else "failed" if all(s in ("failed", "blocked") for s in statuses)
                      else "partial")
        run.finished_at = self._clock()
        global _LAST_RUN
        self.last_run = run
        _LAST_RUN = run
        self._save_history(run)
        return run

    def _save_history(self, run: AgentRun) -> None:
        try:
            with _HISTORY_LOCK:
                entries = self._read_history_unlocked()
                entries.insert(0, run.to_dict())
                _atomic_write_json(self.history_path, entries[:self.max_history])
        except Exception:
            pass  # histórico é auxiliar; nunca derruba a execução

    def _read_history_unlocked(self) -> list[dict]:
        try:
            data = json.loads(self.history_path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def history(self, limit: int = 10) -> list[dict]:
        try:
            with _HISTORY_LOCK:
                return self._read_history_unlocked()[:max(1, int(limit))]
        except Exception:
            return []
