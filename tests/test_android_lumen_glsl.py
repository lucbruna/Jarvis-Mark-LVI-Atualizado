import re
import shutil
import subprocess
from pathlib import Path

import pytest


SOURCE = (
    Path(__file__).resolve().parents[1]
    / "android"
    / "jarvis_mobile"
    / "lumen_renderer.py"
)


def test_lumen_fragment_shader_compiles_for_gles2(tmp_path):
    validator = shutil.which("glslangValidator")
    if validator is None:
        pytest.skip("glslangValidator is not installed in this environment")

    source = SOURCE.read_text(encoding="utf-8")
    match = re.search(r'_FRAGMENT_SHADER\s*=\s*r"""(.*?)"""', source, re.S)
    assert match, "LUMEN fragment shader source was not found"

    shader = match.group(1).replace(
        "$HEADER$",
        "#version 100\n"
        "precision mediump float;\n"
        "varying vec2 tex_coord0;\n"
        "varying vec4 frag_color;\n",
        1,
    )
    shader_path = tmp_path / "lumen.frag"
    shader_path.write_text(shader, encoding="utf-8")
    result = subprocess.run(
        [validator, "-S", "frag", str(shader_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
