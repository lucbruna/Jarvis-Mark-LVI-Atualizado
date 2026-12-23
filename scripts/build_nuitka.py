"""Build script for Nuitka. Run: python scripts/build_nuitka.py"""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
args = [
    sys.executable, "-m", "nuitka",
    "--standalone", "--onefile",
    "--enable-plugin=pyqt6",
    "--include-package=core", "--include-package=actions",
    "--include-package=plugins", "--include-package=providers",
    "--include-package=memory", "--include-package=dashboard",
    "--include-data-file=core/prompt.txt=core/prompt.txt",
    "--include-data-dir=dashboard/static=dashboard/static",
    "--include-data-dir=config/i18n=config/i18n",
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
