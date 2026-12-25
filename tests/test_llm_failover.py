import unittest

from providers.failover import FailoverLLM


class FakeProvider:
    def __init__(self, events=None, error=None, caps=None):
        self.events = events or []
        self.error = error
        self.caps = caps or {"tools": True, "vision": False}
        self.calls = 0

    async def chat(self, messages, tools=None, *, stream=True):
        self.calls += 1
        for event in self.events:
            yield event
        if self.error:
            raise self.error


class FailoverTests(unittest.IsolatedAsyncioTestCase):
    async def collect(self, llm):
        return [event async for event in llm.chat([{"role": "user", "content": "hi"}],
                                                  [{"type": "function"}])]

    async def test_retries_before_first_event_and_keeps_tools(self):
        primary = FakeProvider(error=ConnectionError("offline"))
        backup = FakeProvider(events=[{"text": "hello"}])
        llm = FailoverLLM(primary, [backup])
        self.assertEqual(await self.collect(llm), [{"text": "hello"}])
        self.assertEqual(primary.calls, 1)
        self.assertEqual(backup.calls, 1)
        self.assertIs(llm.active_provider, backup)

    async def test_does_not_retry_after_partial_output(self):
        primary = FakeProvider(events=[{"text": "partial"}],
                               error=ConnectionError("dropped"))
        backup = FakeProvider(events=[{"text": "duplicate"}])
        llm = FailoverLLM(primary, [backup])
        with self.assertRaises(ConnectionError):
            await self.collect(llm)
        self.assertEqual(backup.calls, 0)

    async def test_skips_fallback_without_required_tools(self):
        primary = FakeProvider(error=ConnectionError("offline"))
        incompatible = FakeProvider(events=[{"text": "unsafe"}],
                                    caps={"tools": False, "vision": False})
        compatible = FakeProvider(events=[{"text": "safe"}])
        llm = FailoverLLM(primary, [incompatible, compatible])
        self.assertEqual(await self.collect(llm), [{"text": "safe"}])
        self.assertEqual(incompatible.calls, 0)

    async def test_failure_messages_do_not_expose_provider_exception_details(self):
        secret = "sk-sensitive-provider-key"
        primary = FakeProvider(error=ConnectionError(secret))
        backup = FakeProvider(error=TimeoutError("endpoint-with-private-token"))
        llm = FailoverLLM(primary, [backup])
        with self.assertRaises(RuntimeError) as caught:
            await self.collect(llm)
        self.assertNotIn(secret, str(caught.exception))
        self.assertNotIn("private-token", str(caught.exception))
        self.assertIsNone(caught.exception.__cause__)
    async def test_all_failures_are_reported(self):
        primary = FakeProvider(error=ConnectionError("one"))
        backup = FakeProvider(error=TimeoutError("two"))
        llm = FailoverLLM(primary, [backup])
        with self.assertRaisesRegex(RuntimeError, "All configured"):
            await self.collect(llm)

    async def test_cooldown_keeps_backup_active_then_probes_primary_recovery(self):
        now = [100.0]
        primary = FakeProvider(error=ConnectionError("offline"))
        backup = FakeProvider(events=[{"text": "from backup"}])
        llm = FailoverLLM(primary, [backup], cooldown=30.0, clock=lambda: now[0])
        self.assertEqual(await self.collect(llm), [{"text": "from backup"}])
        self.assertIs(llm.active_provider, backup)

        # Within the cooldown the dead primary is not retried.
        now[0] += 10.0
        self.assertEqual(await self.collect(llm), [{"text": "from backup"}])
        self.assertEqual(primary.calls, 1)
        self.assertEqual(backup.calls, 2)

        # After the cooldown the primary is probed once and reinstated.
        primary.error = None
        primary.events = [{"text": "from primary"}]
        now[0] += 25.0
        self.assertEqual(await self.collect(llm), [{"text": "from primary"}])
        self.assertEqual(primary.calls, 2)
        self.assertIs(llm.active_provider, primary)

    async def test_failed_recovery_probe_rest_with_backoff(self):
        now = [0.0]
        primary = FakeProvider(error=ConnectionError("offline"))
        backup = FakeProvider(events=[{"text": "ok"}])
        llm = FailoverLLM(primary, [backup], cooldown=10.0, clock=lambda: now[0])
        await self.collect(llm)
        now[0] += 11.0
        self.assertEqual(await self.collect(llm), [{"text": "ok"}])
        self.assertEqual(primary.calls, 2)
        # Second failure doubles the backoff, so no immediate third probe.
        now[0] += 5.0
        self.assertEqual(await self.collect(llm), [{"text": "ok"}])
        self.assertEqual(primary.calls, 2)

    def test_probe_status_redacts_secrets(self):
        from providers.failover import redact_probe_text
        values = {"api_key": "sk-super-secret-12345",
                  "base_url": "https://api.example/v1?api_key=sk-super-secret-12345"}
        safe = redact_probe_text(
            "401 for https://api.example/v1?api_key=sk-super-secret-12345 "
            "using sk-super-secret-12345", values)
        self.assertNotIn("sk-super-secret-12345", safe)
        self.assertIn("***", safe)


if __name__ == "__main__":
    unittest.main()
