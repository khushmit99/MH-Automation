@echo off
setlocal enabledelayedexpansion

:: ============================================================
:: MH-Automation -- Portable Windows Runner
:: Activates .venv and runs the full documented pipeline
:: (or passes through any custom CLI flags, e.g. --test).
:: ============================================================

set "REPO_DIR=%~dp0"
if "!REPO_DIR:~-1!"=="\" set "REPO_DIR=!REPO_DIR:~0,-1!"
cd /d "!REPO_DIR!"

if exist ".venv\Scripts\activate.bat" (
    call ".venv\Scripts\activate.bat"
) else (
    echo WARNING: .venv not found. Using system Python (run setup.bat first for isolated venv).
)

if "%~1"=="" (
    echo Running full MH-Automation pipeline: python main.py --pipeline
    python main.py --pipeline
) else (
    echo Running: python main.py %*
    python main.py %*
)

endlocal
