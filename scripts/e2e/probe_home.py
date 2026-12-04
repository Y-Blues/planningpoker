"""Read-only probe of a deployment's home page (no room is created): the nickname form is drawn from the stored texts, no
error banner, the texts read over WebSocket-RPC once, the page ready within the limit; nothing is fetched from another host.
    uv run --no-project --with playwright python scripts/e2e/probe_home.py http://localhost:8096/planningpoker/ [seconds]"""
import os
import sys
import time
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright


def main(url: str, limit: float) -> int:
    host, problems, calls = urlsplit(url).netloc, [], []
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.environ.get("POKER_E2E_CHROMIUM") or None)
        page = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True).new_page()
        page.on("request", lambda r: problems.append("external: " + r.url) if urlsplit(r.url).scheme in ("http", "https")
                and urlsplit(r.url).netloc != host else None)
        page.on("websocket", lambda w: w.on("framesent", lambda f: calls.append(str(f))))
        started = time.time()
        page.goto(url, wait_until="commit")
        try:
            page.wait_for_function("()=>!!document.querySelector('#pp-nickname')&&document.querySelector('.pp-title').textContent.trim().length>0",
                                   timeout=limit * 1000)
        except Exception:
            problems.append(f"the page is not ready in {limit:.0f} s")
        ready = time.time() - started
        page.wait_for_timeout(1500)
        error = page.query_selector(".pp-error:not([hidden])")
        if error and error.inner_text().strip():
            problems.append("error banner: " + error.inner_text().strip())
        reads = sum("language" in c for c in calls)
        if reads != 1:
            problems.append(f"the languages were asked {reads} times (1 expected)")
        browser.close()
    print(f"ready in {ready:.1f} s, {len(calls)} calls")
    for problem in problems:
        print("FAIL", problem)
    print("PASS" if not problems else "FAIL")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], float(sys.argv[2]) if len(sys.argv) > 2 else 20))
