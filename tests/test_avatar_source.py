"""Regression checks for state-driven eyelid rendering in the holographic avatar."""
import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
AVATAR = ROOT / "core" / "avatar.py"


def _avatar_tree():
    return ast.parse(AVATAR.read_text(encoding="utf-8"))


def _method(tree, class_name, method_name):
    cls = next(
        node for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == class_name
    )
    return next(
        node for node in cls.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == method_name
    )


def test_painted_eye_openness_combines_state_lids_with_transient_blink():
    tree = _avatar_tree()
    method = _method(tree, "HoloAvatar", "_paint_features")
    assignments = [
        node for node in ast.walk(method)
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "vis"
                for target in node.targets)
    ]
    assert assignments
    expression = ast.dump(assignments[0].value)
    assert "_lids" in expression
    assert "_blink" in expression


def test_sleep_state_animates_the_same_lid_value_used_by_paint():
    tree = _avatar_tree()
    method = _method(tree, "HoloAvatar", "step")
    source = AVATAR.read_text(encoding="utf-8")
    assert "brow_bias, lid_tgt = -0.05, 0.22" in source
    assert "self._lids += (lid_tgt - self._lids) * 0.08" in source
    assert "_lids" in ast.dump(method)
