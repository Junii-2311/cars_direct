"""
High-throughput CarsDirect scraper using Playwright (async) with concurrency.

Features:
- Async concurrency across pages for speed
- Preserves normalized schema used by selenium_scraper.py
- Header-safe CSV append to output/cars_direct_listings_normalized.csv
- Optional on-the-fly dedupe by listing_id within the run
- Auto-detect total pages from pagination details ("Showing 1 - 24 of N Listings")

Note:
- Install deps first:
    pip install playwright
    python -m playwright install chromium
"""

import asyncio
import csv
import logging
import json
import random
import math
import os
import re
from typing import List, Dict, Optional, Set

from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeoutError


BASE_URL = "https://www.carsdirect.com/used_cars/listings?distance=unlimited"

# Fixed, normalized CSV schema and order (match selenium scraper)
FIELDNAMES = [
    'url', 'listing_id',
    'title', 'trim',
    'price', 'mileage', 'image_url',
    'is_first_owner', 'preferred_seller', 'certified_preowned', 'price_drop',
    'dealer_name', 'dealer_distance_mi', 'dealer_phone',
    'page', 'position'
]


def page_url(n: int) -> str:
    return BASE_URL if n == 1 else f"{BASE_URL}&pageNum={n}"


def ensure_output_dir(path: str) -> None:
    if not os.path.exists(path):
        os.makedirs(path, exist_ok=True)


def read_seen_ids_file(path: str) -> set[str]:
    ids: set[str] = set()
    if os.path.exists(path):
        try:
            with open(path, 'r', encoding='utf-8') as f:
                for line in f:
                    line = line.strip()
                    if line:
                        ids.add(line)
        except Exception as e:
            logging.warning(f"Could not read seen ids file {path}: {e}")
    return ids


def append_lines(path: str, lines: list[str]):
    if not lines:
        return
    ensure_output_dir(os.path.dirname(path) or '.')
    with open(path, 'a', encoding='utf-8') as f:
        for line in lines:
            f.write(f"{line}\n")


