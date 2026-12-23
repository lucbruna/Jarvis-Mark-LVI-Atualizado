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


if __name__ == "__main__":
    unittest.main()
