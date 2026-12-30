"""Regression coverage for the Nuitka bytecode workaround."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_large_google_genai_types_module_is_kept_as_bundled_bytecode():
    plugin = (ROOT / "scripts" / "nuitka_google_genai_plugin.py").read_text(
        encoding="utf-8"
    )
    build = (ROOT / "scripts" / "build_nuitka.py").read_text(encoding="utf-8")

    assert 'str(module_name) == "google.genai.types"' in plugin
    assert 'return "bytecode"' in plugin
    assert "nuitka_google_genai_plugin.py" in build
    assert "--user-plugin=" in build
