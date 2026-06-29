"""
Google Maps Scraper — Flask Web Application

Provides a web UI for configuring and running Google Maps scraping jobs.
Runs locally as a desktop application.

Usage:
    python app.py              # Starts on http://127.0.0.1:8081
    python app.py --port 3000  # Custom port
    python app.py --no-open    # Don't open browser automatically
"""

import sys
import json
import threading
import time
import webbrowser
from pathlib import Path

from flask import Flask, render_template, request, jsonify, send_file, Response

from database import Database
from scraper import GoogleMapsScraper
from exporter import Exporter


app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = 16 * 1024 * 1024  # 16MB

db = Database()
exporter = Exporter()

# Track active scraper instances: {job_id: scraper}
_active_scrapers: dict = {}
_scraper_threads: dict = {}


# ── Helpers ────────────────────────────────────────────────────────

def _run_scraper_in_thread(job_id: str, location: str, keyword: str,
                           max_results: int, extract_email: bool,
                           extract_whatsapp: bool, extract_website: bool,
                           concurrency: int = 4):
    """Run the scraper in a background thread."""
    scraper = GoogleMapsScraper(
        db=db,
        job_id=job_id,
        location=location,
        keyword=keyword,
        max_results=max_results,
        extract_email=extract_email,
        extract_whatsapp=extract_whatsapp,
        extract_website=extract_website,
        concurrency=concurrency,
        headless=True,
    )
    _active_scrapers[job_id] = scraper
    try:
        scraper.run()
    finally:
        _active_scrapers.pop(job_id, None)
        _scraper_threads.pop(job_id, None)


# ── Routes: UI ─────────────────────────────────────────────────────

@app.route('/')
def index():
    """Serve the main web UI."""
    return render_template('index.html')


# ── Routes: API — Jobs ─────────────────────────────────────────────

@app.route('/api/jobs', methods=['GET'])
def list_jobs():
    """List recent jobs."""
    jobs = db.get_jobs(limit=50)
    # Add business count per job
    for job in jobs:
        job['business_count'] = db.count_businesses(job['id'])
    return jsonify(jobs)


@app.route('/api/jobs', methods=['POST'])
def create_job():
    """Create and start a new scraping job."""
    data = request.get_json() or {}

    location = (data.get('location') or '').strip()
    keywords_raw = (data.get('keywords') or data.get('keyword') or '').strip()

    if not location:
        return jsonify({'error': 'Location is required'}), 400
    if not keywords_raw:
        return jsonify({'error': 'At least one keyword is required'}), 400

    # Support multiple keywords (comma or newline separated)
    keywords = [k.strip() for k in keywords_raw.replace('\n', ',').split(',') if k.strip()]
    if not keywords:
        return jsonify({'error': 'No valid keywords found'}), 400

    max_results = int(data.get('max_results', 200))
    max_results = max(10, min(1000, max_results))

    concurrency = int(data.get('concurrency', 4))
    concurrency = max(1, min(8, concurrency))

    extract_email = bool(data.get('extract_email', True))
    extract_whatsapp = bool(data.get('extract_whatsapp', True))
    extract_website = bool(data.get('extract_website', True))

    job_ids = []

    for keyword in keywords:
        job_id = db.create_job(
            location=location,
            keyword=keyword,
            max_results=max_results,
            extract_email=extract_email,
            extract_whatsapp=extract_whatsapp,
            extract_website=extract_website,
        )
        job_ids.append(job_id)

        # Start scraper in background thread
        thread = threading.Thread(
            target=_run_scraper_in_thread,
            args=(job_id, location, keyword, max_results, extract_email, extract_whatsapp, extract_website, concurrency),
            daemon=True,
        )
        _scraper_threads[job_id] = thread
        thread.start()

    return jsonify({
        'job_ids': job_ids,
        'message': f'Started {len(job_ids)} job(s)',
    })


@app.route('/api/jobs/<job_id>', methods=['GET'])
def get_job(job_id):
    """Get a single job's status."""
    job = db.get_job(job_id)
    if not job:
        return jsonify({'error': 'Job not found'}), 404
    job['business_count'] = db.count_businesses(job_id)
    return jsonify(job)


@app.route('/api/jobs/<job_id>/stop', methods=['POST'])
def stop_job(job_id):
    """Stop a running job."""
    scraper = _active_scrapers.get(job_id)
    if scraper:
        scraper.stop()
        return jsonify({'message': 'Stop requested'})
    else:
        # Mark as stopped in DB even if scraper not in memory
        db.update_job(job_id, status='stopped')
        return jsonify({'message': 'Job marked as stopped'})


