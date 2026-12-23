"""Free-AI ladder (Zen + OpenRouter): quota rests a rung and moves on, the
winner stays preferred, an auth refusal retires only its own provider,
streaming falls through only before the first chunk, and empty key fields
fall back to the OpenCode CLI auth store."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path

import providers.llm_zen as lz
from providers.llm_zen import ZenLadderLLM, _classify, _parse_models


class _FakeClient:
    def __init__(self, behaviour):
        self.behaviour = behaviour      # ("raise", msg) | ("ok", text)
        self.calls = 0

    def complete(self, messages, tools=None, timeout=None, temperature=None):
        self.calls += 1
        kind, payload = self.behaviour
        if kind == "raise":
            raise RuntimeError(payload)
        return payload, []

    async def chat(self, messages, tools=None, stream=True, temperature=None):
        self.calls += 1
        kind, payload = self.behaviour
        if kind == "raise":
            raise RuntimeError(payload)
        yield {"text": payload}


def _ladder(rungs: dict):
    """rungs: {label: behaviour} with labels like 'zen:m1' / 'or:m2'."""
    llm = ZenLadderLLM.__new__(ZenLadderLLM)
    llm.base = "https://example.invalid/v1"
    llm.key = "k"
    llm.or_key = "k2"
    llm.key_from_cli = False
    llm.or_key_from_cli = False
    llm.timeout = 5.0
    llm._cfg = {}
    llm._rungs = [(lb, _FakeClient(b)) for lb, b in rungs.items()]
    llm._resting = {}
    llm._preferred = ""
    llm.last_model = ""
    llm.caps = {}
    return llm, dict(llm._rungs)


class ContractTest(unittest.TestCase):
    def test_parse_models_dedupes(self):
        self.assertEqual(_parse_models("a, b\na,, c "), ["a", "b", "c"])

    def test_classify(self):
        self.assertEqual(_classify(RuntimeError("429 quota"))[0], "quota")
        self.assertEqual(_classify(RuntimeError("404 model gone"))[0], "gone")
        self.assertEqual(_classify(RuntimeError("503 down"))[0], "transient")
        self.assertEqual(_classify(RuntimeError("401 bad key"))[0], "auth")
        self.assertEqual(_classify(RuntimeError("upstream rate-limit"))[0], "quota")


class LadderBehaviourTest(unittest.TestCase):
    def test_quota_rests_rung_and_next_answers(self):
        llm, fakes = _ladder({"zen:m1": ("raise", "429 quota exhausted"),
                              "zen:m2": ("ok", "hello"), "zen:m3": ("raise", "should not reach")})
        text, _calls = llm.complete([{"role": "user", "content": "hi"}])
        self.assertEqual(text, "hello")
        self.assertEqual(llm.last_model, "zen:m2")
        self.assertEqual(fakes["zen:m3"].calls, 0)
        self.assertGreater(llm._resting["zen:m1"], 0)  # noqa: SLF001

    def test_preferred_rung_first_next_time(self):
        llm, _f = _ladder({"zen:m1": ("ok", "one"), "zen:m2": ("raise", "429")})
        llm.complete([])
        self.assertEqual(llm._order()[0][0], "zen:m1")  # noqa: SLF001

    def test_auth_retires_only_its_own_provider(self):
        # Zen key refused -> its other rungs are skipped, OpenRouter answers.
        llm, fakes = _ladder({"zen:m1": ("raise", "401 invalid key"),
                              "zen:m2": ("ok", "never"),
                              "or:m3": ("ok", "from openrouter")})
        text, _calls = llm.complete([])
        self.assertEqual(text, "from openrouter")
        self.assertEqual(fakes["zen:m2"].calls, 0)
        self.assertEqual(llm.last_model, "or:m3")

    def test_all_providers_auth_fail_raises_summary(self):
        llm, _f = _ladder({"zen:m1": ("raise", "401 bad"), "or:m2": ("raise", "403 bad")})
        with self.assertRaises(RuntimeError) as ctx:
            llm.complete([])
        self.assertIn("zen:m1 (auth", str(ctx.exception))
        self.assertIn("or:m2 (auth", str(ctx.exception))

    def test_all_rungs_fail_raises_summary(self):
        llm, _f = _ladder({"zen:m1": ("raise", "503 down"), "zen:m2": ("raise", "404 gone"),
                           "or:m3": ("raise", "429 quota")})
        with self.assertRaises(RuntimeError) as ctx:
            llm.complete([])
        self.assertIn("zen:m1 (transient)", str(ctx.exception))
        self.assertIn("zen:m2 (gone)", str(ctx.exception))
        self.assertIn("or:m3 (quota)", str(ctx.exception))

    def test_streaming_falls_through_before_first_chunk(self):
        llm, _f = _ladder({"zen:m1": ("raise", "429 quota"), "or:m2": ("ok", "streamed")})

        async def collect():
            return [c async for c in llm.chat([])]

        self.assertEqual(asyncio.run(collect()), [{"text": "streamed"}])
        self.assertEqual(llm.last_model, "or:m2")


class CliAuthFallbackTest(unittest.TestCase):
    def test_key_from_auth_file(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "auth.json"
            p.write_text(json.dumps({"opencode": {"type": "api", "key": "sk-cli-test"},
                                     "openrouter": {"key": "sk-or-test"}}), encoding="utf-8")
            self.assertEqual(lz._key_from_auth_file(p, "opencode"), "sk-cli-test")
            self.assertEqual(lz._key_from_auth_file(p, "openrouter"), "sk-or-test")
            self.assertEqual(lz._cli_auth_key("opencode", [p]), "sk-cli-test")
            self.assertEqual(lz._cli_auth_key("opencode", [Path(td) / "missing.json"]), "")
            bad = Path(td) / "bad.json"
            bad.write_text("{nope", encoding="utf-8")
            self.assertEqual(lz._key_from_auth_file(bad), "")

    def test_empty_fields_fall_back_explicit_wins(self):
        orig = lz._cli_auth_key
        lz._cli_auth_key = lambda provider="opencode", paths=None: f"cli-{provider}"  # noqa: SLF001
        try:
            a = ZenLadderLLM({"api_key": "", "openrouter_key": ""})
            self.assertEqual(a.key, "cli-opencode")
            self.assertEqual(a.or_key, "cli-openrouter")
            self.assertTrue(a.key_from_cli and a.or_key_from_cli)
            b = ZenLadderLLM({"api_key": "pasted-zen", "openrouter_key": "pasted-or"})
            self.assertEqual((b.key, b.or_key), ("pasted-zen", "pasted-or"))
            self.assertFalse(b.key_from_cli or b.or_key_from_cli)
        finally:
            lz._cli_auth_key = orig  # noqa: SLF001

    def test_rungs_skip_providers_without_keys(self):
        orig = lz._cli_auth_key
        lz._cli_auth_key = lambda provider="opencode", paths=None: ""  # noqa: SLF001
        try:
            a = ZenLadderLLM({"api_key": "", "openrouter_key": "or-only-key",
                              "openrouter_models": "recursive/flint-v1.1:free"})
            labels = [lb for lb, _c in a._rungs]  # noqa: SLF001
            self.assertEqual(labels, ["or:recursive/flint-v1.1:free"])
        finally:
            lz._cli_auth_key = orig  # noqa: SLF001


if __name__ == "__main__":
    unittest.main()
