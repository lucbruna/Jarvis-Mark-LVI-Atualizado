import unittest
from unittest.mock import Mock

from providers.fallback_factory import build_fallback_providers


class FakeRegistry:
    def __init__(self, missing=None, failures=None):
        self.missing = missing or {}
        self.failures = failures or {}
        self.built = []

    def missing_fields(self, provider_id, config):
        return self.missing.get(provider_id, [])

    def build(self, provider_id, config):
        if provider_id in self.failures:
            raise self.failures[provider_id]
        item = {"provider_id": provider_id, "config": config}
        self.built.append(item)
        return item


class FallbackFactoryTests(unittest.TestCase):
    def test_merges_shared_config_and_profile_overrides_in_priority_order(self):
        registry = FakeRegistry()
        events = []
        profiles = [
            {"name": "fast", "provider_id": "compat",
             "config": {"model": "fast", "base_url": "https://fast.example/v1"}},
            {"name": "reason", "provider_id": "compat",
             "config": {"model": "reason", "base_url": "https://reason.example/v1"}},
        ]
        result = build_fallback_providers(
            profiles=profiles, primary_id="primary", primary_config={},
            get_provider_config=lambda pid: {"api_key": f"key-{pid}", "model": "shared"},
            registry=registry, log=events.append,
        )
        self.assertEqual([item["config"]["model"] for item in result], ["fast", "reason"])
        self.assertEqual(result[0]["config"]["api_key"], "key-compat")
        self.assertEqual(result[1]["config"]["base_url"], "https://reason.example/v1")
        self.assertEqual(len(registry.built), 2)

    def test_skips_only_exact_primary_duplicate_but_allows_same_provider_endpoint(self):
        registry = FakeRegistry()
        primary = {"api_key": "secret", "model": "same"}
        result = build_fallback_providers(
            profiles=[
                {"name": "duplicate", "provider_id": "compat", "config": {}},
                {"name": "second endpoint", "provider_id": "compat",
                 "config": {"base_url": "https://other.example/v1"}},
            ],
            primary_id="compat", primary_config=primary,
            get_provider_config=lambda _pid: dict(primary),
            registry=registry,
        )
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["config"]["base_url"], "https://other.example/v1")

    def test_skips_incomplete_profile_and_continues_to_next(self):
        registry = FakeRegistry(missing={"incomplete": ["API key"]})
        result = build_fallback_providers(
            profiles=[
                {"name": "broken", "provider_id": "incomplete"},
                {"name": "valid", "provider_id": "valid"},
            ],
            primary_id="primary", primary_config={},
            get_provider_config=lambda _pid: {"api_key": "present"},
            registry=registry,
        )
        self.assertEqual([item["provider_id"] for item in result], ["valid"])

    def test_build_failure_does_not_leak_exception_message_or_stop_ladder(self):
        registry = FakeRegistry(failures={"broken": RuntimeError("secret=DO_NOT_LOG")})
        events = []
        result = build_fallback_providers(
            profiles=[
                {"name": "broken", "provider_id": "broken"},
                {"name": "valid", "provider_id": "valid"},
            ],
            primary_id="primary", primary_config={},
            get_provider_config=lambda _pid: {},
            registry=registry, log=events.append,
        )
        self.assertEqual([item["provider_id"] for item in result], ["valid"])
        self.assertTrue(any("RuntimeError" in event for event in events))
        self.assertFalse(any("DO_NOT_LOG" in event for event in events))

    def test_invalid_profile_entries_are_ignored(self):
        registry = FakeRegistry()
        result = build_fallback_providers(
            profiles=[None, "bad", {}, {"provider_id": "valid"}],
            primary_id="primary", primary_config={},
            get_provider_config=lambda _pid: {},
            registry=registry,
        )
        self.assertEqual([item["provider_id"] for item in result], ["valid"])


if __name__ == "__main__":
    unittest.main()