@app.route('/api/jobs/<job_id>', methods=['DELETE'])
def delete_job(job_id):
    """Delete a job and its data."""
    # Stop if running
    scraper = _active_scrapers.get(job_id)
    if scraper:
        scraper.stop()
        time.sleep(0.5)

    db.delete_job(job_id)
    return jsonify({'message': 'Job deleted'})


# ── Routes: API — Results ──────────────────────────────────────────

@app.route('/api/jobs/<job_id>/results', methods=['GET'])
def get_results(job_id):
    """Get paginated results for a job."""
    offset = int(request.args.get('offset', 0))
    limit = int(request.args.get('limit', 500))
    businesses = db.get_businesses(job_id, offset=offset, limit=limit)
    total = db.count_businesses(job_id)
    return jsonify({
        'businesses': businesses,
        'total': total,
        'offset': offset,
        'limit': limit,
    })


# ── Routes: API — Export ───────────────────────────────────────────

@app.route('/api/jobs/<job_id>/export/<format>', methods=['GET'])
def export_results(job_id, format):
    """Export results as Excel, CSV, or JSON."""
    businesses = db.get_businesses_for_export(job_id)

    if not businesses:
        return jsonify({'error': 'No results to export'}), 404

    job = db.get_job(job_id)
    keyword = (job.get('keyword') or 'results').replace(' ', '_')
    location = (job.get('location') or '').replace(' ', '_')

    if format == 'excel' or format == 'xlsx':
        bio = exporter.to_excel_bytes(businesses)
        filename = f"{keyword}_{location}.xlsx"
        return send_file(
            bio,
            mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            as_attachment=True,
            download_name=filename,
        )

    elif format == 'csv':
        bio = exporter.to_csv_bytes(businesses)
        filename = f"{keyword}_{location}.csv"
        return send_file(
            bio,
            mimetype='text/csv',
            as_attachment=True,
            download_name=filename,
        )

    elif format == 'json':
        json_str = json.dumps(businesses, ensure_ascii=False, indent=2, default=str)
        bio = __import__('io').BytesIO()
        bio.write(json_str.encode('utf-8'))
        bio.seek(0)
        filename = f"{keyword}_{location}.json"
        return send_file(
            bio,
            mimetype='application/json',
            as_attachment=True,
            download_name=filename,
        )

    else:
        return jsonify({'error': f'Unsupported format: {format}'}), 400


# ── Routes: API — Progress stream (SSE) ────────────────────────────

@app.route('/api/jobs/<job_id>/stream')
def stream_progress(job_id):
    """Server-Sent Events stream for real-time progress updates."""
    def generate():
        last_progress = -1
        while True:
            job = db.get_job(job_id)
            if not job:
                yield f"data: {json.dumps({'error': 'Job not found'})}\n\n"
                break

            progress = job.get('progress', 0)
            total_found = job.get('total_found', 0)
            status = job.get('status', 'pending')

            if progress != last_progress:
                last_progress = progress
                yield f"data: {json.dumps({'progress': progress, 'total_found': total_found, 'status': status})}\n\n"

            if status in ('completed', 'error', 'stopped'):
                yield f"data: {json.dumps({'progress': progress, 'total_found': total_found, 'status': status})}\n\n"
                break

            time.sleep(0.5)

    return Response(generate(), mimetype='text/event-stream')


# ── Main ───────────────────────────────────────────────────────────

def main():
    import argparse
    parser = argparse.ArgumentParser(description='Google Maps Scraper Web App')
    parser.add_argument('--port', type=int, default=8081, help='Port to listen on')
    parser.add_argument('--host', default='127.0.0.1', help='Host to bind to')
    parser.add_argument('--no-open', action='store_true', help='Do not open browser')
    parser.add_argument('--debug', action='store_true', help='Enable debug mode')
    args = parser.parse_args()

    url = f"http://{args.host}:{args.port}"

    if not args.no_open:
        def _open_browser():
            time.sleep(1.0)
            webbrowser.open(url)
        threading.Thread(target=_open_browser, daemon=True).start()

    print(f"""
╔══════════════════════════════════════════════════════════════╗
║          🗺️  Google Maps Scraper                              ║
║                                                              ║
║  Web UI:  {url:<50s} ║
║                                                              ║
║  Press Ctrl+C to stop the server                             ║
╚══════════════════════════════════════════════════════════════╝
""")
    app.run(host=args.host, port=args.port, debug=args.debug, threaded=True)


if __name__ == '__main__':
    main()
