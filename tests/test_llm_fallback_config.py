import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from memory import config_manager


class LLMFallbackConfigTests(unittest.TestCase):
    def test_get_llm_fallbacks_normalizes_and_deduplicates(self):
        with patch.object(config_manager, "load_api_keys", return_value={
            "providers": {"llm_fallbacks": ["backup-a", "", "backup-a", " backup-b "]}
        }):
            self.assertEqual(
                config_manager.get_llm_fallbacks(), ["backup-a", "backup-b"]
            )

    def test_get_llm_fallbacks_accepts_legacy_comma_string(self):
        with patch.object(config_manager, "load_api_keys", return_value={
            "providers": {"llm_fallbacks": "backup-a, backup-b,backup-a"}
        }):
            self.assertEqual(
                config_manager.get_llm_fallbacks(), ["backup-a", "backup-b"]
            )

    def test_save_providers_deduplicates_and_excludes_primary(self):
        with tempfile.TemporaryDirectory() as directory:
            config_dir = Path(directory)
            config_file = config_dir / "api_keys.json"
            with patch.object(config_manager, "CONFIG_DIR", config_dir), \
                 patch.object(config_manager, "CONFIG_FILE", config_file):
                config_manager.save_providers(
                    mode="pipeline",
                    pipeline={"llm": "primary"},
                    llm_fallbacks=["backup-a", "primary", "backup-a", " backup-b "],
                )
                saved = json.loads(config_file.read_text(encoding="utf-8"))
            self.assertEqual(
                saved["providers"]["llm_fallbacks"], ["backup-a", "backup-b"]
            )

    def test_legacy_ids_are_exposed_as_virtual_profiles(self):
        with patch.object(config_manager, "load_api_keys", return_value={
            "providers": {"llm_fallbacks": ["backup-a", "backup-b"]}
        }):
            profiles = config_manager.get_llm_fallback_profiles()
        self.assertEqual([p["provider_id"] for p in profiles],
                         ["backup-a", "backup-b"])
        self.assertEqual(profiles[0]["config"], {})

    def test_profiles_preserve_order_and_allow_same_provider_twice(self):
        values = [
            {"profile_id": "fast", "name": "Fast endpoint",
             "provider_id": "openai_compat",
             "config": {"base_url": "https://one.example/v1", "model": "fast"}},
            {"profile_id": "reason", "name": "Reason endpoint",
             "provider_id": "openai_compat",
             "config": {"base_url": "https://two.example/v1", "model": "reason"}},
        ]
        with tempfile.TemporaryDirectory() as directory:
            config_dir = Path(directory)
            config_file = config_dir / "api_keys.json"
            with patch.object(config_manager, "CONFIG_DIR", config_dir), \
                 patch.object(config_manager, "CONFIG_FILE", config_file):
                config_manager.save_providers(llm_fallback_profiles=values)
                saved = json.loads(config_file.read_text(encoding="utf-8"))
                loaded = config_manager.get_llm_fallback_profiles()
        self.assertEqual([p["profile_id"] for p in loaded], ["fast", "reason"])
        self.assertEqual(loaded[1]["config"]["base_url"], "https://two.example/v1")
        self.assertEqual(saved["providers"]["llm_fallbacks"], ["openai_compat"])

    def test_profile_normalization_drops_invalid_and_duplicate_ids(self):
        normalized = config_manager._normalize_llm_fallback_profiles([
            {"profile_id": "same", "provider_id": "openai_compat"},
            {"profile_id": "same", "provider_id": "other"},
            {"profile_id": "missing-provider"},
        ])
        self.assertEqual(len(normalized), 1)
        self.assertEqual(normalized[0]["provider_id"], "openai_compat")

    def test_profile_api_key_and_priority_round_trip(self):
        values = [
            {"profile_id": "first", "name": "Primary backup",
             "provider_id": "openai_compat",
             "config": {"base_url": "https://one.example/v1",
                        "model": "fast-model", "api_key": "profile-secret"}},
            {"profile_id": "second", "name": "Second backup",
             "provider_id": "openai_compat",
             "config": {"base_url": "https://two.example/v1",
                        "model": "reason-model"}},
        ]
        with tempfile.TemporaryDirectory() as directory:
            config_dir = Path(directory)
            config_file = config_dir / "api_keys.json"
            with patch.object(config_manager, "CONFIG_DIR", config_dir), \
                 patch.object(config_manager, "CONFIG_FILE", config_file):
                config_manager.save_providers(llm_fallback_profiles=values)
                loaded = config_manager.get_llm_fallback_profiles()
        self.assertEqual([p["profile_id"] for p in loaded], ["first", "second"])
        self.assertEqual(loaded[0]["config"]["api_key"], "profile-secret")
        self.assertEqual(loaded[1]["config"]["base_url"], "https://two.example/v1")


if __name__ == "__main__":
    unittest.main()