def load_state(path: str) -> dict:
    if os.path.exists(path):
        try:
            with open(path, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception as e:
            logging.warning(f"Could not load state file {path}: {e}")
    return {}


def save_state(path: str, state: dict):
    try:
        ensure_output_dir(os.path.dirname(path) or '.')
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
    except Exception as e:
        logging.warning(f"Could not save state to {path}: {e}")


class CSVWriter:
    def __init__(self, output_dir: str = "output", filename: Optional[str] = None):
        ensure_output_dir(output_dir)
        self.output_dir = output_dir
        self.filename = filename or os.path.join(output_dir, "cars_direct_listings_normalized.csv")
        self._lock = asyncio.Lock()

    async def write_rows(self, rows: List[Dict]):
        if not rows:
            return self.filename
        async with self._lock:
            file_exists = os.path.exists(self.filename)
            write_header = not file_exists
            with open(self.filename, 'a', newline='', encoding='utf-8') as f:
                writer = csv.DictWriter(f, fieldnames=FIELDNAMES, extrasaction='ignore')
                if write_header:
                    writer.writeheader()
                writer.writerows(rows)
            logging.info(f"Wrote {len(rows)} rows -> {self.filename}")
        return self.filename


async def block_heavy_resources(page):
    async def route_handler(route):
        req = route.request
        if req.resource_type in {"image", "media", "font", "stylesheet"}:
            return await route.abort()
        return await route.continue_()

    await page.route("**/*", route_handler)


async def extract_total_listings_text(page) -> Optional[str]:
    try:
        el = await page.wait_for_selector(".paginationDetails p", timeout=3000)
        return (await el.text_content()) or None
    except PlaywrightTimeoutError:
        return None


def parse_total_pages(details_text: Optional[str], per_page: int = 24) -> Optional[int]:
    if not details_text:
        return None
    m = re.search(r"of\s*([\d,]+)\s*Listings", details_text, flags=re.IGNORECASE)
    if not m:
        return None
    total = int(m.group(1).replace(",", ""))
    return math.ceil(total / per_page) if total > 0 else None


async def extract_listings_from_page(page, page_num: int) -> List[Dict]:
    # Wait for container
    await page.wait_for_selector(".usedCarListingBlockSet", timeout=15000)

    rows = await page.query_selector_all(".usedCarListingBlockSet .listingRow")
    position = 1
    results: List[Dict] = []

    for row in rows:
        blocks = await row.query_selector_all(".listingBlock")

        # Sort by data-listingindex
        enriched = []
        for b in blocks:
            idx = await b.get_attribute("data-listingindex")
            try:
                order = int(idx or 0)
            except Exception:
                order = 0
            enriched.append((order, b))
        for _, block in sorted(enriched, key=lambda t: t[0]):
            try:
                a_tag = await block.query_selector("a")
                if not a_tag:
                    continue
                href = await a_tag.get_attribute("href")
                listing_id = await a_tag.get_attribute("data-listingid")

                # Title
                title_el = await block.query_selector(".ymmListRowTitle")
                title = (await title_el.text_content()) .strip() if title_el else "Unknown"

                # Trim
                trim_el = await block.query_selector(".ymmListRowTrim")
                trim = (await trim_el.text_content()) .strip() if trim_el else ""

                # Price
                price_el = await block.query_selector(".priceLine")
                price = (await price_el.text_content()) .strip() if price_el else "Unknown"

                # Mileage
                mile_el = await block.query_selector(".mileLine")
                mileage = (await mile_el.text_content()) .strip() if mile_el else "Unknown"

                # Dealer info parse
                dealer_name = ""
                dealer_distance_mi = None
                dealer_phone = ""
                contact = await block.query_selector(".contactBlock")
                if contact:
                    spans = await contact.query_selector_all("span")
                    if spans:
                        # phone last
                        last_text = (await spans[-1].text_content()) or ""
                        dealer_phone = last_text.strip()
                        first_text = (await spans[0].text_content()) or ""
                        first_text = first_text.strip()
                        m = re.search(r"\((\d+)mi\)", first_text)
                        if m:
                            try:
                                dealer_distance_mi = int(m.group(1))
                            except Exception:
                                dealer_distance_mi = None
                            dealer_name = first_text.replace(m.group(0), "").strip()
                        else:
                            dealer_name = first_text

                # Owner (1 Owner?)
                is_first_owner = False
                owner_span = await block.query_selector(".carfaxBlock span")
                if owner_span:
                    owner_text = ((await owner_span.text_content()) or "").strip()
                    if re.search(r"\b1\s*Owner\b", owner_text, re.IGNORECASE):
                        is_first_owner = True

                # Image URL
                image_url = ""
                img = await block.query_selector(".thumbCell img.listingThumb")
                if img:
                    src = (await img.get_attribute("src")) or ""
                    if src.startswith("//"):
                        src = "https:" + src
                    image_url = src

                # Badges
                preferred_seller = bool(await block.query_selector(".specialTagsBlock .preferredCell"))
                certified_preowned = bool(await block.query_selector(".specialTagsBlock .certifiedCell"))
                price_drop = bool(await block.query_selector(".specialTagsBlock .priceCutCell"))

                if href:
                    # Absolute URL if needed
                    if href.startswith("/"):
                        href = "https://www.carsdirect.com" + href
                    results.append({
                        'url': href,
                        'listing_id': listing_id or '',
                        'title': title,
                        'trim': trim,
                        'price': price,
                        'mileage': mileage,
                        'image_url': image_url,
                        'is_first_owner': is_first_owner,
                        'preferred_seller': preferred_seller,
                        'certified_preowned': certified_preowned,
                        'price_drop': price_drop,
                        'dealer_name': dealer_name,
                        'dealer_distance_mi': dealer_distance_mi,
                        'dealer_phone': dealer_phone,
                        'page': page_num,
                        'position': position
                    })
                    position += 1
            except Exception:
                continue

    return results


async def scrape_page(context, n: int) -> List[Dict]:
    # Retry a couple of times in case of transient browser/context issues
    for attempt in range(3):
        page = await context.new_page()
        try:
            await block_heavy_resources(page)
            await page.goto(page_url(n), wait_until="domcontentloaded", timeout=30000)
            rows = await extract_listings_from_page(page, n)
            return rows
        except PlaywrightTimeoutError:
            if attempt == 2:
                return []
        except Exception:
            if attempt == 2:
                return []
        finally:
            try:
                await page.close()
            except Exception:
                pass
        await asyncio.sleep(0.5)
    return []


async def producer_consumer(start_page: int, end_page: int, concurrency: int = 6, dedupe: bool = True,
                            shards: int = 1, shard_index: int = 0, output_file: Optional[str] = None,
                            skip_existing: bool = False, sequential: bool = True,
                            resume: bool = False, state_file: Optional[str] = None,
                            duplicates_log: Optional[str] = None, seen_file: Optional[str] = None,
                            max_retries: int = 3, sleep_ms: int = 0):
    output_dir = "output"
    writer = CSVWriter(output_dir, filename=output_file)
    seen_ids: Set[str] = set()
    sem = asyncio.Semaphore(concurrency)
    state_lock = asyncio.Lock()
    counts = {
        'rows_written': 0,
        'duplicates_skipped': 0,
        'pages_processed': 0,
        'pages_failed': 0,
    }
    state_path = state_file or os.path.join(output_dir, 'scrape_state.json')
    duplicates_log_path = duplicates_log or os.path.join(output_dir, 'duplicates.log')
    seen_ids_path = seen_file or os.path.join(output_dir, 'seen_ids.txt')

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        context = await browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/119.0.0.0 Safari/537.36"
            )
        )

        # Discover total pages if end_page < start_page (use sentinel to mean auto)
        if end_page < start_page:
            p = await context.new_page()
            await block_heavy_resources(p)
            await p.goto(page_url(start_page), wait_until="domcontentloaded")
            details = await extract_total_listings_text(p)
            await p.close()
            total_pages = parse_total_pages(details) or start_page
            end_page = max(end_page, total_pages)

    # Compute the list of pages to fetch (supports sharding)
        page_numbers = list(range(start_page, end_page + 1))
        if shards and shards > 1:
            if shard_index < 0 or shard_index >= shards:
                raise ValueError(f"shard_index must be in [0, {shards-1}] for shards={shards}")
            page_numbers = [n for n in page_numbers if (n - start_page) % shards == shard_index]

        # Seed seen_ids from seen file or CSV output for skip-existing
        if skip_existing:
            seeded = 0
            if os.path.exists(seen_ids_path):
                ids = read_seen_ids_file(seen_ids_path)
                seen_ids.update(ids)
                seeded = len(ids)
            elif os.path.exists(writer.filename):
                try:
                    with open(writer.filename, 'r', newline='', encoding='utf-8') as rf:
                        reader = csv.DictReader(rf)
                        for row in reader:
                            rid = (row.get('listing_id') or '').strip()
                            if rid:
                                seen_ids.add(rid)
                    seeded = len(seen_ids)
                except Exception:
                    pass
            logging.info(f"Seeded {seeded} listing_ids from resume sources")

        # Resume from state file
        if resume:
            st = load_state(state_path)
            if st:
                logging.info(f"Loaded state from {state_path}")
                prev_start = st.get('start_page', start_page)
                prev_end = st.get('end_page', end_page)
                done_pages = set(st.get('pages_done', []))
                # Always skip pages recorded as done when resuming
                page_numbers = [n for n in page_numbers if n not in done_pages]
                counts['rows_written'] = int(st.get('rows_written', 0))
                counts['duplicates_skipped'] = int(st.get('duplicates_skipped', 0))
                counts['pages_processed'] = int(st.get('pages_processed', 0))
                counts['pages_failed'] = int(st.get('pages_failed', 0))
            else:
                logging.info("No prior state found; starting fresh")

        pages_done_set: Set[int] = set()
        failed_pages: list[int] = []

        async def run_one(n: int):
            async with sem:
                logging.info(f"Fetching page {n} -> {page_url(n)}")
                rows = []
                for attempt in range(max_retries):
                    rows = await scrape_page(context, n)
                    if rows:
                        break
                    await asyncio.sleep(0.25 + random.random() * 0.5)
                if not rows:
                    logging.warning(f"Page {n}: no listings found")
                    failed_pages.append(n)
                    counts['pages_failed'] += 1
                    return
                dup_ids: list[str] = []
                if dedupe:
                    unique = []
                    for r in rows:
                        rid = r.get('listing_id') or r.get('url')
                        if rid and rid in seen_ids:
                            dup_ids.append(rid)
                            continue
                        if rid:
                            seen_ids.add(rid)
                        unique.append(r)
                    rows = unique
                if rows:
                    await writer.write_rows(rows)
                    # Persist seen IDs for faster resume
                    new_ids = [r.get('listing_id') or '' for r in rows if (r.get('listing_id') or '')]
                    append_lines(seen_ids_path, new_ids)
                if dup_ids:
                    append_lines(duplicates_log_path, [f"{rid}\tpage={n}" for rid in dup_ids])
                    counts['duplicates_skipped'] += len(dup_ids)
                # Update state and counts
                pages_done_set.add(n)
                counts['pages_processed'] += 1
                counts['rows_written'] += len(rows)
                st = {
                    'start_page': start_page,
                    'end_page': end_page,
                    'pages_done': sorted(list(pages_done_set)),
                    'rows_written': counts['rows_written'],
                    'duplicates_skipped': counts['duplicates_skipped'],
                    'pages_processed': counts['pages_processed'],
                    'pages_failed': counts['pages_failed'],
                }
                async with state_lock:
                    save_state(state_path, st)
                if sleep_ms and sequential:
                    await asyncio.sleep(sleep_ms / 1000.0)

        if sequential:
            for n in page_numbers:
                await run_one(n)
        else:
            tasks = [asyncio.create_task(run_one(n)) for n in page_numbers]
            await asyncio.gather(*tasks)
        # Retry failed pages once
        if failed_pages:
            logging.info(f"Retrying failed pages once: {failed_pages}")
            retry = failed_pages.copy()
            failed_pages.clear()
            for n in retry:
                await run_one(n)
        await context.close()
        await browser.close()
        logging.info(
            f"Finished. Pages processed: {counts['pages_processed']}; Rows written: {counts['rows_written']}; "
            f"Duplicates skipped: {counts['duplicates_skipped']} | State: {state_path} | "
            f"Seen IDs: {seen_ids_path} | Duplicates log: {duplicates_log_path}"
        )


