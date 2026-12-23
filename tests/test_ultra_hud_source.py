"""Static checks for the JARVIS ULTRA overlay wiring (adapted from the fork's
test_ultra_hud_source.py to LVIII's gui/ layout)."""
import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "core" / "ultra_hud.py"
WINDOW = ROOT / "gui" / "window.py"


def _tree(path):
    return ast.parse(path.read_text(encoding="utf-8"))


class UltraHudSourceTest(unittest.TestCase):
    def test_module_exposes_expected_components(self):
        tree = _tree(MODULE)
        classes = {n.name: n for n in tree.body if isinstance(n, ast.ClassDef)}
        self.assertLessEqual({"_HandWorker", "UltraHudOverlay"}, set(classes))
        worker = {n.name for n in classes["_HandWorker"].body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
        overlay = {n.name for n in classes["UltraHudOverlay"].body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
        self.assertLessEqual({"run", "stop"}, worker)
        self.assertLessEqual({"toggle_vision", "_on_hand", "_activate_at", "_send_command", "closeEvent"}, overlay)

    def test_hand_tracking_uses_worker_signals_and_explicit_start(self):
        source = MODULE.read_text(encoding="utf-8")
        self.assertIn("frame_ready = pyqtSignal(QImage)", source)
        self.assertIn("hand_update = pyqtSignal(str, float, float)", source)
        self.assertIn("cv2.VideoCapture", source)
        self.assertIn("self._worker.start()", source)
        self.assertIn("self._worker.stop()", source)

    def test_window_exposes_ultra_without_replacing_assistant(self):
        source = WINDOW.read_text(encoding="utf-8")
        self.assertIn("Ctrl+Shift+J", source)
        self.assertIn("UltraHudOverlay", source)
        self.assertIn("_toggle_ultra_hud", source)
        self.assertIn("on_text_command", source)

    def test_gesture_layer_adds_no_shell_execution(self):
        tree = _tree(MODULE)
        forbidden = {"system", "popen", "run", "call", "check_output", "eval", "exec"}
        calls = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                name = node.func.attr if isinstance(node.func, ast.Attribute) else (
                    node.func.id if isinstance(node.func, ast.Name) else "")
                if name in forbidden:
                    calls.append(name)
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
