# Build the Inno Setup payload for JARVIS Mark-LVIII Atualizado.
# Assembles installer\payload\ = project source (clean) + embedded CPython
# 3.12 + offline wheels + Playwright Chromium, ready for ISCC to compress.
# Run:  powershell -ExecutionPolicy Bypass -File .\build_installer.ps1
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$payload = Join-Path $root 'installer\payload'
$assets = Join-Path $env:TEMP 'opencode\installer-assets'

Write-Host "== JARVIS installer payload build ==" -ForegroundColor Cyan
if (Test-Path $payload) { Remove-Item $payload -Recurse -Force }
New-Item -ItemType Directory -Force $payload | Out-Null
New-Item -ItemType Directory -Force $assets | Out-Null

# 1) assets: embeddable CPython + get-pip (downloaded once, cached)
# Full CPython layout from NuGet (the embeddable zip lacks the venv module —
# measured). First version that downloads wins.
$nugetZip = $null
foreach ($v in @('3.12.10', '3.12.4')) {
    $cand = Join-Path $assets "python-nuget-$v.zip"
    if (-not (Test-Path $cand)) {
        Invoke-WebRequest "https://www.nuget.org/api/v2/package/python/$v" -OutFile $cand
    }
    if ((Get-Item $cand).Length -gt 1000000) { $nugetZip = $cand; break }
}
if (-not $nugetZip) { throw "nao consegui baixar o Python 3.12 (NuGet)" }
$getpip = Join-Path $assets 'get-pip.py'
if (-not (Test-Path $getpip)) {
    Invoke-WebRequest 'https://bootstrap.pypa.io/get-pip.py' -OutFile $getpip
}

# 2) clean source copy (never secrets, venvs or runtime state)
Write-Host "== copiando o projeto (limpo) =="
$rc = robocopy $root $payload /E /NFL /NDL /NJH /NJS `
    /XD .git .venv __pycache__ Output installer dist build logs reports downloads screenshots
if ($LASTEXITCODE -gt 7) { throw "robocopy falhou ($LASTEXITCODE)" }

# Purge user secrets + runtime state deterministically. (Robocopy /XF with
# path-qualified patterns silently does not match — learned the hard way:
# an earlier payload shipped api_keys.json. Deleting by explicit path and
# then VERIFYING absence is the only trustworthy version.)
Write-Host "== purgando segredos/dados do usuario do payload =="
$purgeFiles = @('config\api_keys.json', 'config\.residential_key',
                'config\residential_cameras.json', 'config\residential_events.json',
                'memory\routines.json', 'memory\cache.json', 'memory\long_term.json')
foreach ($rel in $purgeFiles) {
    $p = Join-Path $payload $rel
    if (Test-Path $p) { Remove-Item $p -Force }
}
foreach ($relDir in @('config\faces', 'config\certs', 'config\backups', 'config\whatsapp_web', 'memory\tasks')) {
    $p = Join-Path $payload $relDir
    if (Test-Path $p) { Remove-Item $p -Recurse -Force }
}
Get-ChildItem $payload -Recurse -File -Include 'token*.json', 'client_secret*.json', '*credentials*.json', '*.db' |
    Remove-Item -Force -ErrorAction SilentlyContinue
$leaked = @($purgeFiles | Where-Object { Test-Path (Join-Path $payload $_) })
if ($leaked) { throw "payload CONTAMINADO, abortando: $($leaked -join ', ')" }
Write-Host "  payload limpo verificado"

# 3) embedded runtime
Write-Host "== runtime Python 3.12 completo (layout NuGet) =="
$stage = Join-Path $assets 'nuget-stage'
if (Test-Path $stage) { Remove-Item $stage -Recurse -Force }
Expand-Archive $nugetZip -DestinationPath $stage -Force
New-Item -ItemType Directory -Force (Join-Path $payload 'runtime') | Out-Null
Copy-Item (Join-Path $stage 'tools\*') (Join-Path $payload 'runtime') -Recurse -Force
Copy-Item $getpip (Join-Path $payload 'get-pip.py') -Force

# 4) offline wheels for everything in requirements.txt
Write-Host "== baixando wheels (offline install) — pode demorar =="
$py = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path $py)) { $py = 'py' }
$wheelArgs = @('-m', 'pip', 'download', '-r', (Join-Path $root 'requirements.txt'),
               'setuptools', 'wheel',
               '-d', (Join-Path $payload 'wheels'))
if ($py -eq 'py') { & py -3.12 @wheelArgs } else { & $py @wheelArgs }
if ($LASTEXITCODE -ne 0) { throw "pip download falhou ($LASTEXITCODE)" }

# 5) Playwright Chromium (the installed browsers on this machine)
Write-Host "== copiando Chromium do Playwright =="
$pwSrc = Join-Path $env:LOCALAPPDATA 'ms-playwright'
$pwDst = Join-Path $payload 'ms-playwright'
New-Item -ItemType Directory -Force $pwDst | Out-Null
$copied = 0
if (Test-Path $pwSrc) {
    foreach ($prefix in @('chromium-', 'chromium_headless_shell-')) {
        $newest = Get-ChildItem $pwSrc -Directory |
            Where-Object { $_.Name -like "$prefix*" } |
            Sort-Object Name -Descending | Select-Object -First 1
        if ($newest) {
            Copy-Item $newest.FullName (Join-Path $pwDst $newest.Name) -Recurse -Force
            $copied++
            Write-Host "  $($newest.Name) (mais recente — versoes antigas fora do instalador)"
        }
    }
}
if ($copied -eq 0) { Write-Warning "nenhum Chromium encontrado em $pwSrc — a primeira configuracao vai baixa-lo" }

# 6) report
$size = (Get-ChildItem $payload -Recurse -File | Measure-Object Length -Sum).Sum
Write-Host ("== payload pronto: {0} MB em {1}" -f [math]::Round($size/1MB,1), $payload) -ForegroundColor Green
