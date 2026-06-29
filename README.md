# 🗺️ Map-Business

Google Maps business lead extractor — a desktop web app that scrapes business listings from Google Maps with parallel async extraction, optional website crawling for email/WhatsApp, and Excel/CSV/JSON export.

## Architecture

```
Phase 1 (single page)      Phase 2 (N parallel)        Phase 3 (integrated)
┌──────────────┐      ┌─────────────────┐      ┌──────────────┐
│ Search+scroll │ ──▶  │ Worker 1 ▸ extract │      │ aiohttp fast  │
│ Collect URLs  │      │ Worker 2 ▸ extract │ ──▶  │ email/WA      │
│               │      │ Worker 3 ▸ extract │      │ (10x faster)  │
│               │      │ Worker 4 ▸ extract │      │ ↓ fallback    │
└──────────────┘      └─────────────────┘      │ Playwright    │
                                               └──────────────┘
```

## Features

- **📍 Geolocation spoofing** — browser context overrides GPS
- **🔍 Multi-keyword** — batch search across categories
- **⚡ Parallel extraction** — configurable concurrency (1-8 workers)
- **📧 Email discovery** — visits websites, extracts email via regex
- **💬 WhatsApp extraction** — detects `wa.me/` and API links
- **📊 Export** — formatted Excel, CSV, JSON
- **⏸️ Stop/Resume** — SQLite-backed job persistence
- **🛡️ Anti-detection** — random UA/viewport/delay, stealth scripts

## Quick Start

```bash
# Install
pip install -r requirements.txt
playwright install chromium

# Run
python app.py
# Opens http://127.0.0.1:8081
```

## Tech Stack

| Layer | Technology |
|-------|-----------|
| Browser automation | Playwright (async API) |
| Web server | Flask |
| Parallelism | asyncio + Semaphore |
| Website scraping | aiohttp (fast) / Playwright (fallback) |
| Storage | SQLite (WAL mode) |
| Export | openpyxl (Excel), csv, json |

## Project Structure

```
google-maps-scraper/
├── app.py              # Flask web server + REST API
├── scraper.py          # Async parallel scraping engine
├── database.py         # SQLite persistence (jobs, businesses)
├── exporter.py         # Excel/CSV/JSON export
├── templates/
│   └── index.html      # Dark-themed web UI
├── static/
│   └── style.css       # Stylesheet
├── requirements.txt
├── run.bat             # Windows launcher
└── run.sh              # macOS/Linux launcher
```
