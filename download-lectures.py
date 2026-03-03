#!/usr/bin/env python3
"""Batch-download Mediasite lectures from CU Boulder class capture."""

import argparse
import json
import os
import re
import subprocess
import sys
import time

from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

SESSION_DIR = os.path.join(os.path.dirname(__file__), ".session")


def login_sso(page, username, password):
    """Handle CU Boulder SSO (fedauth.colorado.edu) login flow."""
    print("Waiting for SSO login page...")
    page.wait_for_url("**/fedauth.colorado.edu/**", timeout=30000)

    page.fill('input[name="j_username"], input[name="username"], input#username', username)
    page.fill('input[name="j_password"], input[name="password"], input#password', password)
    page.click('button[type="submit"], input[type="submit"]')

    # Wait for redirect back to Mediasite
    print("Logging in, waiting for redirect...")
    page.wait_for_url("**classcapture.colorado.edu/**", timeout=60000)
    print("SSO login successful.")


def get_authenticated_context(playwright, headed, username, password, catalog_url):
    """Return a browser context with a valid session.

    Reuses saved session from a previous login if available,
    otherwise performs a fresh SSO login and saves the session.
    """
    if os.path.exists(os.path.join(SESSION_DIR, "state.json")):
        print("Restoring saved session...")
        browser = playwright.chromium.launch(headless=not headed)
        context = browser.new_context(storage_state=os.path.join(SESSION_DIR, "state.json"))
        page = context.new_page()

        # Test if session is still valid
        page.goto(catalog_url, timeout=30000, wait_until="domcontentloaded")
        time.sleep(2)

        if "fedauth.colorado.edu" not in page.url:
            print("Saved session is still valid.")
            return browser, context, page

        print("Saved session expired, logging in again...")
        page.close()
        context.close()
        browser.close()

    # Fresh login
    browser = playwright.chromium.launch(headless=not headed)
    context = browser.new_context()
    page = context.new_page()

    print(f"Navigating to: {catalog_url}")
    page.goto(catalog_url)
    login_sso(page, username, password)

    # Save session state for reuse
    os.makedirs(SESSION_DIR, exist_ok=True)
    context.storage_state(path=os.path.join(SESSION_DIR, "state.json"))
    print("Session saved for next run.")

    return browser, context, page


def scrape_presentation_ids(page, base_url):
    """Extract presentation IDs from a Mediasite Channel/Catalog page.

    Mediasite Channel pages load presentations dynamically via API calls.
    We intercept those responses and also scan the DOM for presentation GUIDs.
    """
    presentation_ids = set()

    # Strategy 1: Look for direct Play links in <a> tags
    all_links = page.eval_on_selector_all(
        "a[href]",
        "els => els.map(e => e.href)",
    )
    for link in all_links:
        m = re.search(r"/Mediasite/Play/([a-f0-9]{32,})", link, re.IGNORECASE)
        if m:
            presentation_ids.add(m.group(1))

    if presentation_ids:
        print(f"Found {len(presentation_ids)} presentations from Play links.")
        return sorted(presentation_ids)

    # Strategy 2: Search the page HTML for presentation GUIDs
    html = page.content()

    guid_pattern = r'["\'/](?:Play|Presentation)[/\w]*[/"]([a-f0-9]{32}(?:[a-f0-9]{0,8}))'
    for m in re.finditer(guid_pattern, html, re.IGNORECASE):
        presentation_ids.add(m.group(1))

    data_pattern = r'data-(?:presentation|id|mediasiteid)\s*=\s*["\']([a-f0-9]{20,})["\']'
    for m in re.finditer(data_pattern, html, re.IGNORECASE):
        presentation_ids.add(m.group(1))

    if presentation_ids:
        print(f"Found {len(presentation_ids)} presentations from page HTML.")
        return sorted(presentation_ids)

    # Strategy 3: Look for clickable presentation elements and extract from JS data
    js_data = page.evaluate("""() => {
        const results = [];
        document.querySelectorAll('[data-mediasiteid], [data-presentationid], [id*="presentation"]').forEach(el => {
            const id = el.getAttribute('data-mediasiteid') || el.getAttribute('data-presentationid') || el.id;
            if (id) results.push(id);
        });
        document.querySelectorAll('.thumbnail, .card, .presentation, [class*="presentation"], [class*="Presentation"]').forEach(el => {
            const onclick = el.getAttribute('onclick') || '';
            const match = onclick.match(/[a-f0-9]{32,}/i);
            if (match) results.push(match[0]);
        });
        return results;
    }""")
    for item in js_data:
        clean = re.sub(r'[^a-f0-9]', '', item.lower())
        if len(clean) >= 32:
            presentation_ids.add(clean[:40])

    if presentation_ids:
        print(f"Found {len(presentation_ids)} presentations from DOM elements.")
        return sorted(presentation_ids)

    # Strategy 4: Last resort — dump debug info
    print("No presentation IDs found.")
    title = page.title()
    print(f"  Page title: {title}")
    print(f"  Page URL: {page.url}")
    page.screenshot(path="debug_page.png")
    print("  Saved debug_page.png for inspection.")

    return sorted(presentation_ids)


