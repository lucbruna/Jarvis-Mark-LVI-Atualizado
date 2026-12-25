"""Testes de resiliência: failover LLM, fallback de TTS e backups cifrados."""
from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from core import secure_config
from providers import engine_pipeline, failover


class _Provider:
    def __init__(self, name, fail=False, events=("ok",)):
        self.name = name
        self.fail = fail
        self.events = events
        self.calls = 0

    async def chat(self, messages, tools=None, *, stream=True):
        self.calls += 1
        if self.fail:
            raise RuntimeError("401 api_key=SEGREDO_DO_PROVEDOR")
        for event in self.events:
            yield event


class _TTS:
    def __init__(self, chunks=(), fail=False):
        self.chunks = chunks
        self.fail = fail
        self.calls = 0

    async def speak(self, text, **kwargs):
        self.calls += 1
        if self.fail:
            raise RuntimeError(" conexão api_key=SEGREDO_TTS ")
        for chunk in self.chunks:
            yield chunk


class ResilienceTests(unittest.TestCase):
    def test_failover_max_attempts_and_secret_safe_history(self):
        bad = _Provider("bad", fail=True)
        good = _Provider("good", events=("fine",))
        f = failover.FailoverLLM(bad, [good], clock=lambda: 100.0,
                                 max_attempts=1, history_limit=5)
        with self.assertRaises(RuntimeError):
            asyncio.run(_collect(f.chat([])))
        self.assertEqual(bad.calls, 1)
        self.assertEqual(good.calls, 0)
        hist = f.failure_history()
        self.assertEqual(len(hist), 1)
        self.assertEqual(hist[0]["error_type"], "RuntimeError")
        self.assertEqual(hist[0]["action"], "failed_before_output")
        self.assertNotIn("SEGREDO", json.dumps(hist))
        self.assertEqual(f.last_error, "RuntimeError")

        f2 = failover.FailoverLLM(bad, [good], clock=lambda: 100.0,
                                  max_attempts=2)
        out = asyncio.run(_collect(f2.chat([])))
        self.assertEqual(out, ["fine"])
        self.assertEqual(f2.active_provider, good)
        self.assertEqual(f2.last_error, "")
        actions = [e["action"] for e in f2.failure_history()]
        self.assertIn("failed_before_output", actions)
        self.assertIn("recovered", actions)
        self.assertNotIn("SEGREDO", json.dumps(f2.failure_history()))

    def test_tts_fallback_before_first_pcm(self):
        primary = _TTS(fail=True)
        backup = _TTS(chunks=[b"\x00\x01", b"\x02\x03"])
        eng = engine_pipeline.PipelineEngine(
            _Provider("llm"), tts=primary, tts_fallback=backup,
            log=lambda m: None)
        emitted = []
        eng._emit = lambda msg: _emit_to(emitted, msg)
        asyncio.run(eng._speak("Olá, senhor."))
        self.assertEqual(primary.calls, 1)
        self.assertEqual(backup.calls, 1)
        self.assertEqual(emitted, [b"\x00\x01", b"\x02\x03"])

    def test_tts_no_duplicate_after_partial_pcm(self):
        primary = _TTS(chunks=[b"\x00\x01"])
        class _BrokenAfterFirst(_TTS):
            async def speak(self, text, **kwargs):
                self.calls += 1
                yield b"\x00\x01"
                raise RuntimeError("falha depois do primeiro chunk api_key=SEGREDO")
        primary = _BrokenAfterFirst()
        backup = _TTS(chunks=[b"\xff\xff"])
        eng = engine_pipeline.PipelineEngine(
            _Provider("llm"), tts=primary, tts_fallback=backup,
            log=lambda m: None)
        emitted = []
        logs = []
        eng._emit = lambda msg: _emit_to(emitted, msg)
        eng._log = logs.append
        asyncio.run(eng._speak("Olá"))
        self.assertEqual(emitted, [b"\x00\x01"])
        self.assertEqual(backup.calls, 0)
        self.assertNotIn("SEGREDO", "\n".join(logs))

    def test_secure_config_backup_rotation_and_restore(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            cfg = root / "api_keys.json"
            original = {"gemini": "SEGREDO_ORIGINAL"}
            secure_config.write_config(original, cfg)
            self.assertTrue(secure_config.is_encrypted_file(cfg))
            self.assertEqual(secure_config.list_backups(cfg), [])
            for i in range(7):
                secure_config.write_config({"gemini": f"SEGREDO_{i}"}, cfg)
            backups = secure_config.list_backups(cfg)
            self.assertEqual(len(backups), secure_config.MAX_BACKUPS)
            for b in backups:
                self.assertTrue(secure_config.is_encrypted_file(b))
                self.assertNotIn("SEGREDO", b.read_text(encoding="utf-8"))
            latest = backups[-1]
            self.assertEqual(secure_config.read_config(latest),
                             {"gemini": "SEGREDO_5"})
            secure_config.restore_backup(latest, cfg)
            self.assertEqual(secure_config.read_config(cfg),
                             {"gemini": "SEGREDO_5"})
            self.assertTrue(secure_config.is_encrypted_file(cfg))


async def _collect(agen):
    return [event async for event in agen]


async def _emit_to(target, msg):
    target.append(getattr(msg, "data", msg))


if __name__ == "__main__":
    unittest.main()
