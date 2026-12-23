"""core/secure_config shim: fork plugins' read_config() over LVIII's store."""
import tempfile
import unittest
from pathlib import Path

import memory.config_manager as cm
from core import secure_config as sc


class SecureConfigShimTest(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self._orig = cm.CONFIG_FILE
        cm.CONFIG_FILE = Path(self._td.name) / "api_keys.json"
        cm.save_api_keys("test-key-0123456789")

    def tearDown(self):
        cm.CONFIG_FILE = self._orig
        self._td.cleanup()

    def test_toplevel_keys_returned_as_fork_plugins_expect(self):
        cm.update_config(spotify_client_id="ID-1")
        self.assertEqual(sc.read_config().get("spotify_client_id"), "ID-1")

    def test_plugin_config_fills_missing_keys(self):
        cm.save_plugin_config("telegram_bot", {"telegram_bot_token": "TOK"})
        self.assertEqual(sc.read_config().get("telegram_bot_token"), "TOK")

    def test_toplevel_wins_over_plugin_config(self):
        cm.update_config(spotify_client_id="TOP")
        cm.save_plugin_config("spotify_control", {"spotify_client_id": "SETTINGS"})
        self.assertEqual(sc.read_config().get("spotify_client_id"), "TOP")

    def test_write_config_merges_without_clobbering_plugin_config(self):
        cm.save_plugin_config("telegram_bot", {"telegram_bot_token": "KEEP"})
        sc.write_config({"telegram_bot_token": "NEW", "plugin_config": {}})
        cfg = sc.read_config()
        self.assertEqual(cfg.get("telegram_bot_token"), "NEW")
        self.assertEqual((cfg.get("plugin_config") or {}).get("telegram_bot", {}).get("telegram_bot_token"), "KEEP")

    def test_read_config_with_explicit_path(self):
        p = Path(self._td.name) / "other.json"
        sc.write_config({"a": 1}, path=p)
        self.assertEqual(sc.read_config(p), {"a": 1})
        self.assertEqual(sc.read_config(Path(self._td.name) / "missing.json"), {})


if __name__ == "__main__":
    unittest.main()
