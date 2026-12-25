import unittest

from providers.fallback_profiles import build_fallback_providers


class FakeRegistry:
    def __init__(self, failures=None, missing=None):
        self.failures = failures or set()
        self.missing = missing or {}
        self.calls = []

    def missing_fields(self, provider_id, config):
        return self.missing.get(config.get("model"), [])

    def build(self, provider_id, config):
        if config.get("model") in self.failures:
            raise RuntimeError("sensitive-provider-error")
        built = {"provider_id": provider_id, **config}
        self.calls.append(built)
        return built


class FallbackRuntimeIntegrationTests(unittest.TestCase):
    def test_profiles_build_in_priority_order_with_independent_endpoints(self):
        registry = FakeRegistry()
        shared = {"api_key": "shared-secret", "model": "shared"}
        profiles = [
            {"name": "Fast", "provider_id": "openai_compat",
             "config": {"base_url": "https://one.example/v1", "model": "fast"}},
            {"name": "Reasoning", "provider_id": "openai_compat",
             "config": {"base_url": "https://two.example/v1", "model": "reason"}},
        ]
        built = build_fallback_providers(
            primary_id="primary", primary_config={},
            profiles=profiles,
            get_provider_config=lambda pid: shared if pid == "openai_compat" else {},
            registry=registry,
        )
        self.assertEqual([item["model"] for item in built], ["fast", "reason"])
        self.assertEqual(built[0]["api_key"], "shared-secret")
        self.assertEqual(built[1]["base_url"], "https://two.example/v1")

    def test_profile_override_wins_and_exact_primary_duplicate_is_skipped(self):
        registry = FakeRegistry()
        primary = {"model": "same", "base_url": "https://same.example/v1",
                   "api_key": "key"}
        built = build_fallback_providers(
            primary_id="openai_compat", primary_config=primary,
            profiles=[
                {"name": "Duplicate", "provider_id": "openai_compat",
                 "config": {"model": "same", "base_url": "https://same.example/v1"}},
                {"name": "Different", "provider_id": "openai_compat",
                 "config": {"model": "different"}},
            ],
            get_provider_config=lambda _pid: primary,
            registry=registry,
        )
        self.assertEqual(len(built), 1)
        self.assertEqual(built[0]["model"], "different")

    def test_missing_and_failed_profiles_are_skipped_without_secret_leaks(self):
        logs = []
        registry = FakeRegistry(
            failures={"broken"},
            missing={"incomplete": ["model"]},
        )
        built = build_fallback_providers(
            primary_id="primary", primary_config={},
            profiles=[
                {"name": "Incomplete", "provider_id": "p",
                 "config": {"model": "incomplete"}},
                {"name": "Broken", "provider_id": "p",
                 "config": {"model": "broken", "api_key": "top-secret"}},
                {"name": "Healthy", "provider_id": "p",
                 "config": {"model": "healthy"}},
            ],
            get_provider_config=lambda _pid: {},
            registry=registry, log=logs.append,
        )
        self.assertEqual([item["model"] for item in built], ["healthy"])
        self.assertTrue(any("missing: model" in line for line in logs))
        self.assertTrue(any("RuntimeError" in line for line in logs))
        self.assertNotIn("top-secret", "\n".join(logs))
        self.assertNotIn("sensitive-provider-error", "\n".join(logs))

    def test_invalid_profiles_are_ignored_without_changing_order(self):
        registry = FakeRegistry()
        built = build_fallback_providers(
            primary_id="", primary_config={},
            profiles=[None, {}, {"provider_id": "p", "name": "First",
                                "config": {"model": "one"}},
                      {"provider_id": "p", "name": "Second",
                       "config": {"model": "two"}}],
            get_provider_config=lambda _pid: {},
            registry=registry,
        )
        self.assertEqual([item["model"] for item in built], ["one", "two"])


if __name__ == "__main__":
    unittest.main()
