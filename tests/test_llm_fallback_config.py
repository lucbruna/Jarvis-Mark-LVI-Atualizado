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


if __name__ == "__main__":
    unittest.main()
