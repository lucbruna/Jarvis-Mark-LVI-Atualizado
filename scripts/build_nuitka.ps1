# Build with Nuitka for faster startup and smaller distribution.
# Run from project root: .\scripts\build_nuitka.ps1
$ErrorActionPreference = "Stop"
python -m nuitka --standalone --onefile --enable-plugin=pyqt6 `
  --include-package=core --include-package=actions --include-package=plugins `
  --include-package=providers --include-package=memory --include-package=dashboard `
  --output-dir=dist_nuitka main.py
# O instalador Inno Setup espera dist_nuitka\Mark-LVI.exe.
$built = "dist_nuitka\main.exe"
$target = "dist_nuitka\Mark-LVI.exe"
if (Test-Path $built) {
  if (Test-Path $target) { Remove-Item $target -Force }
  Move-Item $built $target
}
Write-Output "Build complete: $target"
