# Build with Nuitka for faster startup and smaller distribution.
# Run from project root: .\scripts\build_nuitka.ps1
$ErrorActionPreference = "Stop"
python -m nuitka --standalone --onefile --low-memory --enable-plugin=pyqt6 `
  --include-package=core --include-package=actions --include-package=plugins `
  --include-package=providers --include-package=memory --include-package=dashboard `
  --include-data-file=core/prompt.txt=core/prompt.txt `
  --include-data-dir=dashboard/static=dashboard/static `
  --include-data-dir=config/i18n=config/i18n `
  --output-dir=dist_nuitka main.py
if ($LASTEXITCODE -ne 0) {
  throw "Nuitka build failed with exit code $LASTEXITCODE"
}
$built = "dist_nuitka\main.exe"
$target = "dist_nuitka\Mark-LVI.exe"
if (-not (Test-Path $built)) {
  throw "Nuitka did not produce the expected executable: $built"
}
if (Test-Path $target) { Remove-Item $target -Force }
Move-Item $built $target
Write-Output "Build complete: $target"
