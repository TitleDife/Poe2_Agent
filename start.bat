@echo off
rem PoE2 Build Advisor launcher
chcp 65001 >nul
set PYTHONUTF8=1
cd /d "%~dp0"
if not exist ".venv\Scripts\activate.bat" (
  echo .venv not found - see README to install
  pause
  exit /b 1
)
call ".venv\Scripts\activate.bat"
python -m poe2_advisor %*
if errorlevel 1 pause