def scrape_lecture_links(page, base_url):
    """Get all lecture Play URLs, paginating through all channel pages."""
    base_match = re.match(r'(https?://[^/]+)', base_url)
    if not base_match:
        print("Could not determine base URL.")
        return []
    site_base = base_match.group(1)

    all_ids = set()
    page_num = 0

    while True:
        print(f"\n--- Page {page_num + 1} ---")

        # Give dynamic content time to load
        time.sleep(5)

        # Scroll down to trigger lazy loading
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        time.sleep(2)

        ids = scrape_presentation_ids(page, base_url)
        new_ids = set(ids) - all_ids

        if not new_ids:
            print(f"No new presentations on this page. Done paginating.")
            break

        all_ids.update(new_ids)
        print(f"  {len(new_ids)} new, {len(all_ids)} total presentations so far.")

        # Try to go to next page
        next_clicked = False

        # Look for a "next" button/link
        next_selectors = [
            'a[aria-label*="Next" i]',
            'a[title*="Next" i]',
            'button[aria-label*="Next" i]',
            '[class*="next" i]',
            'a.next',
            '.pagination a:last-child',
            'a[rel="next"]',
        ]
        for sel in next_selectors:
            try:
                el = page.query_selector(sel)
                if el and el.is_visible():
                    el.click()
                    print(f"  Clicked next page ({sel})")
                    time.sleep(2)
                    next_clicked = True
                    break
            except Exception:
                continue

        # Fallback: look for pagination links with incrementing page numbers
        if not next_clicked:
            all_links = page.eval_on_selector_all(
                "a[href]",
                "els => els.map(e => e.href)",
            )
            # Channel pagination pattern: .../browse/null/most-recent/null/{page_num}/null
            next_page_pattern = re.compile(
                r'/browse/[^/]*/[^/]*/[^/]*/' + str(page_num + 1) + r'/[^/]*$'
            )
            for link in all_links:
                if next_page_pattern.search(link):
                    print(f"  Navigating to next page: {link}")
                    page.goto(link, wait_until="domcontentloaded")
                    next_clicked = True
                    break

        if not next_clicked:
            print("  No next page found. Done paginating.")
            break

        page_num += 1

    play_urls = [f"{site_base}/Mediasite/Play/{pid}" for pid in sorted(all_ids)]
    print(f"\nFound {len(play_urls)} total lecture(s) across all pages.")
    return play_urls


PLAY_SELECTORS = [
    'button.play-button',
    'button[aria-label*="Play"]',
    'button[title*="Play"]',
    '.vjs-big-play-button',
    '.play-icon',
    '[class*="play-button"]',
    '[class*="PlayButton"]',
    'video',
    '#PlayButton',
    '.player-overlay',
    '[role="button"][aria-label*="play" i]',
]


def click_play(page):
    """Try to click the play button on a Mediasite player page."""
    for sel in PLAY_SELECTORS:
        try:
            el = page.query_selector(sel)
            if el and el.is_visible():
                el.click()
                return sel
        except Exception:
            continue
    # Fallback: click the player area itself
    try:
        player = page.query_selector('video, .media-player, #PlayerContainer, [id*="player" i], [class*="player" i]')
        if player:
            player.click()
            return "player-area"
    except Exception:
        pass
    return None


