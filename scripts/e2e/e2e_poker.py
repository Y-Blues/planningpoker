"""End-to-end: the server (run.sh, memory storage) and four browsers in one room -- create, join by nickname, a stolen
nickname refused, hidden votes, reveal (average, nearest card, min, max), revote, next task, recap, remove, lock, an
unknown room, an absent host's handover; the first load's size measured; screenshots.
    PYTHON=... uv run --no-project --with playwright python scripts/e2e/e2e_poker.py <screenshot dir>
Runs with prefers-reduced-motion (POKER_E2E_MOTION=1: with the animations).
Starts and stops its own server (POKER_E2E_PORT, default 8197), or tests POKER_E2E_BASE (a deployment, its prefix
included: http://localhost:8096/planningpoker/). POKER_E2E_LANG=en: the browsers are English (default fr: French), the
texts checked in that language; the header's language switch is checked both ways. POKER_E2E_RESTART: a shell command
restarting the server mid-session (a deployment's container): the room, its recap and the open pages carry on."""

import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import time
import urllib.parse
import urllib.request

from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PORT = int(os.environ.get("POKER_E2E_PORT", "8197"))
BASE = os.environ.get("POKER_E2E_BASE") or f"http://localhost:{PORT}/"
BOOT, T = 180000, 20000
ABSENT = 25  # the server's host_absent_seconds for the run (the page pings every 15 s)
# the page's animations off (prefers-reduced-motion), so the screenshots show settled pages; POKER_E2E_MOTION=1 keeps them
MOTION = "no-preference" if os.environ.get("POKER_E2E_MOTION") else "reduce"
LANG = os.environ.get("POKER_E2E_LANG", "fr")
LOCALE = {"fr": "fr-FR", "en": "en-US"}[LANG]
TEXTS = {   # what the page says, written here by hand (not read from strings.py: the test checks the wording)
    "fr": {"import_help": "📥 Importer depuis Jira", "tutorial": ["Affichez la barre de favoris", "Ouvrez Jira"], "readonly": "rien n'est jamais écrit", "received": "4 tickets reçus de test.atlassian.net",
           "footer": "Propulsé par iPOPO et YCappuccino", "host": "animateur", "copy": "Copier le lien", "copied": "Lien copié ✓",
           "task": "Tâche {}", "join": "Rejoindre la salle", "taken": "déjà pris", "average": "Moyenne", "nearest": "Carte la plus proche",
           "average_value": "5,3", "revote": "Revoter", "removed": "retiré", "remove": "Retirer {}", "lock": "Verrouiller",
           "unlock": "Déverrouiller", "locked": "verrouillée", "not_found": "Salle introuvable.", "create": "Créer une salle",
           "recap": ["Tâche", "Estimation", "Σ dessous", "÷ 8"], "kinds": ["Epic", "Story", "Sous-tâche"], "html": "fr",
           "keys": ["Ctrl / ⌘", "Maj", "B"]},
    "en": {"import_help": "📥 Import from Jira", "tutorial": ["Show the bookmarks bar", "Open Jira"], "readonly": "nothing is ever written", "received": "4 issues received from test.atlassian.net",
           "footer": "Powered by iPOPO and YCappuccino", "host": "host", "copy": "Copy link", "copied": "Link copied ✓",
           "task": "Task {}", "join": "Join the room", "taken": "already taken", "average": "Average", "nearest": "Closest card",
           "average_value": "5.3", "revote": "Vote again", "removed": "removed", "remove": "Remove {}", "lock": "Lock",
           "unlock": "Unlock", "locked": "locked", "not_found": "Room not found.", "create": "Create a room",
           "recap": ["Task", "Estimate", "Σ below", "÷ 8"], "kinds": ["Epic", "Story", "Sub-task"], "html": "en",
           "keys": ["Ctrl / ⌘", "Shift", "B"]},
}
L = TEXTS[LANG]
OTHER = TEXTS["en" if LANG == "fr" else "fr"]
results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""), flush=True)


def start_server():
    log = open(os.path.join(SHOTS, "server.log"), "w")
    server = subprocess.Popen(["./run.sh"], cwd=ROOT, env={**os.environ, "HTTP_PORT": str(PORT), "POKER_HOST_ABSENT_SECONDS": str(ABSENT)}, stdout=log,
                              stderr=subprocess.STDOUT, start_new_session=True)
    for _ in range(300):
        try:
            with urllib.request.urlopen(BASE + "api/services/__remote_capabilities__", timeout=2) as response:
                if response.status == 200:
                    return server
        except Exception:
            time.sleep(1)
    raise SystemExit("the server did not start: see server.log")


