@echo off
echo ============================================================
echo   Google Maps Scraper - Starting...
echo ============================================================
echo.

cd /d "%~dp0"

:: Check Python
python --version >nul 2>&1
if %errorlevel% neq 0 (
    echo [ERROR] Python is not installed or not in PATH.
    echo Please install Python 3.9+ from https://python.org
    pause
    exit /b 1
)

:: Check/install dependencies
echo [1/3] Checking dependencies...
pip install -r requirements.txt -q 2>nul
if %errorlevel% neq 0 (
    echo [WARN] pip install had issues, trying with --user...
    pip install -r requirements.txt --user -q
)

:: Install Playwright browsers
echo [2/3] Installing Playwright Chromium...
playwright install chromium 2>nul
if %errorlevel% neq 0 (
    echo [WARN] playwright install failed. Run manually: playwright install chromium
)

:: Start the app
echo [3/3] Starting web app...
echo.
python app.py %*
pause
