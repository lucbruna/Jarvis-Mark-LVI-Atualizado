"""Testes do orquestrador de agentes especializados."""
from __future__ import annotations

import json
import unittest
from pathlib import Path
from unittest.mock import patch

from core import multi_agent as ma


class MultiAgentTests(unittest.TestCase):
    def test_all_specialist_roles_exist(self):
        expected = {"coordinator", "research", "coding", "files", "automation",
                    "analysis", "vision", "voice", "planning"}
        self.assertTrue(expected.issubset(ma.ROLES))
        for spec in ma.ROLES.values():
            self.assertTrue(spec["persona"])
            self.assertIsInstance(spec["context_keys"], tuple)

    def test_plan_without_llm_assigns_roles_and_instructions(self):
        with patch.object(ma, "decompose", return_value=["a", "b", "c"]):
            orch = ma.AgentOrchestrator(lambda r, i, c: "ok", clock=lambda: 1.0)
            tasks = orch.plan("fazer pesquisa e código", roles=["research", "coding", "planning"])
        self.assertEqual([t.role for t in tasks], ["research", "coding", "planning"])
        self.assertEqual([t.instruction.split(" (")[0] for t in tasks], ["a", "b", "c"])
        self.assertTrue(all(t.status == "pending" for t in tasks))

    def test_controlled_context_sharing(self):
        orch = ma.AgentOrchestrator(lambda r, i, c: "ok")
        shared = {"goal": "abrir relatório", "api_key": "SEGREDO", "token": "abc"}
        research = orch.allowed_context("research", shared)
        voice = orch.allowed_context("voice", shared)
        self.assertEqual(research, {"goal": "abrir relatório"})
        self.assertEqual(voice, {"goal": "abrir relatório"})
        self.assertNotIn("api_key", str(research) + str(voice))
        self.assertNotIn("SEGREDO", str(research) + str(voice))

    def test_parallel_run_and_history_persistence(self):
        import tempfile
        seen = []
        def worker(role, instruction, ctx):
            seen.append(role)
            return f"feito por {role}"
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "agent_history.json"
            orch = ma.AgentOrchestrator(worker, clock=lambda: 10.0, history_path=path)
            run = orch.run("tarefa", roles=["research", "coding", "analysis"],
                           shared_context={"goal": "teste"})
            self.assertEqual(run.status, "done")
            self.assertEqual(len(seen), 3)
            self.assertEqual(orch.history(), [run.to_dict()])
            raw = path.read_text(encoding="utf-8")
            self.assertNotIn("SEGREDO", raw)
            self.assertEqual(len(json.loads(raw)), 1)

    def test_failure_recovery_retry_and_secret_safe_error(self):
        calls = []
        def flaky(role, instruction, ctx):
            calls.append(instruction)
            if len(calls) == 1:
                raise RuntimeError("401 com api_key=SUPER_SECRETO")
            return "recuperado"
        orch = ma.AgentOrchestrator(flaky, retries=1, clock=lambda: 2.0)
        run = orch.run("tarefa", roles=["analysis"])
        self.assertEqual(run.status, "done")
        self.assertEqual(run.tasks[0].attempts, 2)
        self.assertEqual(run.tasks[0].error, "")
        self.assertNotIn("SUPER_SECRETO", json.dumps(run.to_dict()))

    def test_sensitive_action_requires_confirmation(self):
        def worker(role, instruction, ctx):
            return "executado"
        orch = ma.AgentOrchestrator(
            worker, confirm_sensitive=lambda text: False, clock=lambda: 3.0)
        run = orch.run("apagar arquivos antigos", roles=["files"])
        self.assertEqual(run.status, "failed")
        self.assertEqual(run.tasks[0].status, "blocked")
        self.assertEqual(run.tasks[0].error, "confirmation_denied")
        self.assertEqual(run.tasks[0].result, "")

    def test_history_bounded_and_corrupt_file_tolerated(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "h.json"
            path.write_text("{corrupt", encoding="utf-8")
            orch = ma.AgentOrchestrator(lambda r, i, c: "ok",
                                        history_path=path, max_history=2,
                                        clock=lambda: 0.0)
            for n in range(3):
                orch.run(f"tarefa {n}", roles=["voice"])
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(len(data), 2)
            self.assertEqual(len(orch.history(limit=1)), 1)


if __name__ == "__main__":
    unittest.main()
