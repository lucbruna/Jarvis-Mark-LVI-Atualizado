"""jarvis_doctor: quick mode is synchronous and local; full mode runs the
live Gemini probe + a real camera frame on a thread and announces."""
import time
import unittest

import plugins.jarvis_doctor as doc


class _StubPlayer:
    def __init__(self):
        self.logs = []
        self.said = []
        self.panels = []

    def write_log(self, msg):
        self.logs.append(str(msg))

    def request_say(self, msg):
        self.said.append(str(msg))

    def show_content(self, title, text):
        self.panels.append((title, text))

    def get_plugins(self):
        return [{"valid": True, "file": "fake.py", "error": "", "builtin": False}]

    def tool_catalog(self):
        return [{}, {}, {}]


class DoctorTest(unittest.TestCase):
    def test_quick_is_sync_local_and_reports(self):
        stub = _StubPlayer()
        t0 = time.time()
        out = doc.run({"action": "quick"}, player=stub)
        self.assertLess(time.time() - t0, 30)
        self.assertIn("status=done", out)
        self.assertTrue(stub.panels, "quick mode should show the report panel")
        title, text = stub.panels[-1]
        self.assertIn("Diagnóstico", title)
        self.assertIn("Python e dependências", text)
        self.assertIn("Configuração e chave", text)
        self.assertIn("Áudio", text)

    def test_diagnose_async_announces_with_gemini_and_camera(self):
        stub = _StubPlayer()
        out = doc.run({"action": "diagnose"}, player=stub)
        self.assertIn("started", out)
        deadline = time.time() + 150
        while time.time() < deadline and not stub.said:
            time.sleep(0.5)
        self.assertTrue(stub.said, "diagnose never announced a result")
        self.assertIn("Diagnóstico pronto", stub.said[-1])
        self.assertTrue(stub.panels)
        _title, text = stub.panels[-1]
        self.assertIn("Gemini (texto)", text)
        self.assertIn("Câmera", text)


class DoctorFixTest(unittest.TestCase):
    def test_plan_fixes_mapping(self):
        plan = doc._plan_fixes(["cv2", "PyQt6"], {"x": 1}, wake_installed=False)
        self.assertIn(("pip", "opencv-contrib-python"), plan)   # contrib: cv2.face lives there
        self.assertIn(("pip", "PyQt6"), plan)
        self.assertIn(("pip", "openwakeword"), plan)
        self.assertTrue(any(k == "os_system" for k, _v in plan))
        self.assertEqual(doc._plan_fixes([], {"os_system": "windows"}, wake_installed=True), [])

    def test_pip_install_empty_is_noop(self):
        self.assertTrue(doc._pip_install([]))

    def test_fix_completes_missing_os_system(self):
        import tempfile
        from pathlib import Path

        import memory.config_manager as cm

        stub = _StubPlayer()
        with tempfile.TemporaryDirectory() as td:
            orig = cm.CONFIG_FILE
            cm.CONFIG_FILE = Path(td) / "api_keys.json"
            try:
                cm.save_api_keys("test-key-0123456789")
                self.assertNotIn("os_system", cm.load_api_keys())
                # This test verifies the config repair, not network/package
                # installation. Keep pip mocked until the background worker
                # has completed so CI never downloads optional dependencies.
                from unittest.mock import patch
                with patch.object(doc, "_pip_install", return_value=True):
                    out = doc.run({"action": "fix"}, player=stub)
                    self.assertIn("started", out)
                    deadline = time.time() + 10
                    while time.time() < deadline and not any(
                            "Correções" in t for t, _x in stub.panels):
                        time.sleep(0.1)
                    self.assertTrue(
                        any("Correções" in t for t, _x in stub.panels),
                        "background fix worker did not finish in time")
                    self.assertTrue(cm.load_api_keys().get("os_system"))
            finally:
                cm.CONFIG_FILE = orig


if __name__ == "__main__":
    unittest.main()