async def main_async(start: int = 1, end: int = -1, concurrency: int = 6, dedupe: bool = True,
                     shards: int = 1, shard_index: int = 0, output: Optional[str] = None,
                     skip_existing: bool = False, sequential: bool = True,
                     resume: bool = False, state_file: Optional[str] = None,
                     duplicates_log: Optional[str] = None, seen_file: Optional[str] = None,
                     max_retries: int = 3, sleep_ms: int = 0):
    """
    Run scraper.
    - start: start page number
    - end: end page number; if < start, auto-detect total pages from pagination details
    - concurrency: number of pages to fetch concurrently
    - dedupe: in-run dedupe by listing_id
    """
    await producer_consumer(start, end, concurrency, dedupe, shards, shard_index, output,
                            skip_existing, sequential, resume, state_file,
                            duplicates_log, seen_file, max_retries, sleep_ms)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Async Playwright CarsDirect scraper")
    parser.add_argument("--start", type=int, default=1, help="Start page (default: 1)")
    parser.add_argument("--end", type=int, default=-1, help="End page; if < start, auto-detect (default: -1)")
    parser.add_argument("--concurrency", type=int, default=6, help="Concurrent pages (default: 6)")
    parser.add_argument("--no-dedupe", action="store_true", help="Disable in-run dedupe")
    parser.add_argument("--shards", type=int, default=1, help="Total number of shards (processes) (default: 1)")
    parser.add_argument("--shard-index", type=int, default=0, help="This process shard index [0..shards-1] (default: 0)")
    parser.add_argument("--output", type=str, default=None, help="Custom output CSV path (default: output/cars_direct_listings_normalized.csv)")
    parser.add_argument("--skip-existing", action="store_true", help="Seed seen_ids from existing output file for resume")
    parser.add_argument("--concurrent", action="store_true", help="Process pages concurrently instead of sequentially")
    parser.add_argument("--log-level", type=str, default="INFO", help="Logging level (DEBUG, INFO, WARNING, ERROR)")
    parser.add_argument("--log-file", type=str, default=None, help="Optional log file path")
    parser.add_argument("--resume", action="store_true", help="Resume from state file and continue remaining pages")
    parser.add_argument("--state-file", type=str, default=None, help="Path to state file (default: output/scrape_state.json)")
    parser.add_argument("--duplicates-log", type=str, default=None, help="Path to duplicates log (default: output/duplicates.log)")
    parser.add_argument("--seen-file", type=str, default=None, help="Path to seen IDs file (default: output/seen_ids.txt)")
    parser.add_argument("--max-retries", type=int, default=3, help="Max retries per page (default: 3)")
    parser.add_argument("--sleep-ms", type=int, default=0, help="Sleep milliseconds between pages (sequential only)")
    args = parser.parse_args()

    # Configure logging
    level = getattr(logging, (args.log_level or "INFO").upper(), logging.INFO)
    logging.basicConfig(level=level, format='%(asctime)s %(levelname)s %(message)s', datefmt='%Y-%m-%d %H:%M:%S')
    if args.log_file:
        fh = logging.FileHandler(args.log_file, encoding='utf-8')
        fh.setLevel(level)
        fh.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
        logging.getLogger('').addHandler(fh)

    sequential = not args.concurrent
    logging.info("Starting CarsDirect scrape")
    asyncio.run(main_async(args.start, args.end, args.concurrency, dedupe=not args.no_dedupe,
                           shards=args.shards, shard_index=args.shard_index, output=args.output,
                           skip_existing=args.skip_existing, sequential=sequential,
                           resume=args.resume, state_file=args.state_file,
                           duplicates_log=args.duplicates_log, seen_file=args.seen_file,
                           max_retries=args.max_retries, sleep_ms=args.sleep_ms))
