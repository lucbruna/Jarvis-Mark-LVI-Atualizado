"""Testes offline do plugin de reconhecimento leve de objetos."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import plugins.object_detection as od  # noqa: E402


def test_plugin_contract():
    assert od.PLUGIN["name"] == "object_detection"
    assert od.PLUGIN["tier"] == "extra"
    assert set(od.PLUGIN["parameters"]["properties"]) >= {
        "source", "query", "file_path", "camera_index"}
    assert callable(od.run)


def test_encode_frame_produces_jpeg():
    np = pytest.importorskip("numpy")
    frame = np.zeros((48, 64, 3), dtype=np.uint8)
    frame[:, :] = (120, 80, 40)
    jpeg, mime = od.encode_frame(frame)
    assert mime == "image/jpeg"
    assert jpeg.startswith(b"\xff\xd8") and jpeg.endswith(b"\xff\xd9")
    with pytest.raises(ValueError):
        od.encode_frame(None)


def test_source_validation_and_missing_file():
    result = od.run({"source": "invalid"})
    assert "Fonte inválida" in result
    result = od.run({"source": "file", "file_path": ""})
    assert "caminho" in result.lower()
    result = od.run({"source": "file", "file_path": "nao_existe_xyz.jpg"})
    assert "não encontrado" in result.lower()


def test_camera_failure_is_secret_safe():
    with patch.object(od, "_capture", side_effect=RuntimeError(
            "api_key=SUPER_SECRETO falhou")):
        result = od.run({"source": "webcam"})
    assert "SUPER_SECRETO" not in result
    assert "Falha ao capturar" in result


def test_run_uses_vision_model_and_returns_description(tmp_path):
    np = pytest.importorskip("numpy")
    img = tmp_path / "cena.png"
    import cv2
    cv2.imwrite(str(img), np.full((32, 32, 3), 90, dtype=np.uint8))
    with patch.object(od, "_hog_people", return_value=1), \
         patch.object(od, "_describe", return_value="Uma mesa e uma pessoa à direita.") as desc:
        result = od.run({"source": "file", "file_path": str(img),
                         "query": "O que há sobre a mesa?"})
    assert "Uma mesa" in result
    assert "api_key" not in result
    assert desc.call_args[0][2] == "O que há sobre a mesa?"
    assert desc.call_args[0][3] == 1
    prompt = od._vision_prompt("O que há sobre a mesa?", 1)
    assert "O que há sobre a mesa?" in prompt
    assert "Detector local HOG estimou 1 pessoa" in prompt


def test_discover_plugins_loads_object_detection():
    from core.plugin_loader import discover_plugins
    registry = discover_plugins(ROOT / "plugins", set())
    assert registry.has("object_detection")
    assert "object_detection" in registry._plugins
