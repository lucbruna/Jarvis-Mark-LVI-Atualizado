"""Build script for Nuitka. Run: python scripts/build_nuitka.py"""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
args = [
    sys.executable, "-m", "nuitka",
    # GitHub Actions is non-interactive; let Nuitka fetch required build tools (e.g. Dependency Walker).
    "--assume-yes-for-downloads",
    # Large generated modules can exceed MSVC heap limits on hosted runners.
    # Nuitka low-memory mode serializes C compilation and reduces peak memory use.
    "--low-memory",
    # Keep oversized generated modules (Google GenAI types and yt-dlp lazy extractors)
    # bundled as bytecode; compiling them can exhaust MSVC's C compiler heap.
    f"--user-plugin={ROOT / 'scripts' / 'nuitka_google_genai_plugin.py'}",
    "--standalone", "--onefile",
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
    "--include-data-dir=config/i18n=config/i18n",
    # Dashboard serves these HTML files at runtime; include them in Nuitka onefile.
    "--include-data-dir=dashboard/static=dashboard/static",
    "--output-dir=dist_nuitka",
    str(ROOT / "main.py"),
]
print("Running:", " ".join(args))
subprocess.run(args, check=True, cwd=str(ROOT))
# O instalador Inno Setup espera dist_nuitka\Mark-LVI.exe.
built = ROOT / "dist_nuitka" / "main.exe"
target = ROOT / "dist_nuitka" / "Mark-LVI.exe"
if built.exists():
    target.unlink(missing_ok=True)
    built.replace(target)
print(f"Build complete: {target.relative_to(ROOT)}")
