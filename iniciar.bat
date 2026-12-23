@echo off
REM JARVIS Mark-LVIII Atualizado - launcher
REM First run (installed by the Inno Setup installer, or a fresh clone):
REM creates .venv and installs all dependencies automatically.
cd /d "%~dp0"
if exist "ms-playwright" set "PLAYWRIGHT_BROWSERS_PATH=%~dp0ms-playwright"
if not exist ".venv\Scripts\python.exe" (
  echo.
  echo ============================================================
  echo   Primeira configuracao do JARVIS...
  echo   Criando ambiente e instalando tudo. Nao feche esta janela.
  echo ============================================================
  echo.
  powershell -ExecutionPolicy Bypass -File "%~dp0primeira-configuracao.ps1"
  if not exist ".venv\Scripts\python.exe" (
    echo.
    echo A configuracao falhou. Verifique sua internet e tente de novo.
    pause
    exit /b 1
  )
)
".venv\Scripts\python.exe" -u main.py
pause
