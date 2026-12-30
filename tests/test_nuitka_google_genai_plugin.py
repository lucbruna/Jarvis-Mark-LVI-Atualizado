"""Regression coverage for Nuitka's large-module bytecode workaround."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_large_generated_modules_are_kept_as_bundled_bytecode():
    plugin = (ROOT / "scripts" / "nuitka_google_genai_plugin.py").read_text(
        encoding="utf-8"
    )
    build = (ROOT / "scripts" / "build_nuitka.py").read_text(encoding="utf-8")

    assert '"google.genai.types"' in plugin
    assert '"yt_dlp.extractor.lazy_extractors"' in plugin
    assert "_BYTECODE_MODULES" in plugin
    assert 'return "bytecode"' in plugin
    assert "nuitka_google_genai_plugin.py" in build
    assert "--user-plugin=" in build
