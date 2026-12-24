from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


@dataclass(frozen=True)
class EngineResult:
    message: str


class MobileEngine:
    """Offline-first mobile core. Stores tasks and personal notes locally."""

    def __init__(self, data_dir: str | Path):
        root = Path(data_dir)
        root.mkdir(parents=True, exist_ok=True)
        self.database = root / "jarvis_mobile.sqlite3"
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

    def handle(self, command: str) -> EngineResult:
        text = " ".join(command.strip().split())
        normalized = text.casefold()

        if not text:
            return EngineResult("Não recebi nenhum comando.")

        if normalized in {"ajuda", "help", "o que você faz", "o que voce faz"}:
            return EngineResult(
                "No modo independente posso informar data e hora, salvar e listar tarefas, "
                "concluir tarefas e guardar ou consultar anotações neste celular. "
                "Comandos do Windows exigem o PC ligado."
            )

        if "que horas" in normalized or normalized == "hora":
            return EngineResult("Agora são " + datetime.now().astimezone().strftime("%H:%M") + ".")

        if "que dia" in normalized or "qual a data" in normalized or normalized == "data":
            return EngineResult(datetime.now().astimezone().strftime("Hoje é %d/%m/%Y."))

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
            "Posso ajudar com data, hora, tarefas e memória offline. "
            "A inteligência online será integrada numa próxima etapa."
        )
