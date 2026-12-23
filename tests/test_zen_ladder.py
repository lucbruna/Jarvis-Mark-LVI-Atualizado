"""OpenCode Zen ladder: quota rests a rung and moves on, the winner stays
preferred, a refused key stops immediately, streaming only falls through
before the first chunk."""
import asyncio
import unittest

from providers.llm_zen import ZenLadderLLM, _classify, _parse_models


class _FakeClient:
    """Stands in for OpenAICompatLLM: complete() per scripted behaviour."""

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


def _ladder(behaviours: dict, models=("m1", "m2", "m3")):
    llm = ZenLadderLLM({"base_url": "https://example.invalid/v1",
                        "api_key": "test-key", "models": ", ".join(models)})
    fakes = {m: _FakeClient(b) for m, b in behaviours.items()}
    llm._client_for = lambda m: fakes[m]  # noqa: SLF001 - test seam
    return llm, fakes


class ZenLadderTest(unittest.TestCase):
    def test_parse_models_dedupes(self):
        self.assertEqual(_parse_models("a, b\na,, c "), ["a", "b", "c"])

    def test_classify(self):
        self.assertEqual(_classify(RuntimeError("429 quota"))[0], "quota")
        self.assertEqual(_classify(RuntimeError("404 model gone"))[0], "gone")
        self.assertEqual(_classify(RuntimeError("503 down"))[0], "transient")
        self.assertEqual(_classify(RuntimeError("401 bad key"))[0], "auth")

    def test_quota_rests_rung_and_next_answers(self):
        llm, fakes = _ladder({"m1": ("raise", "429 quota exhausted"),
                              "m2": ("ok", "hello"), "m3": ("raise", "should not reach")})
        text, _calls = llm.complete([{"role": "user", "content": "hi"}])
        self.assertEqual(text, "hello")
        self.assertEqual(llm.last_model, "m2")
        self.assertEqual(fakes["m3"].calls, 0)
        self.assertGreater(llm._resting["m1"], 0)  # noqa: SLF001

    def test_preferred_rung_is_tried_first_next_time(self):
        llm, fakes = _ladder({"m1": ("ok", "one"), "m2": ("raise", "429")})
        llm.complete([])
        self.assertEqual(llm._order()[0], "m1")  # noqa: SLF001

    def test_auth_failure_stops_ladder_immediately(self):
        llm, fakes = _ladder({"m1": ("raise", "401 invalid key"), "m2": ("ok", "never")})
        with self.assertRaises(RuntimeError) as ctx:
            llm.complete([])
        self.assertIn("key was refused", str(ctx.exception))
        self.assertEqual(fakes["m2"].calls, 0)

    def test_all_rungs_fail_raises_summary(self):
        llm, _f = _ladder({"m1": ("raise", "503 down"), "m2": ("raise", "404 gone"),
                           "m3": ("raise", "429 quota")})
        with self.assertRaises(RuntimeError) as ctx:
            llm.complete([])
        self.assertIn("m1 (transient)", str(ctx.exception))
        self.assertIn("m2 (gone)", str(ctx.exception))

    def test_streaming_falls_through_before_first_chunk(self):
        llm, _f = _ladder({"m1": ("raise", "429 quota"), "m2": ("ok", "streamed"),
                           "m3": ("raise", "unused")})

        async def collect():
            return [c async for c in llm.chat([])]

        chunks = asyncio.run(collect())
        self.assertEqual(chunks, [{"text": "streamed"}])
        self.assertEqual(llm.last_model, "m2")


if __name__ == "__main__":
    unittest.main()