def open_page(browser, url, **options):
    context = browser.new_context(locale=LOCALE, reduced_motion=MOTION, **options)
    page = context.new_page()
    page.on("console", lambda message: message.type == "error" and print("  console:", message.text[:200]))
    page.goto(url)
    page.wait_for_selector(".pp-app", timeout=BOOT)
    return page


def enter(page, nickname):
    page.fill("#pp-nickname", nickname)
    page.click(".pp-welcome button[type=submit]")


def seat_faces(page):
    return page.eval_on_selector_all(".pp-seat .pp-card", "cards => cards.map(c => c.className.split(' ')[1])")


JIRA_SITE = "https://test.atlassian.net"
ISSUES = {   # what the mocked Jira answers, by JQL: an epic, its stories (two pages), their sub-tasks
    "key = KP-1 OR parent = KP-1": [
        {"key": "KP-1", "fields": {"summary": "Paiement en ligne", "issuetype": {"name": "Epic", "hierarchyLevel": 1}}},
        {"key": "KP-2", "fields": {"summary": "Carte bancaire", "issuetype": {"name": "Story", "hierarchyLevel": 0},
                                   "parent": {"key": "KP-1"}}},
        {"key": "KP-4", "fields": {"summary": "Facture PDF", "issuetype": {"name": "Story", "hierarchyLevel": 0},
                                   "parent": {"key": "KP-1"}}}],
    "parent in (KP-2,KP-4)": [
        {"key": "KP-3", "fields": {"summary": "Maquette du formulaire", "issuetype": {"name": "Sub-task", "hierarchyLevel": -1},
                                   "parent": {"key": "KP-2"}}}],
}


def fake_jira(context):
    """https://test.atlassian.net: a blank page and a mocked /rest/api/3/search/jql (read only: any other method fails);
    the epic's query comes in two pages (nextPageToken), the requests are recorded"""
    seen = []

    def search(route):
        request = route.request
        query = urllib.parse.parse_qs(urllib.parse.urlparse(request.url).query)
        seen.append((request.method, query))
        issues = ISSUES.get(query["jql"][0], [])
        if request.method != "GET":
            return route.fulfill(status=405, body="{}")
        if query["jql"][0].startswith("key = ") and "nextPageToken" not in query:
            return route.fulfill(json={"issues": issues[:2], "nextPageToken": "page2", "isLast": False})
        if "nextPageToken" in query:
            issues = issues[2:]
        route.fulfill(json={"issues": issues, "isLast": True})

    context.route(JIRA_SITE + "/rest/api/3/search/jql*", search)
    context.route(JIRA_SITE + "/browse/*", lambda route: route.fulfill(content_type="text/html", body="<!doctype html><title>Jira</title><p>Jira</p>"))
    return seen


