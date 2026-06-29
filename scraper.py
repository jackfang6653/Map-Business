"""
Google Maps Scraper — Async Playwright engine with parallel extraction.

Architecture:
  Phase 1 (single page):   Search → scroll → collect result place URLs
  Phase 2 (parallel):      Navigate directly to each place URL, extract details
                           Concurrency limited by asyncio.Semaphore
  Phase 3 (integrated):    Website visit for email/WhatsApp via aiohttp (fast)
                           with optional Playwright fallback

Speed improvements over the sequential version:
  - Direct URL navigation instead of click-and-wait for each result
  - N concurrent detail extractions (configurable, default 4)
  - aiohttp for website email scraping (~10x faster than Playwright per site)
"""

import re
import time
import random
import asyncio
import logging
from urllib.parse import quote, urljoin
from typing import Optional, Callable

from playwright.async_api import async_playwright, TimeoutError as PwTimeout

from database import Database

logger = logging.getLogger(__name__)

# ── Regex patterns ─────────────────────────────────────────────────

EMAIL_PATTERN = re.compile(
    r'[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}',
    re.IGNORECASE
)

WHATSAPP_PATTERNS = [
    re.compile(r'wa\.me/(\+?\d[\d\s\-().]{6,20})', re.IGNORECASE),
    re.compile(r'api\.whatsapp\.com/send\?phone=(\+?\d[\d\s\-().]{6,20})', re.IGNORECASE),
    re.compile(r'whatsapp[:\s]*(\+?\d[\d\s\-().]{6,20})', re.IGNORECASE),
]

PHONE_PATTERN = re.compile(r'(\+?\d[\d\s\-().]{6,20})')

# ── Anti-detection ─────────────────────────────────────────────────

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
]

VIEWPORTS = [
    {"width": 1280, "height": 900},
    {"width": 1366, "height": 768},
    {"width": 1440, "height": 900},
    {"width": 1920, "height": 1080},
]

STEALTH_SCRIPT = """
    Object.defineProperty(navigator, 'webdriver', { get: () => false });
    Object.defineProperty(navigator, 'plugins', { get: () => [1, 2, 3, 4, 5] });
    Object.defineProperty(navigator, 'languages', { get: () => ['en-US', 'en'] });
    window.chrome = { runtime: {} };
"""


async def arandom_delay(min_s: float = 0.3, max_s: float = 1.5):
    """Async random sleep."""
    await asyncio.sleep(random.uniform(min_s, max_s))


# ── Main Scraper ────────────────────────────────────────────────────

