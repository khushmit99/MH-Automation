@echo off
setlocal enabledelayedexpansion

:: ============================================================
:: MH-Automation -- Portable Windows Setup Script
:: Creates .venv if missing, installs requirements, installs
:: Playwright Chromium, creates folders, and checks OCR tools.
:: Never deletes existing DB, progress, or downloaded PDFs.
:: ============================================================

set "REPO_DIR=%~dp0"
if "!REPO_DIR:~-1!"=="\" set "REPO_DIR=!REPO_DIR:~0,-1!"
cd /d "!REPO_DIR!"

echo ====================================================
echo   MH-Automation -- Portable Setup
echo ====================================================
echo   Repository : !REPO_DIR!
echo ====================================================

python --version >nul 2>&1
if %errorlevel% neq 0 (
    echo ERROR: Python was not found in PATH. Please install Python 3.10+.
    exit /b 1
)

echo [1/5] Ensuring virtual environment (.venv)...
if not exist ".venv\Scripts\python.exe" (
    python -m venv .venv
    if %errorlevel% neq 0 (
        echo ERROR: Failed to create virtual environment .venv
        exit /b 1
    )
    echo   Created .venv
) else (
    echo   Existing .venv found - preserved
)

call ".venv\Scripts\activate.bat"
if %errorlevel% neq 0 (
    echo ERROR: Failed to activate .venv
    exit /b 1
)

echo [2/5] Upgrading pip and installing requirements.txt...
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
if %errorlevel% neq 0 (
    echo ERROR: Failed to install requirements.txt dependencies.
    exit /b 1
)

echo [3/5] Installing Playwright Chromium browser...
python -m playwright install chromium
if %errorlevel% neq 0 (
    echo ERROR: Failed to install Playwright Chromium.
    exit /b 1
)

echo [4/5] Ensuring required directories exist (existing data preserved)...
for %%d in (data downloads logs output screenshots) do (
    if not exist "%%d" (
        mkdir "%%d"
        echo   Created %%d\
    ) else (
        echo   Existing %%d\ preserved
    )
)

echo [5/5] Checking optional OCR dependencies (Tesseract / Poppler)...
where tesseract >nul 2>&1
if %errorlevel% neq 0 (
    if exist "C:\Program Files\Tesseract-OCR\tesseract.exe" (
        echo   Tesseract found at C:\Program Files\Tesseract-OCR\tesseract.exe
    ) else (
        echo   WARNING: Tesseract OCR not found in PATH. Optional OCR fallback will be disabled.
    )
) else (
    echo   Tesseract OCR found in PATH.
)

where pdftoppm >nul 2>&1
if %errorlevel% neq 0 (
    echo   WARNING: Poppler pdftoppm not found in PATH. Optional pdf2image OCR fallback will be disabled.
) else (
    echo   Poppler pdftoppm found in PATH.
)

echo.
echo ====================================================
echo   MH-Automation setup completed successfully!
echo ====================================================
echo   Run full pipeline:  run.bat
echo   Or individual commands inside .venv:
echo     python main.py --test
echo     python main.py --download [--limit 1]
echo     python main.py --validate-pdfs
echo     python main.py --extract
echo     python main.py --pipeline
echo ====================================================
endlocal
