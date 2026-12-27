from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_packaged_wake_word_installer_uses_compatible_python():
    wake = (ROOT / "core" / "wake_word.py").read_text(encoding="utf-8", errors="ignore")
    assert "import shutil" in wake
    assert 'shutil.which("py")' in wake
    assert 'candidates.append([launcher, "-3.11-64", "-m", "pip"])' in wake
    assert "Python 3.11 (64-bit)" in wake
    assert '"--only-binary=:all:"' in wake
    assert '"--target", str(target), "openwakeword"' in wake
    assert 'return root / "MarkLVI" / "optional-python"' in wake
    assert "sys.path.insert(0, value)" in wake
    assert "from openwakeword.model import Model" in wake
