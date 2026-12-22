"""Static regression checks for the optional JARVIS Ultra HUD."""
import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "core" / "ultra_hud.py"
UI = ROOT / "ui.py"


def _tree(path):
    return ast.parse(path.read_text(encoding="utf-8"))


def test_ultra_hud_module_parses_and_exposes_expected_components():
    tree = _tree(MODULE)
    classes = {node.name: node for node in tree.body if isinstance(node, ast.ClassDef)}
    assert {"_HandWorker", "UltraHudOverlay"} <= set(classes)
    worker_methods = {n.name for n in classes["_HandWorker"].body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    overlay_methods = {n.name for n in classes["UltraHudOverlay"].body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    assert {"run", "stop"} <= worker_methods
    assert {"toggle_vision", "_on_hand", "_activate_at", "_send_command", "closeEvent"} <= overlay_methods


def test_hand_tracking_uses_worker_signals_and_explicit_camera_start():
    tree = _tree(MODULE)
    source = MODULE.read_text(encoding="utf-8")
    assert "frame_ready = pyqtSignal(QImage)" in source
    assert "hand_update = pyqtSignal(str, float, float)" in source
    assert "cv2.VideoCapture" in source
    assert "self._worker.start()" in source
    assert "self._worker.stop()" in source


def test_ui_exposes_ultra_hud_without_replacing_existing_assistant():
    source = UI.read_text(encoding="utf-8")
    assert "Ctrl+Shift+J" in source
    assert "UltraHudOverlay" in source
    assert "self.on_text_command" in source
    assert "self._ultra_btn.clicked.connect(self._toggle_ultra_hud)" in source


def test_gesture_layer_does_not_add_unrestricted_shell_execution():
    tree = _tree(MODULE)
    forbidden = {"system", "popen", "run", "call", "check_output", "eval", "exec"}
    calls = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = node.func.attr if isinstance(node.func, ast.Attribute) else (
                node.func.id if isinstance(node.func, ast.Name) else ""
            )
            if name in forbidden:
                calls.append(name)
    assert not calls
