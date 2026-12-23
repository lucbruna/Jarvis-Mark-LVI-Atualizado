@echo off
REM JARVIS Mark LVIII — launcher (venv Python 3.12 criada pelo setup)
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Ambiente nao encontrado. Rode primeiro:  py -3.12 -m venv .venv  ^&  .venv\Scripts\python setup.py
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -u main.py
pause
