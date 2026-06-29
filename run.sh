#!/usr/bin/env bash
# Google Maps Scraper — Launcher for macOS & Linux
set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

echo "============================================================"
echo "  Google Maps Scraper - Starting..."
echo "============================================================"
echo ""

# Check Python
if ! command -v python3 &> /dev/null && ! command -v python &> /dev/null; then
    echo "[ERROR] Python 3 is not installed."
    exit 1
fi

PYTHON=$(command -v python3 || command -v python)

# Install dependencies
echo "[1/3] Installing Python dependencies..."
$PYTHON -m pip install -r requirements.txt -q 2>/dev/null || \
    $PYTHON -m pip install -r requirements.txt --user -q

# Install Playwright Chromium
echo "[2/3] Installing Playwright Chromium..."
$PYTHON -m playwright install chromium 2>/dev/null || \
    echo "[WARN] playwright install failed. Run: playwright install chromium"

# Start the app
echo "[3/3] Starting web app..."
echo ""
$PYTHON app.py "$@"
