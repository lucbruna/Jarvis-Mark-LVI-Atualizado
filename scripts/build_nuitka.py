"""Build script for Nuitka. Run: python scripts/build_nuitka.py"""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUTPUT = ROOT / "dist_nuitka"
BUILT = OUTPUT / "main.exe"
TARGET = OUTPUT / "Mark-LVI.exe"

args = [
    sys.executable, "-m", "nuitka",
    "--standalone", "--onefile",
    # MSVC previously exhausted its compiler heap on google.genai.types.c.
    # Use Visual Studio clang-cl instead; --low-memory keeps compilation serial.
    "--low-memory",
    "--clang",
    # CI is non-interactive: allow Nuitka to fetch required build tools (e.g. Dependency Walker).
    "--assume-yes-for-downloads",
    "--enable-plugin=pyqt6",
    # Qt's Python modules can be present while native multimedia backend DLLs
    # are absent. Include the backend category so QMediaPlayer can create a sink.
    "--include-qt-plugins=multimedia",
    "--include-module=PyQt6.QtMultimedia",
    "--include-module=PyQt6.QtMultimediaWidgets",
    "--include-package=core", "--include-package=actions",
    "--include-package=plugins", "--include-package=providers",
    "--include-package=memory", "--include-package=dashboard",
    "--include-data-file=core/prompt.txt=core/prompt.txt",
    "--include-data-file=core/face_model.obj=core/face_model.obj",
    "--include-data-dir=dashboard/static=dashboard/static",
    "--include-data-dir=config/i18n=config/i18n",
    "--output-dir=dist_nuitka",
    str(ROOT / "main.py"),
]
print("Running:", " ".join(args), flush=True)
subprocess.run(args, check=True, cwd=str(ROOT))

# Fail the build instead of reporting success when Nuitka did not create the
# executable expected by the Inno Setup installer.
if not BUILT.is_file():
    raise FileNotFoundError(f"Nuitka did not produce the expected executable: {BUILT}")

TARGET.unlink(missing_ok=True)
BUILT.replace(TARGET)
if not TARGET.is_file() or TARGET.stat().st_size == 0:
    raise RuntimeError(f"Packaged executable is missing or empty: {TARGET}")

print(f"Build complete: {TARGET.relative_to(ROOT)} ({TARGET.stat().st_size:,} bytes)")
