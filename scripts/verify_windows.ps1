<#
.SYNOPSIS
  Read-only Windows diagnostic for the MARK LVI checklist.
.DESCRIPTION
  Collects hardware, OS, audio/video devices, privacy permissions, Python
  dependencies and project file evidence. Changes nothing, installs nothing.
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\verify_windows.ps1
#>
param([string] $OutFile = "")

$ErrorActionPreference = "Continue"
$lines = New-Object System.Collections.Generic.List[string]
function Add-Line([string] $s) { $lines.Add($s); Write-Output $s }

Add-Line "=== MARK LVI - Diagnostico Windows ($(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')) ==="
Add-Line ""
Add-Line "--- Sistema ---"
$os = Get-CimInstance Win32_OperatingSystem
Add-Line "OS: $($os.Caption) $($os.Version) (Build $($os.BuildNumber))"
$principal = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
$elev = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
Add-Line "Usuario: $env:USERNAME | Sessao elevada: $elev"
$up = (Get-Date) - $os.LastBootUpTime
Add-Line ("Uptime: {0}d {1}h {2}m" -f $up.Days, $up.Hours, $up.Minutes)

Add-Line ""
Add-Line "--- Hardware ---"
$cpu = Get-CimInstance Win32_Processor | Select-Object -First 1
Add-Line "CPU: $($cpu.Name) | Nucleos: $($cpu.NumberOfCores) | Threads: $($cpu.NumberOfLogicalProcessors)"
Add-Line ("RAM total: {0:N1} GB | Livre: {1:N1} GB" -f ($os.TotalVisibleMemorySize / 1MB), ($os.FreePhysicalMemory / 1MB))
Get-CimInstance Win32_VideoController | ForEach-Object {
    $vram = if ($_.AdapterRAM) { [math]::Round($_.AdapterRAM / 1GB, 2) } else { 'n/d' }
    Add-Line "GPU: $($_.Name) | VRAM: $vram GB | Driver: $($_.DriverVersion)"
}

Add-Line ""
Add-Line "--- Dispositivos de audio e video ---"
Get-CimInstance Win32_PnPEntity | Where-Object { $_.Name -match 'Microfone|Microphone|Alto-falante|Speaker|Camara|Camera|Webcam' } |
    Select-Object -ExpandProperty Name -Unique | ForEach-Object { Add-Line "Dispositivo: $_" }

Add-Line ""
Add-Line "--- Privacidade (permissões de microfone/camera) ---"
foreach ($key in @(
    'HKCU:\Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone',
    'HKCU:\Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\webcam')) {
    $name = Split-Path $key -Leaf
    try {
        $v = (Get-ItemProperty -Path $key -ErrorAction Stop).Value
        Add-Line "$name : $v"
    } catch {
        Add-Line "$name : nao disponivel"
    }
}

Add-Line ""
Add-Line "--- Python e dependencias ---"
$py = (Get-Command python -ErrorAction SilentlyContinue)
if ($py) {
    Add-Line "python: $(& python --version 2>&1) [$($py.Source)]"
    $pyCheck = @'
import importlib.metadata as m
d = {str(x.metadata["Name"]).lower(): x.version for x in m.distributions()}
pkgs = "PyQt6 numpy opencv-python cryptography httpx google-genai fastapi pytest Pillow psutil mediapipe faster-whisper".split()
for p in pkgs:
    print("  " + p + ": " + d.get(p.lower(), "nao instalado"))
'@
    $pyCheck | & python - 2>&1 | ForEach-Object { Add-Line "$_" }
} else {
    Add-Line "python: nao encontrado no PATH"
}

Add-Line ""
Add-Line "--- Arquivos do projeto ---"
foreach ($p in @('main.py','ui.py','config\api_keys.json','config\.jarvis.key','memory\long_term.json','dist_nuitka\Mark-LVI.exe')) {
    $full = Join-Path (Get-Location) $p
    if (Test-Path $full) {
        $fi = Get-Item $full
        $size = $fi.Length
        $date = $fi.LastWriteTime.ToString('yyyy-MM-dd')
        Add-Line ("OK     {0} ({1} bytes, {2})" -f $p, $size, $date)
    } else {
        Add-Line "AUSENTE $p"
    }
}
$backups = @(Get-ChildItem 'config\backups\*.enc' -ErrorAction SilentlyContinue)
Add-Line "Backups cifrados de configuracao: $($backups.Count) (max. 5)"

Add-Line ""
Add-Line "--- Checklist fisico pendente (executar manualmente) ---"
Add-Line "[ ] Abrir o app e falar: microfone captou e resposta falada foi ouvida"
Add-Line "[ ] Testar webcam, gestos e reconhecimento facial no HUD"
Add-Line "[ ] Testar Ctrl+Shift+M (HUD compacto), Ctrl+Shift+J (ULTRA) e Ctrl+Shift+C (cameras IP)"
Add-Line "[ ] Testar abertura de programas e portao de permissoes / UAC"
Add-Line "[ ] Testar instalacao limpa, atualizacao sobre versao anterior e desinstalacao"
Add-Line "[ ] Uso prolongado (30 min): observar CPU, RAM e estabilidade"
Add-Line "[ ] Testar chamada real a Gemini / provedor configurado e fallback de TTS"

if ($OutFile) {
    $lines | Set-Content -Path $OutFile -Encoding UTF8
    Add-Line "Relatorio salvo em: $OutFile"
}