def jira_import(context, alice, bob):
    """the bookmarklet (its real source, from the link the page offers) run on a fake Jira page: pagination, children and
    grandchildren, the handshake with the room's page, the host's confirmation, the queue, the recap tree and its totals"""
    check("the import help and the bookmarklet link are offered to the host only", alice.locator(".pp-tutorial-open").inner_text() ==
          L["import_help"] and alice.locator("a.pp-bookmarklet").count() == 1 and bob.locator(".pp-import:visible").count() == 0)
    href = alice.get_attribute("a.pp-bookmarklet", "href")
    script = urllib.parse.unquote(href[len("javascript:"):])
    secret = alice.evaluate("localStorage.getItem('planningpoker.secret')")
    check("the link holds the room's address, never the secret", secret and secret not in href and
          alice.evaluate("location.href") in script and "\n" not in script)
    alice.click(".pp-tutorial-open")
    alice.wait_for_selector(".pp-tutorial[aria-hidden=false]", timeout=T)
    alice.wait_for_timeout(400)   # the panel's slide
    titles = alice.locator(".pp-tutorial ol.yc-steps .yc-step-title").all_inner_texts()
    check("the Jira how-to: five numbered steps, one figure each, the bookmark to drag in step 2, read only said, tips",
          len(titles) == 5 and titles[0] == L["tutorial"][0] and titles[2] == L["tutorial"][1] and
          alice.locator(".pp-tutorial ol.yc-steps .yc-step-figure").count() == 5 and
          alice.locator(".pp-tutorial ol.yc-steps > li:nth-child(2) a.pp-bookmarklet").count() == 1 and
          L["readonly"] in alice.inner_text(".pp-tutorial-readonly") and alice.locator(".pp-tutorial ul.yc-steps > li").count() == 6, str(titles))
    alice.screenshot(path=os.path.join(SHOTS, "6_import_help.png"))
    alice.locator(".pp-tutorial .yc-drawer-body").screenshot(path=os.path.join(SHOTS, "6c_tutorial_panel.png"))
    keys = alice.locator(".pp-tutorial .pp-ill-key").all_inner_texts()
    check("step 1's figure names the keys in the page's language", keys == L["keys"], str(keys))
    alice.evaluate("document.querySelector('.pp-tutorial .yc-drawer-body').scrollTop = 1e6")
    alice.wait_for_timeout(200)
    check("the how-to's end (steps 4-5, read only, the tips) is reached by scrolling its panel",
          alice.evaluate("(() => { const b = document.querySelector('.pp-tutorial .yc-drawer-body'); const r = b.getBoundingClientRect();"
                         " const last = document.querySelector('.pp-tutorial ul.yc-steps > li:last-child').getBoundingClientRect();"
                         " return b.scrollTop > 0 && last.bottom <= r.bottom + 1; })()"))
    alice.screenshot(path=os.path.join(SHOTS, "6d_tutorial_end.png"))
    alice.evaluate("document.querySelector('.pp-tutorial-readonly').scrollIntoView({block: 'start'})")
    alice.wait_for_timeout(200)
    alice.screenshot(path=os.path.join(SHOTS, "6f_tutorial_readonly_tips.png"))   # steps 4-5's end, read only, the drag tip
    alice.evaluate("document.querySelector('.pp-tutorial .yc-drawer-body').scrollTop = 0")
    alice.set_viewport_size({"width": 360, "height": 780})
    alice.wait_for_timeout(400)
    check("the how-to fits a 360px screen (a bottom sheet)", alice.evaluate(
        "document.documentElement.scrollWidth <= window.innerWidth && document.querySelector('.pp-tutorial').getBoundingClientRect().right <= window.innerWidth"))
    alice.screenshot(path=os.path.join(SHOTS, "6b_import_help_360.png"))
    alice.evaluate("document.querySelector('.pp-tutorial .yc-drawer-body').scrollTop = 1e6")
    alice.wait_for_timeout(200)
    alice.screenshot(path=os.path.join(SHOTS, "6e_tutorial_end_360.png"))
    alice.set_viewport_size({"width": 1280, "height": 720})
    alice.click(".pp-tutorial .yc-drawer-close")
    alice.wait_for_selector(".pp-tutorial[aria-hidden=true]", state="attached", timeout=T)
    alice.set_viewport_size({"width": 768, "height": 900})
    alice.evaluate("window.scrollTo(0, 0)")
    alice.wait_for_timeout(300)
    check("at 768px the host's header: the switch on the brand's line, the tools below from the left", alice.evaluate(
        "(() => { const b = document.querySelector('.pp-brand').getBoundingClientRect();"
        " const l = document.querySelector('.pp-header .yc-language').getBoundingClientRect();"
        " const t = document.querySelector('.pp-tools').getBoundingClientRect();"
        " const first = document.querySelector('.pp-tools > :not([hidden])').getBoundingClientRect();"
        " return Math.abs((l.top + l.bottom) - (b.top + b.bottom)) < 12 && t.top >= b.bottom - 1 && first.left - t.left < 2"
        " && document.documentElement.scrollWidth <= window.innerWidth; })()"))
    alice.screenshot(path=os.path.join(SHOTS, "6g_host_header_768.png"))
    alice.set_viewport_size({"width": 390, "height": 844})
    alice.evaluate("window.scrollTo(0, 0)")
    alice.wait_for_timeout(300)
    check("at 390px (a phone) the page does not scroll sideways and its header keeps the switch in view", alice.evaluate(
        "document.documentElement.scrollWidth <= window.innerWidth && document.querySelector('.pp-header .yc-language').getBoundingClientRect().right <= window.innerWidth"))
    alice.screenshot(path=os.path.join(SHOTS, "6h_phone_390.png"))
    alice.set_viewport_size({"width": 1280, "height": 720})
    alice.click(".pp-tutorial-open")
    alice.wait_for_selector(".pp-tutorial[aria-hidden=false]", timeout=T)
    alice.wait_for_timeout(400)
    alice.click(".pp-tutorial .yc-drawer-close")
    alice.wait_for_selector(".pp-tutorial[aria-hidden=true]", state="attached", timeout=T)
    check("the how-to closes, the focus back on its button", alice.evaluate("document.activeElement.classList.contains('pp-tutorial-open')"))
    if shutil.which("node"):
        syntax = subprocess.run(["node", "--check", "-"], input=f"(async()=>{{{script}}})", text=True, capture_output=True)
        check("the minified bookmarklet parses", syntax.returncode == 0, syntax.stderr[:200])
    seen = fake_jira(context)
    jira = context.new_page()
    jira.goto(JIRA_SITE + "/browse/KP-1")
    with context.expect_page() as opened:
        jira.evaluate("source => (0, eval)(source)", script)
    room = opened.value
    room.on("console", lambda message: message.type == "error" and print("  console:", message.text[:200]))
    room.wait_for_selector(".pp-import-confirm:not([hidden])", timeout=BOOT)
    check("tickets received from the Jira site, waiting for the host", room.inner_text(".pp-import-text") ==
          L["received"], room.inner_text(".pp-import-text"))
    check("Jira was only read (GET), page by page, children then grandchildren", seen and all(m == "GET" for m, _ in seen)
          and [q["jql"][0] for _, q in seen] == ["key = KP-1 OR parent = KP-1"] * 2 + ["parent in (KP-2,KP-4)"], str(seen))
    check("nothing is queued before the confirmation", room.locator(".pp-queue-item").count() == 0)
    room.screenshot(path=os.path.join(SHOTS, "7_import_confirm.png"), full_page=True)
    room.click(".pp-import-confirm .pp-primary")
    room.wait_for_selector(".pp-queue-item", timeout=T)
    check("a vote in progress locks the queue", room.locator(".pp-queue-item:disabled").count() == 4)
    room.click(".pp-reveal")   # task 102's votes out: the queue opens
    room.wait_for_selector(".pp-queue-item:not([disabled])", timeout=T)
    tree = room.eval_on_selector_all(".pp-queue-item", "items => items.map(i => i.querySelector('.pp-key').textContent)")
    check("the queue is a tree: epic, stories, sub-task", tree == ["KP-1", "KP-2", "KP-3", "KP-4"], str(tree))
    check("the queue shows titles and kinds", "Carte bancaire" in room.inner_text(".pp-queue") and "epic" in room.inner_text(".pp-queue").lower())
    room.screenshot(path=os.path.join(SHOTS, "8_queue.png"), full_page=True)
    room.set_viewport_size({"width": 360, "height": 800})
    check("the queue fits a 360px screen", room.evaluate("document.documentElement.scrollWidth <= window.innerWidth"))
    room.screenshot(path=os.path.join(SHOTS, "8b_queue_360.png"), full_page=True)
    room.set_viewport_size({"width": 1280, "height": 800})

    for key, card in (("KP-2", "5"), ("KP-3", "3")):
        room.click(f".pp-queue-item:has(.pp-key:text-is('{key}'))")
        room.wait_for_selector(f".pp-task-title:has-text('{key}')", timeout=T)
        room.click(f".pp-deck-card:text-is('{card}')")
        room.wait_for_selector(".pp-reveal", timeout=T)
        room.click(".pp-reveal")
        room.wait_for_selector(".pp-results:not([hidden])", timeout=T)
    check("a played ticket shows its title", "Maquette du formulaire" in room.inner_text(".pp-task-title"))
    room.fill("#pp-task-number", "9001")
    room.fill("#pp-task-parent", "EPIC-9")
    room.click(".pp-task-form button")
    room.wait_for_selector(".pp-task-title:has-text('9001')", timeout=T)
    room.click(".pp-deck-card:text-is('8')")
    room.click(".pp-reveal")
    room.wait_for_selector(".pp-results:not([hidden])", timeout=T)
    room.fill("#pp-task-number", "9002")
    room.click(".pp-task-form button")
    bob.wait_for_selector(".pp-recap-table tr.is-parent", timeout=T)
    rows = bob.eval_on_selector_all(".pp-recap-table tbody tr", """rows => rows.map(r => [r.className.match(/pp-depth-\\d/)[0],
        ...[...r.querySelectorAll('td')].map(td => td.querySelector('.pp-key') ? td.querySelector('.pp-key').textContent : td.textContent)])""")
    flat = {r[1]: r for r in rows}
    check("the recap is a tree: epic (never played) > story > sub-task", flat["KP-3"][0] == "pp-depth-2" and flat["KP-2"][0] == "pp-depth-1" and flat["KP-1"][0] == "pp-depth-0",
          str(rows))
    check("a story shows its own estimate and the total below it", flat["KP-2"][2] == "5" and flat["KP-2"][3] == "3", str(flat["KP-2"]))
    check("a story shows its total below ÷ 8 rounded up, an epic and a sub-task none", flat["KP-2"][4] == "1" and
          flat["KP-1"][4] == "" and flat["KP-3"][4] == "" and "÷ 8" in bob.inner_text(".pp-recap-table thead"), str(rows))
    check("a hand-typed task joins its parent, never played: a group", flat["9001"][0] == "pp-depth-1" and flat["EPIC-9"][3] == "8" and
          flat["EPIC-9"][2] == "–", str([flat.get("9001"), flat.get("EPIC-9")]))
    check("the grand total (101 and the three above)", bob.inner_text(".pp-recap-table tfoot").split()[-1] == "29", bob.inner_text(".pp-recap-table tfoot"))
    heads = bob.eval_on_selector_all(".pp-recap-table thead th", "cells => cells.map(c => c.textContent)")
    kinds = bob.eval_on_selector_all(".pp-recap-table .pp-kind", "cells => [...new Set(cells.map(c => c.textContent))]")
    check("the recap's headers and badges in the page's language", heads == L["recap"] and sorted(kinds) == sorted(L["kinds"]) and
          bob.inner_text(".pp-recap-table tfoot").split()[0] == "Total", f"{heads} {kinds}")
    bob.screenshot(path=os.path.join(SHOTS, "9_recap_tree.png"), full_page=True)
    bob.set_viewport_size({"width": 360, "height": 800})
    bob.evaluate("new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")   # the narrow styles applied
    check("the recap tree fits a 360px screen", bob.evaluate("document.documentElement.scrollWidth <= window.innerWidth"))
    bob.screenshot(path=os.path.join(SHOTS, "9b_recap_tree_360.png"), full_page=True)
    bob.set_viewport_size({"width": 1280, "height": 720})
    room.close()
    jira.close()