class GoogleMapsScraper:
    """Async parallel Google Maps scraper."""

    def __init__(
        self,
        db: Database,
        job_id: str,
        location: str,
        keyword: str,
        max_results: int = 200,
        extract_email: bool = True,
        extract_whatsapp: bool = True,
        extract_website: bool = True,
        concurrency: int = 4,
        headless: bool = True,
        on_progress: Optional[Callable] = None,
        on_log: Optional[Callable] = None,
    ):
        self.db = db
        self.job_id = job_id
        self.location = location
        self.keyword = keyword
        self.max_results = max_results
        self.extract_email = extract_email
        self.extract_whatsapp = extract_whatsapp
        self.extract_website = extract_website
        self.concurrency = max(1, min(concurrency, 8))
        self.headless = headless
        self.on_progress = on_progress
        self.on_log = on_log

        self._stop_requested = False
        self._scraped_count = 0
        self._browser = None
        self._context = None

    def _log(self, msg: str):
        logger.info(f"[{self.job_id}] {msg}")
        if self.on_log:
            self.on_log(msg)

    def _check_stop(self) -> bool:
        if self._stop_requested:
            return True
        # Periodically check DB for external stop
        if self._scraped_count % 5 == 0:
            job = self.db.get_job(self.job_id)
            if job and job["status"] in ("stopped", "paused"):
                self._stop_requested = True
                return True
        return False

    def stop(self):
        self._stop_requested = True
        self.db.update_job(self.job_id, status="stopped")

    # ── Public entry point (sync wrapper, called from a thread) ────

    def run(self):
        """Synchronous entry point. Runs the async pipeline via asyncio.run()."""
        try:
            self.db.update_job(self.job_id, status="running")
            self._log(
                f"Starting: location='{self.location}' keyword='{self.keyword}' "
                f"max={self.max_results} concurrency={self.concurrency}"
            )
            asyncio.run(self._run_async())
        except Exception as e:
            logger.exception(f"Scraper error: {e}")
            self.db.update_job(self.job_id, status="error", error_message=str(e))
            self._log(f"Error: {e}")

    # ── Async pipeline ─────────────────────────────────────────────

    async def _run_async(self):
        async with async_playwright() as p:
            browser = await p.chromium.launch(
                headless=self.headless,
                args=[
                    "--disable-blink-features=AutomationControlled",
                    "--disable-dev-shm-usage",
                    "--no-sandbox",
                    "--disable-web-security",
                    "--disable-features=IsolateOrigins,site-per-process",
                ],
            )
            self._browser = browser

            context = await browser.new_context(
                viewport=random.choice(VIEWPORTS),
                user_agent=random.choice(USER_AGENTS),
                geolocation={"latitude": 35.6762, "longitude": 139.6503},
                permissions=["geolocation"],
                locale="en-US",
                timezone_id="Asia/Tokyo",
            )
            await context.add_init_script(STEALTH_SCRIPT)
            self._context = context

            # ═══════════════════════════════════════════════════════
            # Phase 1: Collect result URLs from search
            # ═══════════════════════════════════════════════════════
            page = await context.new_page()
            try:
                result_urls = await self._phase1_collect(page)
            finally:
                await page.close()

            if not result_urls:
                self._log("No results found — try a different location/keyword")
                self.db.update_job(self.job_id, status="completed", progress=0, total_found=0)
                return

            self._log(f"Phase 1 done: {len(result_urls)} result URLs collected")

            # ═══════════════════════════════════════════════════════
            # Phase 2: Parallel detail extraction
            # ═══════════════════════════════════════════════════════
            self._log(f"Phase 2: extracting details with {self.concurrency} workers...")

            sem = asyncio.Semaphore(self.concurrency)
            seen_place_ids = set()
            lock = asyncio.Lock()

            async def worker(idx: int, url: str):
                if self._stop_requested:
                    return
                async with sem:
                    if self._check_stop():
                        return
                    try:
                        data = await self._phase2_extract(context, url)
                        if not data or not data.get("name"):
                            return

                        # Dedup
                        pid = data.get("place_id", "")
                        async with lock:
                            if pid and pid in seen_place_ids:
                                return
                            if pid:
                                seen_place_ids.add(pid)

                        # Phase 3: website email/WhatsApp
                        if data.get("website") and (self.extract_email or self.extract_whatsapp):
                            web_data = await self._phase3_website(data["website"])
                            if self.extract_email and web_data.get("email"):
                                data["email"] = web_data["email"]
                            if self.extract_whatsapp and web_data.get("whatsapp"):
                                data["whatsapp"] = web_data["whatsapp"]
                            if not data.get("phone") and web_data.get("phone"):
                                data["phone"] = web_data["phone"]

                        # Save
                        saved = self.db.save_business(self.job_id, data)
                        if saved:
                            async with lock:
                                self._scraped_count += 1
                                c = self._scraped_count
                            self._log(f"  ✅ [{c}] {data.get('name')} — {data.get('phone', 'N/A')}")
                            self.db.update_job(self.job_id, progress=c, total_found=c)
                            if self.on_progress:
                                self.on_progress(c, data)
                    except Exception as e:
                        logger.warning(f"Worker error for {url}: {e}")

            # Create tasks for all URLs
            tasks = [worker(i, url) for i, url in enumerate(result_urls)]
            # Process in batches to avoid overwhelming the event loop
            await asyncio.gather(*tasks, return_exceptions=True)

            self.db.update_job(
                self.job_id,
                status="completed",
                progress=self._scraped_count,
                total_found=self._scraped_count,
            )
            self._log(f"Completed: {self._scraped_count} businesses scraped")

    # ── Phase 1: Collect result URLs ───────────────────────────────

    async def _phase1_collect(self, page) -> list[str]:
        """Search and scroll to collect place URLs from the results feed."""
        search_query = f"{self.keyword} {self.location}"
        search_url = f"https://www.google.com/maps/search/{quote(search_query)}"
        self._log(f"Searching: {search_url}")

        await page.goto(search_url, wait_until="domcontentloaded", timeout=30000)
        await arandom_delay(2, 4)

        # Handle consent
        await self._handle_consent_async(page)

        # Wait for results feed
        try:
            await page.wait_for_selector('[role="feed"]', timeout=20000)
        except PwTimeout:
            self._log("⚠ Feed not found, trying fallback...")
            await asyncio.sleep(5)

        collected_urls = []
        seen = set()
        scroll_attempts = 0
        max_scroll = 80

        while len(collected_urls) < self.max_results and scroll_attempts < max_scroll:
            if self._check_stop():
                break

            # Extract result links from the current view
            links = await page.query_selector_all('a[href*="/maps/place/"]')
            for link in links:
                href = await link.get_attribute("href")
                if href and "/maps/place/" in href and href not in seen:
                    seen.add(href)
                    collected_urls.append(href)
                    if len(collected_urls) >= self.max_results:
                        break

            # Scroll feed
            await self._scroll_feed_async(page)
            scroll_attempts += 1
            await arandom_delay(0.8, 1.5)

            if scroll_attempts % 10 == 0:
                self._log(f"  Collected {len(collected_urls)} URLs so far...")

        self._log(f"Phase 1 complete: {len(collected_urls)} unique place URLs")
        return collected_urls[:self.max_results]

    # ── Phase 2: Extract details from a place page ─────────────────

    async def _phase2_extract(self, context, url: str) -> dict:
        """Navigate to a place page and extract business details."""
        page = await context.new_page()
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=20000)
            await asyncio.sleep(1.0)  # Let the info panel render

            data = {}

            # Name
            try:
                name_el = await page.query_selector('h1')
                if name_el:
                    data["name"] = ((await name_el.text_content()) or "").strip()
            except Exception:
                pass

            # Category
            try:
                cat_els = await page.query_selector_all('button[jsaction*="pane.rating.category"]')
                if not cat_els:
                    cat_els = await page.query_selector_all('[jsaction*="pane.rating.category"]')
                cats = []
                for el in cat_els:
                    t = ((await el.text_content()) or "").strip()
                    if t and t not in cats:
                        cats.append(t)
                data["category"] = ", ".join(cats[:3])
            except Exception:
                pass

            # Rating
            try:
                rating_el = await page.query_selector('[aria-label*="stars"]')
                if not rating_el:
                    rating_el = await page.query_selector('span[aria-label*="stars"]')
                if rating_el:
                    rt = (await rating_el.get_attribute("aria-label")) or (await rating_el.text_content()) or ""
                    m = re.search(r'(\d[.\d]*)', rt)
                    if m:
                        data["rating"] = float(m.group(1))
            except (ValueError, Exception):
                pass

            # Review count
            try:
                rev_el = await page.query_selector('button[jsaction*="pane.reviewChart.moreReviews"] span')
                if not rev_el:
                    rev_el = await page.query_selector('[aria-label*="reviews"]')
                if rev_el:
                    rt = ((await rev_el.text_content()) or "").strip().replace(",", "")
                    m = re.search(r'(\d[\d,]*)', rt)
                    if m:
                        data["review_count"] = int(m.group(1).replace(",", ""))
            except (ValueError, Exception):
                pass

            # Address
            try:
                addr_el = await page.query_selector('button[data-item-id*="address"]')
                if addr_el:
                    data["address"] = ((await addr_el.text_content()) or "").strip()
            except Exception:
                pass

            # Phone
            try:
                phone_el = await page.query_selector('button[data-item-id*="phone"]')
                if not phone_el:
                    phone_els = await page.query_selector_all('button[aria-label*="Phone"]')
                    phone_el = phone_els[0] if phone_els else None
                if phone_el:
                    raw = ((await phone_el.text_content()) or "").strip()
                    data["phone"] = re.sub(
                        r'^(Phone|Call|Tel)[:：\s]*', '', raw, flags=re.IGNORECASE
                    ).strip()
            except Exception:
                pass

            # Website
            try:
                web_el = await page.query_selector('a[data-item-id*="authority"]')
                if not web_el:
                    web_el = await page.query_selector('a[aria-label*="Website"]')
                if not web_el:
                    web_el = await page.query_selector('a[href*="google.com/url?q="]')
                if web_el:
                    data["website"] = ((await web_el.get_attribute("href")) or "").strip()
            except Exception:
                pass

            # Opening hours
            try:
                hours_el = await page.query_selector('[aria-label*="Hours"]')
                if not hours_el:
                    hours_el = await page.query_selector('div[aria-label*="hours" i]')
                if hours_el:
                    data["opening_hours"] = ((await hours_el.text_content()) or "").strip()
            except Exception:
                pass

            # Plus code
            try:
                plus_el = await page.query_selector('button[data-item-id*="plus"]')
                if plus_el:
                    data["plus_code"] = ((await plus_el.text_content()) or "").strip()
            except Exception:
                pass

            # Coordinates from URL
            m = re.search(r'@(-?\d+\.\d+),(-?\d+\.\d+)', await page.evaluate("() => window.location.href"))
            if m:
                data["latitude"] = float(m.group(1))
                data["longitude"] = float(m.group(2))

            # Place ID from URL
            m2 = re.search(r'place/([^/]+)', await page.evaluate("() => window.location.href"))
            if m2:
                data["place_id"] = m2.group(1)

        except Exception as e:
            logger.warning(f"Phase2 extract error for {url}: {e}")
            data = {}
        finally:
            await page.close()

        return data

    # ── Phase 3: Website email / WhatsApp extraction ───────────────

    async def _phase3_website(self, url: str) -> dict:
        """Visit website and extract email, WhatsApp, phone.
        Uses aiohttp first (fast), falls back to Playwright for JS-heavy sites.
        """
        result = {"email": "", "whatsapp": "", "phone": ""}
        if not url or not url.startswith("http"):
            return result

        # ── Try aiohttp first (fast, no browser overhead) ─────────
        try:
            import aiohttp
            headers = {
                "User-Agent": random.choice(USER_AGENTS),
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.5",
            }
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=12),
                headers=headers,
            ) as session:
                async with session.get(url, allow_redirects=True, ssl=False) as resp:
                    if resp.status == 200:
                        html = await resp.text(errors="ignore")
                        result = self._parse_html_for_contacts(html, url)

                        # If email already found, return immediately
                        if result.get("email") and result.get("whatsapp"):
                            return result

                        # Try contact page if no email yet
                        if not result.get("email"):
                            contact_urls = self._find_contact_links(html, url)
                            for cu in contact_urls[:2]:
                                try:
                                    async with session.get(cu, allow_redirects=True, ssl=False) as cr:
                                        if cr.status == 200:
                                            ch = await cr.text(errors="ignore")
                                            cr_data = self._parse_html_for_contacts(ch, cu)
                                            if cr_data.get("email"):
                                                result["email"] = cr_data["email"]
                                            if cr_data.get("whatsapp"):
                                                result["whatsapp"] = cr_data["whatsapp"]
                                            if result.get("email"):
                                                break
                                except Exception:
                                    continue
        except ImportError:
            pass  # aiohttp not installed, fall through to Playwright
        except Exception as e:
            logger.debug(f"aiohttp fetch failed for {url}: {e}")

        # ── Fallback: Playwright for JS-heavy sites ────────────────
        if not result.get("email") and self._context:
            try:
                page = await self._context.new_page()
                try:
                    await page.goto(url, wait_until="domcontentloaded", timeout=12000)
                    await asyncio.sleep(1.5)
                    html = await page.text_content("body") or ""
                    pw_result = self._parse_html_for_contacts(html, url)
                    if pw_result.get("email"):
                        result["email"] = pw_result["email"]
                    if pw_result.get("whatsapp"):
                        result["whatsapp"] = pw_result["whatsapp"]
                    if not result.get("phone") and pw_result.get("phone"):
                        result["phone"] = pw_result["phone"]

                    # Try contact page
                    if not result.get("email"):
                        contact_links = await page.query_selector_all(
                            'a[href*="contact" i], a[href*="about" i]'
                        )
                        for cl in contact_links[:2]:
                            href = await cl.get_attribute("href")
                            if href:
                                if href.startswith("/"):
                                    href = urljoin(url, href)
                                cp = await self._context.new_page()
                                try:
                                    await cp.goto(href, wait_until="domcontentloaded", timeout=8000)
                                    await asyncio.sleep(1.0)
                                    ch = await cp.text_content("body") or ""
                                    cr2 = self._parse_html_for_contacts(ch, href)
                                    if cr2.get("email"):
                                        result["email"] = cr2["email"]
                                        break
                                except Exception:
                                    pass
                                finally:
                                    await cp.close()
                finally:
                    await page.close()
            except Exception as e:
                logger.debug(f"Playwright fallback failed for {url}: {e}")

        return result

    def _parse_html_for_contacts(self, html: str, base_url: str = "") -> dict:
        """Extract email, WhatsApp, phone from raw HTML string."""
        result = {"email": "", "whatsapp": "", "phone": ""}

        if self.extract_email:
            emails = EMAIL_PATTERN.findall(html)
            filtered = [
                e for e in emails
                if not any(x in e.lower() for x in ('.png', '.jpg', '.svg', '.gif', 'example', 'test@', 'your@', 'user@'))
            ]
            if filtered:
                result["email"] = filtered[0]

        if self.extract_whatsapp:
            for pat in WHATSAPP_PATTERNS:
                m = pat.search(html)
                if m:
                    result["whatsapp"] = m.group(1).strip()
                    break

        if not result.get("whatsapp") and self.extract_whatsapp:
            for m in PHONE_PATTERN.finditer(html):
                clean = m.group(1).strip().replace(" ", "").replace("-", "").replace("(", "").replace(")", "")
                if len(clean) >= 8 and not clean.startswith("0.0"):
                    result["phone"] = m.group(1).strip()
                    break

        return result

    def _find_contact_links(self, html: str, base_url: str) -> list[str]:
        """Extract contact/about page URLs from HTML."""
        urls = []
        # Simple regex for href in <a> tags
        link_pat = re.compile(r'href=["\']([^"\']*(?:contact|about)[^"\']*)["\']', re.IGNORECASE)
        for m in link_pat.finditer(html):
            href = m.group(1)
            if href.startswith("/"):
                href = urljoin(base_url, href)
            if href.startswith("http"):
                urls.append(href)
        return urls[:3]

    # ── Async UI helpers ───────────────────────────────────────────

    async def _handle_consent_async(self, page):
        """Handle cookie consent dialog."""
        try:
            await asyncio.sleep(2)
            for sel in [
                'button[aria-label*="Accept"]',
                'button[aria-label*="Reject"]',
                'button:has-text("Accept all")',
                'button:has-text("Reject all")',
                '#L2AGLb',
            ]:
                try:
                    btn = await page.wait_for_selector(sel, timeout=2000)
                    if btn:
                        await btn.click()
                        await arandom_delay(1, 2)
                        return
                except PwTimeout:
                    continue
        except Exception:
            pass

    async def _scroll_feed_async(self, page):
        """Scroll the results feed."""
        try:
            await page.evaluate("""
                (() => {
                    const feed = document.querySelector('[role="feed"]');
                    if (feed) {
                        feed.scrollTop = feed.scrollHeight;
                    }
                    window.scrollBy(0, 600);
                })()
            """)
            await asyncio.sleep(random.uniform(0.6, 1.2))
        except Exception:
            pass
