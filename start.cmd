@echo off
setlocal
cd /d "%~dp0" || exit /b 1
if not exist ".venv\Scripts\python.exe" (
    python -m venv .venv || goto failed
)
".venv\Scripts\python.exe" -B -c "import pywinauto; assert pywinauto.__version__ == '0.6.9'" >nul 2>&1
if errorlevel 1 (
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto failed
)
".venv\Scripts\python.exe" -B main.py %*
if errorlevel 1 goto failed
exit /b 0

:failed
echo Check Python 3.10+, Tk and the installation messages above.
pause
exit /b 1
