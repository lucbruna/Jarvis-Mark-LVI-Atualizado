"""Plugin loader smoke: real ported plugins load, a broken one is rejected
without raising, and a harmless plugin actually runs through the registry."""
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import paths
from core.plugin_loader import discover_plugins

ROOT = Path(__file__).resolve().parents[1]


class PluginLoaderSmokeTest(unittest.TestCase):
    def test_discovery_and_run(self):
        with tempfile.TemporaryDirectory() as td:
            pdir = Path(td)
            # The trust ledger must land in this temporary folder too: writing it
            # to the real config/ would record these two files and make every
            # other plugin look new on the next real start.
            ledger_patch = mock.patch.object(paths, "config_dir",
                                            lambda: Path(td) / "config")
            ledger_patch.start()
            self.addCleanup(ledger_patch.stop)
            for name in ("calculator.py", "spotify_control.py"):
                shutil.copy2(ROOT / "plugins" / name, pdir / name)
            (pdir / "broken_plugin.py").write_text(
                'PLUGIN = {"name": "broken_plugin", "description": "x", '
                '"parameters": {"type": "OBJECT", "properties": {}}}\n',
                encoding="utf-8")   # no run() -> must be rejected, not crash
            reg = discover_plugins(plugins_dir=pdir, core_tool_names=set(),
                                   logger=lambda m: None, notify=lambda m: None)
            self.assertTrue(reg.has("calculator"))
            self.assertTrue(reg.has("spotify_control"))
            self.assertFalse(reg.has("broken_plugin"))
            recs = {r["file"]: r for r in reg.list_for_ui()}
            self.assertFalse(recs["broken_plugin.py"]["valid"])
            out = reg.run("calculator", {"action": "evaluate", "expression": "2+2*3"})
            self.assertIn("result=8", out)


if __name__ == "__main__":
    unittest.main()
