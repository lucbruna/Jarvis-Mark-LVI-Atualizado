# JARVIS Mark-LVIII — primeira configuracao (venv + dependencias).
# Runs from the installer post-install step OR automatically on first
# launch via iniciar.bat. Idempotent: safe to re-run; steps already done
# are skipped. Uses the bundled wheels (offline) when present.
$ErrorActionPreference = 'Continue'
$app = $PSScriptRoot
Set-Location $app
try {
    New-Item -ItemType Directory -Force (Join-Path $app 'logs') | Out-Null
    Start-Transcript -Path (Join-Path $app 'logs\primeira-configuracao.log') -Append | Out-Null
} catch { }

Write-Host ""
Write-Host "====================================================" -ForegroundColor Cyan
Write-Host "  JARVIS Mark-LVIII — configuracao inicial" -ForegroundColor Cyan
Write-Host "====================================================" -ForegroundColor Cyan
Write-Host ""

# 1) base python: bundled runtime > py launcher 3.12 > py launcher 3.11 > PATH python
$basePy = $null
$runtime = Join-Path $app 'runtime\python.exe'
if (Test-Path $runtime) { $basePy = $runtime }
elseif (Get-Command py -ErrorAction SilentlyContinue) {
    foreach ($v in @('3.12', '3.11', '3.13')) {
        & py -$v -c "exit(0)" 2>$null
        if ($LASTEXITCODE -eq 0) { $basePy = "py -$v"; break }
    }
}
if (-not $basePy) { $basePy = 'python' }
Write-Host "[1/5] Python base: $basePy"

$venvPy = Join-Path $app '.venv\Scripts\python.exe'
$venvPip = Join-Path $app '.venv\Scripts\pip.exe'

# 2) venv
if (-not (Test-Path $venvPy)) {
    Write-Host "[2/5] Criando ambiente virtual (.venv)..."
    if ($basePy -like 'py *') { & py ($basePy.Split(' ')[1]) -m venv (Join-Path $app '.venv') }
    else { & $basePy -m venv (Join-Path $app '.venv') }
    if (-not (Test-Path $venvPy)) { Write-Host "ERRO: nao consegui criar o .venv" -ForegroundColor Red; exit 1 }
} else {
    Write-Host "[2/5] Ambiente virtual ja existe"
}

# 3) pip bootstrap
if (-not (Test-Path $venvPip)) {
    Write-Host "[3/5] Instalando pip..."
    $gp = Join-Path $app 'get-pip.py'
    if (Test-Path $gp) { & $venvPy $gp --no-warn-script-location | Out-Null }
    else { & $venvPy -m ensurepip --upgrade | Out-Null }
} else {
    Write-Host "[3/5] pip ja presente"
}

# 4) dependencies (offline wheels first, online fallback)
Write-Host "[4/5] Instalando dependencias (pode levar alguns minutos)..."
$req = Join-Path $app 'requirements.txt'
$wheels = Join-Path $app 'wheels'
$ok = $false
if (Test-Path $wheels) {
    # sdists in the closure (pyautogui & friends) need setuptools/wheel at
    # build time; offline there is no index to fetch them from, so install
    # them from the bundled wheels first and build without isolation.
    & $venvPy -m pip install --no-index --find-links $wheels setuptools wheel | Out-Null
    & $venvPy -m pip install --no-index --find-links $wheels --no-build-isolation -r $req
    $ok = ($LASTEXITCODE -eq 0)
    if (-not $ok) { Write-Host "  rodas offline falharam — tentando online..." -ForegroundColor Yellow }
}
if (-not $ok) {
    & $venvPy -m pip install -r $req
    $ok = ($LASTEXITCODE -eq 0)
}
if (-not $ok) { Write-Host "ERRO: instalacao de dependencias falhou (verifique sua internet)" -ForegroundColor Red; exit 1 }

# pywin32 registration (Windows desktop features)
$post = Join-Path $app '.venv\Scripts\pywin32_postinstall.py'
if (Test-Path $post) { & $venvPy $post -install | Out-Null }

# 5) Playwright browsers: bundled copy skips the download
$bundled = Join-Path $app 'ms-playwright'
$hasChromium = $false
if (Test-Path $bundled) {
    $hasChromium = [bool](Get-ChildItem $bundled -Directory -Filter 'chromium*' -ErrorAction SilentlyContinue)
}
if ($hasChromium) {
    Write-Host "[5/5] Chromium do Playwright ja incluido no pacote"
} else {
    Write-Host "[5/5] Baixando Chromium do Playwright (uma vez, ~450 MB)..."
    & $venvPy -m playwright install chromium
}

# smoke: imports only, no GUI
Write-Host "Verificando a instalacao..."
& $venvPy -c "import main; print('JARVIS OK: import main concluido')"
if ($LASTEXITCODE -ne 0) { Write-Host "ERRO: a verificacao falhou" -ForegroundColor Red; exit 1 }

Write-Host ""
Write-Host "====================================================" -ForegroundColor Green
Write-Host "  JARVIS configurado e pronto para voar!" -ForegroundColor Green
Write-Host "  Na primeira abertura, cole sua chave Gemini gratuita;" -ForegroundColor Green
Write-Host "  o ladder Free AI (Zen+OpenRouter) pega a autenticacao" -ForegroundColor Green
Write-Host "  do OpenCode CLI automaticamente." -ForegroundColor Green
Write-Host "====================================================" -ForegroundColor Green
