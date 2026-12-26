from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_installer_ships_runtime_discovered_actions_and_plugins():
    installer = (ROOT / "installer" / "marklvi.iss").read_text(encoding="utf-8")
    slash = chr(92)
    assert "actions" + slash + "*" in installer
    assert "plugins" + slash + "*" in installer
    assert 'DestDir: "{app}' + slash + 'actions"' in installer
    assert 'DestDir: "{app}' + slash + 'plugins"' in installer


def test_nuitka_includes_qt_multimedia_backend():
    build = (ROOT / "scripts" / "build_nuitka.py").read_text(encoding="utf-8")
    assert '"--include-qt-plugins=multimedia"' in build
    assert '"--include-module=PyQt6.QtMultimedia"' in build
    assert '"--include-module=PyQt6.QtMultimediaWidgets"' in build


def test_packaged_runtime_uses_executable_directory_for_dynamic_modules():
    main = (ROOT / "main.py").read_text(encoding="utf-8")
    action_loader = (ROOT / "core" / "action_loader.py").read_text(encoding="utf-8")
    plugin_loader = (ROOT / "core" / "plugin_loader.py").read_text(encoding="utf-8")
    assert '_base_dir = BASE_DIR' in main
    assert '_base = BASE_DIR' in main
    assert 'or "__compiled__" in globals()' in main
    assert 'package_path.append(str(actions_dir))' in action_loader
    assert 'package_path.append(str(plugins_dir))' in plugin_loader


def test_missing_gemini_key_is_a_configuration_state_not_keyerror():
    main = (ROOT / "main.py").read_text(encoding="utf-8")
    assert 'config.get("gemini_api_key")' in main
    assert "Gemini API key is not configured" in main
    assert 'self.ui.write_log("SYS: Gemini key detected — connecting.")' in main


def test_packaged_wake_word_installer_uses_compatible_python():
    wake = (ROOT / "core" / "wake_word.py").read_text(encoding="utf-8")
    assert "import shutil" in wake
    assert "shutil.which(\"py\")" in wake
    assert 'candidates.append([launcher, "-3.11-64", "-m", "pip"])' in wake
    assert "Python 3.11 (64-bit)" in wake
    assert '"--only-binary=:all:"' in wake
    assert '"--target", str(target), "openwakeword"' in wake
    assert 'return root / "MarkLVI" / "optional-python"' in wake
    assert "sys.path.insert(0, value)" in wake
    assert "from openwakeword.model import Model" in wake
