from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .device_actions import AndroidDeviceActions


@dataclass(frozen=True)
class EngineResult:
    message: str
    # True only for the fall-through "not available locally" reply. Routing
    # code must key off this flag, never off the message text: the text has
    # already broken once (mojibake prefix in main.py never matched), which
    # silently disabled every fallback that depended on it.
    unavailable: bool = False


class MobileEngine:
    """Offline-first mobile core. Stores tasks and personal notes locally."""

    def __init__(self, data_dir: str | Path):
        root = Path(data_dir)
        root.mkdir(parents=True, exist_ok=True)
        self.database = root / "jarvis_mobile.sqlite3"
        self.device_actions = AndroidDeviceActions()
        self._initialize()

    def _connect(self):
        connection = sqlite3.connect(self.database)
        connection.row_factory = sqlite3.Row
        return connection

    def _initialize(self):
        with self._connect() as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS tasks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    description TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    done INTEGER NOT NULL DEFAULT 0
                )"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS notes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS reminders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    message TEXT NOT NULL,
                    due_at TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    dismissed INTEGER NOT NULL DEFAULT 0
                )"""
            )

    def all_reminders(self) -> list[dict]:
        """Return reminder rows for Android alarm reconciliation."""
        with self._connect() as db:
            rows = db.execute(
                "SELECT id, message, due_at, dismissed FROM reminders ORDER BY id"
            ).fetchall()
        return [dict(row) for row in rows]

    def handle(self, command: str) -> EngineResult:
        text = " ".join(command.strip().split())
        normalized = text.casefold()

        if not text:
            return EngineResult("Não recebi nenhum comando.")

        device_response = self.device_actions.handle(text)
        if device_response is not None:
            return EngineResult(device_response)

        if normalized in {"ajuda", "help", "o que você faz", "o que voce faz"}:
            return EngineResult(
                "No modo independente posso informar data e hora, salvar e listar tarefas, "
                "concluir tarefas, guardar anotações e cadastrar ou cancelar lembretes neste celular. "
                "Comandos do Windows exigem o PC ligado."
            )

        if "que horas" in normalized or normalized == "hora":
            return EngineResult("Agora são " + datetime.now().astimezone().strftime("%H:%M") + ".")

        if "que dia" in normalized or "qual a data" in normalized or normalized == "data":
            return EngineResult(datetime.now().astimezone().strftime("Hoje é %d/%m/%Y."))

        reminder_match = re.match(
            r"^(?:criar lembrete|novo lembrete|lembrete)\s+(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2})\s+(.+)$",
            text, re.I,
        )
        if reminder_match:
            try:
                due = datetime.strptime(reminder_match.group(1), "%Y-%m-%d %H:%M").astimezone()
            except ValueError:
                return EngineResult("Data inválida. Use AAAA-MM-DD HH:MM, por exemplo: lembrete 2027-01-05 09:30 pagar conta.")
            if due <= datetime.now().astimezone():
                return EngineResult("O horário do lembrete precisa estar no futuro.")
            message = reminder_match.group(2).strip()
            with self._connect() as db:
                cursor = db.execute(
                    "INSERT INTO reminders(message, due_at, created_at) VALUES (?, ?, ?)",
                    (message, due.isoformat(timespec="minutes"), datetime.now().astimezone().isoformat(timespec="seconds")),
                )
                reminder_id = cursor.lastrowid
            return EngineResult(f"Lembrete {reminder_id} salvo para {due.strftime('%d/%m/%Y às %H:%M')}: {message}. O app tentará programar uma notificação Android; valide no aparelho.")

        if normalized in {"listar lembretes", "meus lembretes", "mostrar lembretes"}:
            with self._connect() as db:
                rows = db.execute(
                    "SELECT id, message, due_at FROM reminders WHERE dismissed = 0 ORDER BY due_at LIMIT 30"
                ).fetchall()
            if not rows:
                return EngineResult("Você não tem lembretes ativos.")
            items = []
            for row in rows:
                due = datetime.fromisoformat(row["due_at"]).astimezone()
                items.append(f"{row['id']}: {due.strftime('%d/%m/%Y %H:%M')} — {row['message']}")
            return EngineResult("Lembretes salvos: " + "; ".join(items))

        dismiss_match = re.match(r"^(?:cancelar|excluir) lembrete\s+(\d+)$", normalized)
        if dismiss_match:
            reminder_id = int(dismiss_match.group(1))
            with self._connect() as db:
                cursor = db.execute(
                    "UPDATE reminders SET dismissed = 1 WHERE id = ? AND dismissed = 0",
                    (reminder_id,),
                )
            if cursor.rowcount:
                return EngineResult(f"Lembrete {reminder_id} cancelado.")
            return EngineResult(f"Não encontrei o lembrete ativo {reminder_id}.")

        note_match = re.match(
            r"^(?:lembre que|guarde que|memorize|anote na memória|salve na memória)\s+(.+)$",
            text, re.I,
        )
        if note_match:
            note = note_match.group(1).strip(" .")
            if not note:
                return EngineResult("Diga qual informação devo guardar.")
            with self._connect() as db:
                db.execute(
                    "INSERT INTO notes(content, created_at) VALUES (?, ?)",
                    (note, datetime.now().astimezone().isoformat(timespec="seconds")),
                )
            return EngineResult("Guardei essa informação na memória deste celular.")

        search_match = re.match(
            r"^(?:buscar|pesquisar|procurar) (?:na )?memória\s+(.+)$",
            text, re.I,
        )
        if search_match:
            term = search_match.group(1).strip()
            if not term:
                return EngineResult("Diga o que devo procurar na memória.")
            with self._connect() as db:
                rows = db.execute(
                    "SELECT id, content FROM notes WHERE instr(lower(content), lower(?)) > 0 ORDER BY id DESC LIMIT 20",
                    (term,),
                ).fetchall()
            if not rows:
                return EngineResult("Não encontrei essa informação na memória deste celular.")
            return EngineResult("Encontrei na memória: " + "; ".join(
                f"{row['id']}: {row['content']}" for row in rows
            ))

        if normalized in {"minha memória", "o que você lembra", "o que voce lembra", "listar memória", "listar memoria"}:
            with self._connect() as db:
                rows = db.execute(
                    "SELECT id, content FROM notes ORDER BY id DESC LIMIT 20"
                ).fetchall()
            if not rows:
                return EngineResult("Ainda não há informações salvas na memória deste celular.")
            return EngineResult("Informações salvas: " + "; ".join(
                f"{row['id']}: {row['content']}" for row in rows
            ))

        add_match = re.match(
            r"^(?:anote|anotar|lembre-me|lembrar|crie uma tarefa|adicionar tarefa)\s+(?:que\s+)?(.+)$",
            text, re.I,
        )
        if add_match:
            description = add_match.group(1).strip(" .")
            if not description:
                return EngineResult("Diga o que devo anotar.")
            with self._connect() as db:
                db.execute(
                    "INSERT INTO tasks(description, created_at) VALUES (?, ?)",
                    (description, datetime.now().astimezone().isoformat(timespec="seconds")),
                )
            return EngineResult("Tarefa salva neste celular: " + description)

        if any(phrase in normalized for phrase in ("listar tarefas", "minhas tarefas", "minha lista")):
            with self._connect() as db:
                rows = db.execute(
                    "SELECT id, description FROM tasks WHERE done = 0 ORDER BY id"
                ).fetchall()
            if not rows:
                return EngineResult("Você não tem tarefas pendentes.")
            return EngineResult("Tarefas pendentes: " + "; ".join(
                f"{row['id']}: {row['description']}" for row in rows
            ))

        done_match = re.match(
            r"^(?:concluir|finalizar|marcar como feita)\s+(?:tarefa\s+)?(\d+)$",
            normalized,
        )
        if done_match:
            task_id = int(done_match.group(1))
            with self._connect() as db:
                cursor = db.execute(
                    "UPDATE tasks SET done = 1 WHERE id = ? AND done = 0", (task_id,)
                )
            if cursor.rowcount:
                return EngineResult(f"Tarefa {task_id} concluída.")
            return EngineResult(f"Não encontrei a tarefa pendente {task_id}.")

        return EngineResult(
            "Esse comando ainda não está disponível no núcleo local. "
            "Posso ajudar com data, hora, tarefas, memória e cadastro de lembretes offline. "
            "A inteligência online será integrada numa próxima etapa.",
            unavailable=True,
        )