def main():
    server = None if os.environ.get("POKER_E2E_BASE") else start_server()
    try:
        with sync_playwright() as playwright:
            run(playwright)
    finally:
        if server is not None:
            os.killpg(server.pid, signal.SIGTERM)
            server.wait(timeout=30)
    print(f"{sum(results)}/{len(results)} passed")
    sys.exit(0 if results and all(results) else 1)   # no check run is not a pass


def run(playwright):
    browser = playwright.chromium.launch(executable_path=os.environ.get("POKER_E2E_CHROMIUM") or None)   # POKER_E2E_CHROMIUM: a browser already installed
    # first load, measured: everything the page downloads until it is drawn
    sizes = {"own": 0, "cdn": 0}
    context = browser.new_context(locale=LOCALE, reduced_motion=MOTION, permissions=["clipboard-read", "clipboard-write"])
    alice = context.new_page()
    alice.on("console", lambda message: message.type == "error" and print("  console:", message.text[:300]))

    def counted(request):
        try:
            size = request.sizes()["responseBodySize"]
        except Exception:
            return
        sizes["own" if request.url.startswith(BASE) else "cdn"] += size

    alice.on("requestfinished", counted)
    started = time.time()
    alice.goto(BASE)
    alice.wait_for_selector(".pp-welcome:not([hidden])", timeout=BOOT)
    boot = time.time() - started
    alice.wait_for_timeout(1000)
    check("first load measured", sizes["own"] > 0, f"own server {sizes['own'] / 1e6:.2f} MB, Pyodide CDN "
          f"{sizes['cdn'] / 1e6:.2f} MB, drawn after {boot:.1f} s")
    with open(os.path.join(SHOTS, "first_load.json"), "w") as file:
        json.dump({**sizes, "seconds": round(boot, 1)}, file)
    check("noindex on the page", alice.locator('meta[name="robots"]').get_attribute("content") == "noindex, nofollow")
    with urllib.request.urlopen(BASE + "robots.txt") as response:
        check("robots.txt disallows everything", "Disallow: /" in response.read().decode())
    alice.screenshot(path=os.path.join(SHOTS, "1_welcome.png"), full_page=True)
    size = alice.viewport_size
    alice.set_viewport_size({"width": 360, "height": 780})
    alice.wait_for_timeout(300)
    alice.screenshot(path=os.path.join(SHOTS, "1e_welcome_360.png"), full_page=True)
    alice.set_viewport_size(size)

    check("footer credits iPOPO and YCappuccino", alice.locator(".pp-footer a[target=_blank][rel=noopener]").count() == 2
          and L["footer"] in alice.inner_text(".pp-footer"))
    check("the page speaks the browser's language", alice.evaluate("document.documentElement.lang") == L["html"] and
          alice.inner_text(".pp-welcome button[type=submit]") == L["create"], alice.inner_text(".pp-welcome button[type=submit]"))
    other = "en" if LANG == "fr" else "fr"
    alice.select_option("select.yc-language-switch", other)
    alice.wait_for_selector(f".pp-welcome button[type=submit]:text-is('{OTHER['create']}')", timeout=T)
    check("the header's switch changes the language at once", alice.evaluate("document.documentElement.lang") == other and
          OTHER["footer"] in alice.inner_text(".pp-footer"))
    alice.screenshot(path=os.path.join(SHOTS, f"1_welcome_switched_{other}.png"), full_page=True)
    alice.reload()
    alice.wait_for_selector(f".pp-welcome button[type=submit]:text-is('{OTHER['create']}')", timeout=BOOT)
    check("the switch's choice is kept by the browser", alice.evaluate("localStorage.getItem('planningpoker.language')") == other)
    alice.select_option("select.yc-language-switch", "auto")
    alice.wait_for_selector(f".pp-welcome button[type=submit]:text-is('{L['create']}')", timeout=T)
    check("back to Auto: the browser's language again", alice.evaluate("document.documentElement.lang") == L["html"])
    alice.click(".pp-welcome .pp-avatar-choice >> nth=2")
    alice.wait_for_selector(".pp-welcome .pp-avatar-choice[aria-pressed=true]", timeout=T)
    check("an avatar is selected on the join form", alice.locator(".pp-welcome .pp-avatar-choice[aria-pressed=true]").count() == 1)
    alice.screenshot(path=os.path.join(SHOTS, "1b_avatar_picker.png"), full_page=True)
    avatar = alice.inner_text(".pp-welcome .pp-avatar-choice >> nth=2")

    enter(alice, "Alice")
    alice.wait_for_selector(".pp-room:not([hidden])", timeout=T)
    room = alice.evaluate("location.hash").lstrip("#")
    check("a room is created, its id unguessable", len(room) >= 32, room[:6] + "…")
    check("the creator hosts it", L["host"] in alice.inner_text(".pp-me"))
    alice.click(f"text={L['copy']}")
    alice.wait_for_selector(f"text={L['copied']}", timeout=T)
    check("the room's link is copied", alice.evaluate("navigator.clipboard.readText()") == BASE + "#" + room)
    alice.fill("#pp-task-number", "101")
    alice.click(".pp-task-form button")
    alice.wait_for_selector("text=" + L["task"].format(101), timeout=T)

    link = BASE + "#" + room
    bob = open_page(browser, link)
    bob.wait_for_selector("text=" + L["join"], timeout=T)
    enter(bob, "Bob")
    bob.wait_for_selector(".pp-room:not([hidden])", timeout=T)
    chloe = open_page(browser, link, viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    enter(chloe, "Chloé")
    chloe.wait_for_selector(".pp-room:not([hidden])", timeout=T)
    alice.wait_for_function("document.querySelectorAll('.pp-seat').length === 3", timeout=T)
    check("three players at the table, live", alice.locator(".pp-seat").count() == 3)

    check("everyone sees Alice's chosen avatar", bob.locator(".pp-seat .pp-avatar", has_text=avatar).count() == 1)
    bob.click(".pp-edit")
    bob.wait_for_selector("#pp-profile:not([hidden])", timeout=T)
    check("the profile panel opens on the nickname", bob.evaluate("document.activeElement.id") == "pp-profile-name",
          bob.evaluate("document.activeElement.outerHTML.slice(0, 80)"))
    bob.keyboard.press("Escape")
    bob.wait_for_selector("#pp-profile", state="hidden", timeout=T)
    check("Escape closes it, focus back on the button", bob.locator("#pp-profile:visible").count() == 0 and
          bob.evaluate("document.activeElement.classList.contains('pp-edit')"))
    bob.click(".pp-edit")
    bob.wait_for_selector("#pp-profile:not([hidden])", timeout=T)
    bob.fill("#pp-profile-name", "Alice")
    bob.keyboard.press("Enter")
    bob.wait_for_selector(".pp-error:not([hidden])", timeout=T)
    check("a taken nickname is refused, the panel stays open", L["taken"] in bob.inner_text(".pp-error") and
          bob.locator("#pp-profile:visible").count() == 1)
    bob.fill("#pp-profile-name", "Bobby")
    bob.click("#pp-profile .pp-avatar-choice >> nth=7")
    new = bob.inner_text("#pp-profile .pp-avatar-choice >> nth=7")
    bob.screenshot(path=os.path.join(SHOTS, "1c_profile_panel.png"), full_page=True)
    bob.click("#pp-profile button[type=submit]")
    alice.wait_for_function("a => [...document.querySelectorAll('.pp-seat .pp-avatar')].some(e => e.textContent === a)", arg=new, timeout=T)
    alice.wait_for_selector(".pp-seat .pp-name >> text=Bobby", timeout=T)
    check("Bob's new nickname and avatar show to the others live", True)
    bob.wait_for_selector("#pp-profile", state="hidden", timeout=T)
    check("the panel closed, the error is gone", bob.locator("#pp-profile:visible").count() == 0 and
          bob.locator(".pp-error:visible").count() == 0)
    bob.reload()
    bob.wait_for_selector(".pp-room:not([hidden])", timeout=T)
    check("a reloaded browser keeps its avatar", bob.locator("button.pp-avatar", has_text=new).count() == 1)

    chloe.set_viewport_size({"width": 360, "height": 780})
    chloe.click(".pp-edit")
    chloe.wait_for_selector("#pp-profile:not([hidden])", timeout=T)
    check("at 360px the language switch (🌐) sits on the brand's line, the tools on the next one", chloe.evaluate(
        "(() => { const b = document.querySelector('.pp-brand').getBoundingClientRect();"
        " const l = document.querySelector('.pp-header .yc-language').getBoundingClientRect();"
        " const t = document.querySelector('.pp-tools').getBoundingClientRect();"
        " return Math.abs((l.top + l.bottom) - (b.top + b.bottom)) < 12 && t.top >= b.bottom - 1 && l.right <= window.innerWidth"
        " && document.querySelector('.pp-header .yc-language-icon').textContent === '🌐'; })()"))
    check("the profile panel fits a 360px screen", chloe.evaluate(
        "document.documentElement.scrollWidth <= window.innerWidth && document.getElementById('pp-profile').getBoundingClientRect().right <= window.innerWidth"))
    chloe.screenshot(path=os.path.join(SHOTS, "1d_profile_panel_360.png"), full_page=True)
    chloe.click("#pp-profile .pp-profile-actions .pp-ghost")
    chloe.wait_for_selector("#pp-profile", state="hidden", timeout=T)

    mallory = open_page(browser, link)
    mallory.wait_for_selector("text=" + L["join"], timeout=T)
    enter(mallory, "bobby")
    mallory.wait_for_selector(".pp-error:not([hidden])", timeout=T)
    check("someone else cannot take Bob's new nickname", L["taken"] in mallory.inner_text(".pp-error"),
          mallory.inner_text(".pp-error"))
    check("Bob's seat is untouched", alice.locator(".pp-seat").count() == 3)

    check("only the host can reveal", bob.locator(".pp-reveal").count() == 0 and alice.locator(".pp-reveal").count() == 1)
    for page, card in ((alice, "3"), (bob, "5"), (chloe, "8")):
        page.click(f".pp-deck-card:text-is('{card}')")
    for page in (alice, bob, chloe):
        page.wait_for_function("document.querySelectorAll('.pp-card.is-down').length === 3", timeout=T)
    check("votes are hidden until revealed", seat_faces(bob) == ["is-down"] * 3 and
          bob.locator(".pp-card.is-up").count() == 0, str(seat_faces(bob)))
    alice.screenshot(path=os.path.join(SHOTS, "2_votes_hidden.png"), full_page=True)

    alice.click(".pp-reveal")
    bob.wait_for_selector(".pp-results:not([hidden])", timeout=T)
    stats = dict(zip(bob.locator(".pp-stat dt").all_inner_texts(), bob.locator(".pp-stat dd").all_inner_texts()))
    check("revealed: average, nearest card, min, max", stats.get(L["average"]) == L["average_value"] and
          stats.get(L["nearest"]) == "5" and stats.get("Min") == "3" and stats.get("Max") == "8", str(stats))
    check("everyone sees each vote", sorted(chloe.locator(".pp-card.is-up").all_inner_texts()) == ["3", "5", "8"])
    alice.screenshot(path=os.path.join(SHOTS, "3_revealed.png"), full_page=True)
    chloe.screenshot(path=os.path.join(SHOTS, "4_revealed_mobile.png"), full_page=True)

    alice.click(f"text={L['revote']}")
    bob.wait_for_function("document.querySelectorAll('.pp-card.is-up').length === 0", timeout=T)
    check("revote hides and clears the votes", bob.locator(".pp-card.is-down").count() == 0)
    for page, card in ((alice, "8"), (bob, "8"), (chloe, "8")):
        page.click(f".pp-deck-card:text-is('{card}')")
    alice.wait_for_function("document.querySelectorAll('.pp-card.is-down').length === 3", timeout=T)
    alice.click(".pp-reveal")
    alice.wait_for_selector(".pp-results:not([hidden])", timeout=T)
    alice.click(".pp-choice:text-is('13')")
    bob.wait_for_selector(".pp-final-value:text-is('13')", timeout=T)
    check("the host sets the final estimate", True)
    alice.fill("#pp-task-number", "102")
    alice.click(".pp-task-form button")
    bob.wait_for_selector("text=" + L["task"].format(102), timeout=T)
    check("recap of finished tasks", "101" in bob.inner_text(".pp-recap") and "13" in bob.inner_text(".pp-recap"),
          bob.inner_text(".pp-recap").replace("\n", " | "))

    jira_import(context, alice, bob)

    if os.environ.get("POKER_E2E_RESTART"):   # a deploy mid-session: the room is in the storage, the pages reconnect
        before = bob.inner_text(".pp-recap")
        subprocess.run(os.environ["POKER_E2E_RESTART"], shell=True, check=True)
        for _ in range(120):
            try:
                with urllib.request.urlopen(BASE + "robots.txt", timeout=2) as response:
                    if response.status == 200:
                        break
            except Exception:
                time.sleep(1)
        bob.reload()
        bob.wait_for_selector(".pp-room:not([hidden])", timeout=BOOT)
        alice.wait_for_timeout(8000)   # the pages kept open reconnect (the client's backoff) and catch up
        check("after a server restart, a reloaded page finds the room, its seats and its recap",
              bob.inner_text(".pp-recap") == before and bob.locator(".pp-seat").count() == 3, bob.inner_text(".pp-recap")[:80])

    alice.hover(".pp-seat[data-participant] >> nth=2")
    alice.click(f".pp-remove[aria-label='{L['remove'].format('Chloé')}']")
    chloe.wait_for_selector(".pp-error:not([hidden])", timeout=T)
    check("the host removes a participant" + (" (pages kept open across the restart)" if os.environ.get("POKER_E2E_RESTART") else ""),
          L["removed"] in chloe.inner_text(".pp-error") and
          alice.locator(".pp-seat").count() == 2)
    alice.click(f"text={L['lock']}")
    alice.wait_for_selector(f"text={L['unlock']}", timeout=T)
    dan = open_page(browser, link)
    dan.wait_for_selector("text=" + L["join"], timeout=T)
    enter(dan, "Dan")
    dan.wait_for_selector(".pp-error:not([hidden])", timeout=T)
    check("a locked room refuses newcomers", L["locked"] in dan.inner_text(".pp-error"), dan.inner_text(".pp-error"))
    bob.reload()
    bob.wait_for_selector(".pp-room:not([hidden])", timeout=BOOT)
    check("a known browser comes back as itself, even locked", "Bobby" in bob.inner_text(".pp-me"))

    # host handover: Alice (the host) leaves (her Jira tab, also hers, is closed: it would keep pinging); once unseen for ABSENT seconds, Bob (the next joined) hosts
    if not os.environ.get("POKER_E2E_BASE"):
        alice.close()
        bob.wait_for_function(f"document.querySelector('.pp-me').innerText.includes('{L['host']}')", timeout=(ABSENT + 30) * 1000)
        check("an absent host hands the room to the next participant", True)
        check("the new host has the host's controls", bob.locator(".pp-task-form:not([hidden])").count() == 1 or
              bob.locator(".pp-reveal").count() == 1)
        back = context.new_page()
        back.goto(link)
        back.wait_for_selector(".pp-room:not([hidden])", timeout=BOOT)
        check("the old host comes back as a participant", "Alice" in back.inner_text(".pp-me") and
              L["host"] not in back.inner_text(".pp-me") and back.locator(".pp-reveal").count() == 0)

    stranger = open_page(browser, BASE + "#" + secrets.token_urlsafe(24))
    stranger.wait_for_selector(".pp-error:not([hidden])", timeout=T)
    check("an unknown room is not found", stranger.inner_text(".pp-error") == L["not_found"])
    bob.screenshot(path=os.path.join(SHOTS, "5_recap_locked.png"), full_page=True)
    browser.close()


if __name__ == "__main__":
    SHOTS = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else "e2e-shots")
    os.makedirs(SHOTS, exist_ok=True)
    main()