def capture_manifests_parallel(context, lecture_urls, timeout_ms=30000):
    """Open all lecture pages at once, click play, and collect manifests."""
    manifests = {}  # url -> manifest_url
    pages = []

    def make_listener(url):
        def on_request(request):
            req_url = request.url
            if "manifest" in req_url.lower() and "m3u8" in req_url.lower():
                manifests[url] = req_url
        return on_request

    # Open all tabs
    print(f"Opening {len(lecture_urls)} lecture tabs...")
    for url in lecture_urls:
        page = context.new_page()
        page.on("request", make_listener(url))
        pages.append((url, page))

    # Navigate all tabs
    for url, page in pages:
        try:
            page.goto(url, timeout=60000, wait_until="domcontentloaded")
        except Exception as e:
            print(f"  Warning loading {url}: {e}")

    # Wait for players to initialize
    print("Waiting for players to initialize...")
    time.sleep(5)

    # Click play on all tabs that haven't auto-started
    for url, page in pages:
        if url not in manifests:
            try:
                sel = click_play(page)
                if sel:
                    print(f"  Clicked play on {url.split('/')[-1]} ({sel})")
            except Exception:
                pass

    # Wait for manifests to come in
    print("Waiting for manifests...")
    deadline = time.time() + timeout_ms / 1000
    while len(manifests) < len(lecture_urls) and time.time() < deadline:
        time.sleep(1)
        print(f"  {len(manifests)}/{len(lecture_urls)} manifests captured...", end="\r")

    print(f"\nCaptured {len(manifests)}/{len(lecture_urls)} manifests.")

    # Close all tabs
    for _, page in pages:
        try:
            page.close()
        except Exception:
            pass

    # Return manifests in original order
    result = []
    for url in lecture_urls:
        if url in manifests:
            result.append(manifests[url])
        else:
            print(f"  Missing manifest: {url.split('/')[-1]}")
    return result


def download_with_ytdlp(manifests, output_dir):
    """Download each manifest URL using yt-dlp."""
    os.makedirs(output_dir, exist_ok=True)
    for i, url in enumerate(manifests, 1):
        print(f"\nDownloading {i}/{len(manifests)}...")
        cmd = [
            "yt-dlp",
            "--no-check-certificates",
            "-o", os.path.join(output_dir, f"lecture_{i:03d}.%(ext)s"),
            url,
        ]
        subprocess.run(cmd)


def main():
    parser = argparse.ArgumentParser(description="Download Mediasite lectures via Playwright")
    parser.add_argument("catalog_url", help="Mediasite catalog/course page URL")
    parser.add_argument("--output", "-o", default="downloads", help="Output directory (default: downloads)")
    parser.add_argument("--headed", action="store_true", help="Run browser in headed mode for debugging")
    parser.add_argument("--skip-download", action="store_true", help="Only capture manifests, skip yt-dlp download")
    parser.add_argument("--timeout", type=float, default=30, help="Seconds to wait for manifests (default: 30)")
    args = parser.parse_args()

    load_dotenv()
    username = os.getenv("CU_USER")
    password = os.getenv("CU_PASS")
    if not username or not password:
        print("Error: Set CU_USER and CU_PASS in .env file.", file=sys.stderr)
        sys.exit(1)

    with sync_playwright() as p:
        browser, context, page = get_authenticated_context(
            p, args.headed, username, password, args.catalog_url
        )

        # Navigate to catalog page and scrape
        print("Navigating to catalog page...")
        page.goto(args.catalog_url, wait_until="domcontentloaded")
        print(f"Catalog page loaded. Current URL: {page.url}")
        print("Scraping lecture links...")
        lectures = scrape_lecture_links(page, args.catalog_url)

        if not lectures:
            print("No lectures found. Exiting.")
            browser.close()
            sys.exit(1)

        # Capture manifests from all lectures in parallel
        manifests = capture_manifests_parallel(context, lectures, timeout_ms=int(args.timeout * 1000))

        # Re-save session state after all the work
        os.makedirs(SESSION_DIR, exist_ok=True)
        context.storage_state(path=os.path.join(SESSION_DIR, "state.json"))

        browser.close()

    # Write manifests to file
    with open("manifests.txt", "w") as f:
        for m in manifests:
            f.write(m + "\n")
    print(f"\nWrote {len(manifests)} manifest URL(s) to manifests.txt")

    if args.skip_download:
        print("Skipping download (--skip-download).")
        return

    if manifests:
        download_with_ytdlp(manifests, args.output)
        print("\nDone.")
    else:
        print("No manifests captured — nothing to download.")


if __name__ == "__main__":
    main()
