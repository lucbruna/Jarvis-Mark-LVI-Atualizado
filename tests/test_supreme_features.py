"""Unit tests for the Jarvis Ultra / Supreme feature set."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pytest

from core import dictation, face_engine, gesture_engine, holo3d, outcome
from core.plugin_loader import _validate


class _LM:
    def __init__(self, x, y, z=0.0):
        self.x, self.y, self.z = x, y, z


def _hand(raised=("index",), thumb=False, pinch=False):
    """Build 21 synthetic MediaPipe-like landmarks."""
    lm = [_LM(0.5, 0.9)] * 21
    for i in range(21):
        lm[i] = _LM(0.5 + (i % 4) * 0.01, 0.65)
    tips = {"index": 8, "middle": 12, "ring": 16, "pinky": 20}
    pips = {"index": 6, "middle": 10, "ring": 14, "pinky": 18}
    for name, idx in tips.items():
        lm[idx] = _LM(0.5, 0.30 if name in raised else 0.70)
        lm[pips[name]] = _LM(0.5, 0.55)
    lm[2] = _LM(0.55, 0.58)
    lm[3] = _LM(0.45, 0.52) if thumb else _LM(0.56, 0.56)
    lm[4] = _LM(0.38, 0.38) if thumb else _LM(0.54, 0.60)
    if pinch:
        lm[4] = _LM(0.50, 0.30)
        lm[8] = _LM(0.51, 0.30)
    return lm


def test_gesture_classification():
    assert gesture_engine.classify_landmarks(_hand(raised=()))[0] == "FIST"
    assert gesture_engine.classify_landmarks(_hand(raised=("index",)))[0] == "POINT"
    assert gesture_engine.classify_landmarks(
        _hand(raised=("index", "middle", "ring", "pinky"), thumb=True))[0] == "OPEN_PALM"
    assert gesture_engine.classify_landmarks(_hand(raised=("index", "middle")))[0] == "PEACE"
    assert gesture_engine.classify_landmarks(_hand(pinch=True))[0] == "PINCH"


def test_spoken_punctuation():
    out = dictation.apply_spoken_punctuation("olá ponto tudo bem vírgula sim nova linha pronto")
    assert "Olá." in out or "olá." in out
    assert "," in out
    assert "\n" in out


def test_holo3d_projection_and_step():
    stage = holo3d.Ultra3DStage()
    for _ in range(20):
        stage.step(0.016, amp=0.8, speaking=True, state="SPEAKING")
    assert stage._energy > 0.3
    v, f = holo3d._uv_sphere(lat=4, lon=8)
    assert v.shape[0] == 40
    assert f.shape[1] == 3
    scr, depth, pscale = holo3d.project(v, 300.0, 200.0, 100.0)
    assert scr.shape == (40, 2)
    assert (depth > 0).all()
    assert (pscale > 0).all()
    torus_v, torus_f = holo3d._torus(1.3, 0.02, 12, 6)
    assert torus_v.shape[0] == 72
    assert len(torus_f) == 144


def test_face_engine_labels_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(face_engine, "FACES_DIR", tmp_path)
    monkeypatch.setattr(face_engine, "LABELS_PATH", tmp_path / "labels.json")
    face_engine._save_labels({"0": "Alice"})
    assert face_engine._load_labels() == {"0": "Alice"}


@pytest.mark.parametrize("plugin", [
    "face_auth", "hand_gesture_control", "voice_dictation",
    "webcam_vision", "supreme_executor",
])
def test_new_plugins_validate(plugin):
    import importlib
    mod = importlib.import_module(f"plugins.{plugin}")
    rec = _validate(mod, f"{plugin}.py")
    assert rec.valid, rec.error
    assert rec.run is not None
    assert rec.parameters["type"] == "OBJECT"


def test_outcome_facts():
    s = outcome.done("supreme_executor", exit_code=0, output="ok")
    assert "status=done" in s
    assert "exit_code=0" in s
    assert "status=unverified" in outcome.unverified("supreme_executor", "unknown")
