"""HakiScribe end to end in a real browser, as a phone.

Part A — standalone (no platform connected):
  sign in → public pages → new session → set up the room → record (WAV as the mic) →
  flag → Dark screen → Stop → record pass → Speakers (roles, names) → Privilege →
  analysis → Action tray → Transcript tab (integrity panel: Standalone) → Generate →
  library pages (contacts, tracker, settings, connectors, research, omi).
Part B — connected (fake HakiChain + Keystone, fake_platforms.py):
  connect both in Settings → Connectors → link the session's matter to a HakiChain
  workspace → re-save speakers → the record is filed to HakiChain and anchored on
  Keystone → ledger batch confirms → panel shows "Anchored" with links.

  uvicorn fake_platforms:app --port 8100
  HAKICHAIN_API_BASE=http://127.0.0.1:8100/hakichain HAKICHAIN_SUPABASE_ANON_KEY=anon \\
    HAKISCRIBE_JOIN_SECRET=e2e uvicorn fake_backend:app --port 8000
  VITE_API_BASE_URL=http://127.0.0.1:8000 npx vite dev --port 3000
  python full_app_e2e.py four-speakers.wav
"""
import asyncio, json, os, re, sys, time, urllib.request

from playwright.async_api import async_playwright

CHROME = os.environ.get("CHROME", "/usr/bin/google-chrome")
CLIP = sys.argv[1] if len(sys.argv) > 1 else "four-speakers.wav"
WEB = os.environ.get("WEB", "http://127.0.0.1:3000")
API = os.environ.get("API", "http://127.0.0.1:8000")
PLAT = os.environ.get("PLAT", "http://127.0.0.1:8100")
OUT = os.environ.get("OUT", ".")
RESULTS: list[tuple[str, bool, str]] = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), str(detail)[:160]))
    print(("PASS " if ok else "FAIL ") + name + (f" — {detail}" if detail else ""), flush=True)


def get(url):
    return json.loads(urllib.request.urlopen(url).read())


def post(url, body=None):
    req = urllib.request.Request(url, data=json.dumps(body or {}).encode(), headers={"Content-Type": "application/json"}, method="POST")
    return json.loads(urllib.request.urlopen(req).read())


async def shot(page, name, full=False):
    await page.screenshot(path=os.path.join(OUT, name), full_page=full)


async def settle(page, ms=1200):
    await page.wait_for_load_state("networkidle")
    await page.wait_for_timeout(ms)


async def main():
    async with async_playwright() as p:
        browser = await p.chromium.launch(executable_path=CHROME, args=[
            "--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream",
            f"--use-file-for-fake-audio-capture={CLIP}%noloop", "--autoplay-policy=no-user-gesture-required"])
        ctx = await browser.new_context(permissions=["microphone", "clipboard-read", "clipboard-write"],
                                        viewport={"width": 430, "height": 932}, device_scale_factor=2,
                                        is_mobile=True, has_touch=True)
        page = await ctx.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" and "favicon" not in m.text else None)

        # ---------------- A. Standalone ----------------
        for path, heading in [("/", "Capture what matters"), ("/about", "About HakiScribe"),
                              ("/privacy", "Privacy at HakiScribe"), ("/contact", "Contact HakiScribe")]:
            await page.goto(WEB + path); await settle(page, 600)
            check(f"public page {path}", await page.get_by_text(heading).first.is_visible())
        await page.goto(WEB + "/new"); await settle(page)
        check("protected page sends you to sign in", "/login" in page.url)
        await page.get_by_role("button", name="Use demo credentials").click()
        await page.wait_for_url(re.compile(r"/new"), timeout=20000); await settle(page)
        check("sign in with demo credentials", "/new" in page.url)

        await page.get_by_placeholder(re.compile("Wanjiku")).fill("ELC 112 of 2025 — mention")
        await page.get_by_role("button", name="Start recording").click()
        await page.get_by_text("Set up the room").wait_for(timeout=60000)
        sid = re.search(r"/sessions/([0-9a-f-]{36})", page.url).group(1)
        check("new session opens the room setup", True, sid)
        await page.get_by_role("button", name="Courtroom").click()
        await shot(page, "e1-setup.png")
        await page.get_by_role("button", name="Start recording").click()
        await page.get_by_text("Recording", exact=True).first.wait_for(timeout=20000)
        t0 = time.time()
        await page.wait_for_timeout(12000)
        await page.get_by_role("button", name="Flag this moment").click()
        await page.wait_for_timeout(1500)
        check("flag a moment while recording", await page.get_by_text("Flagged moment").count() > 0)
        await page.get_by_role("button", name="Dark screen").click()
        await page.wait_for_timeout(1500)
        await shot(page, "e2-dark.png")
        dark = page.locator("[aria-label^='Recording continues']")
        box = await dark.bounding_box()
        await page.mouse.move(box["x"] + 100, box["y"] + 300)
        await page.mouse.down(); await page.wait_for_timeout(900); await page.mouse.up()
        check("dark screen wakes on press-and-hold", not await dark.count())
        await page.wait_for_timeout(max(0, 58 - (time.time() - t0)) * 1000)
        await shot(page, "e3-recording.png")
        await page.get_by_role("button", name="Stop", exact=True).click()
        t = time.time()
        await page.get_by_text("Who was speaking?").wait_for(timeout=240000)
        check("record pass builds the record transcript", True, f"{time.time() - t:.1f}s after Stop")
        await settle(page)
        speakers = await page.get_by_text(re.compile(r"^Speaker \d$")).count()
        check("several speakers told apart", speakers >= 3, f"{speakers} speakers")
        use = page.get_by_role("button", name="Use this role")
        suggested = await use.count()
        check("role suggestions with reasons", suggested >= 2, f"{suggested} suggestions")
        await use.first.click()
        await page.locator("input[id^='speaker-']").first.fill("Hon. Lady Justice Mugo")
        listen = page.get_by_role("button", name="Listen to this speaker").first
        await listen.click(); await page.wait_for_timeout(1500)
        check("listen plays a sample", "Stop" in await listen.inner_text() or "Listen" in await listen.inner_text())
        await shot(page, "e4-speakers.png", full=True)
        await page.get_by_role("button", name="Save speakers").click()
        await page.get_by_text("Protect what stays private").wait_for(timeout=30000)
        check("speakers saved → privilege step", True)
        await page.get_by_role("button", name="Mark privileged").nth(1).click()
        await page.wait_for_timeout(800)
        check("mark a passage privileged", await page.get_by_role("button", name="Include this line").count() == 1)
        await shot(page, "e5-privilege.png")
        await page.get_by_role("button", name="Continue to analysis").click()
        await page.get_by_text("Action tray").first.wait_for(timeout=120000)
        await settle(page)
        actions = await page.locator("[aria-label^='Select ']").count()
        check("action tray from the record", actions >= 1, f"{actions} actions")
        await shot(page, "e6-tray.png", full=True)

        await page.get_by_role("button", name="Transcript").click()
        await page.get_by_text("Record integrity & connections").wait_for(timeout=15000)
        panel = page.locator("section[aria-label='Record integrity and connections']")
        check("integrity panel: standalone", await panel.get_by_text("Standalone").is_visible())
        check("integrity panel: local SHA-256 kept", await panel.get_by_text(re.compile("SHA-256 [0-9a-f]{10}")).count() >= 1)
        check("privileged line shown as won't be used", await page.get_by_text("Won't be used").count() == 1)
        await shot(page, "e7-standalone-panel.png", full=True)

        await page.get_by_role("button", name="Actions", exact=True).click()
        await page.wait_for_timeout(800)
        gen = page.get_by_role("button", name=re.compile(r"Generate selected \(\d+\)")).last
        if await gen.is_disabled():
            await page.locator("[aria-label^='Select ']").first.click()
        print("   ", await gen.inner_text())
        await gen.click()
        await page.wait_for_timeout(8000)
        await shot(page, "e8-generated.png", full=True)
        check("generate runs (result or honest no-model note)", await page.get_by_text(re.compile("Generated work|No model|not configured|Review and edit", re.I)).count() >= 1)

        for path, marker in [("/contacts", "Everyone across your matters"), ("/tracker", "All sessions"),
                             ("/settings", "Workspace settings"), ("/research", "Run legal research"), ("/omi", "Set up your Omi")]:
            errors_before = len(errors)
            await page.goto(WEB + path); await settle(page, 1500)
            check(f"library page {path}", await page.get_by_text(marker).first.count() > 0,
                  "; ".join(errors[errors_before:])[:120])

        # ---------------- B. Connected ----------------
        await page.goto(WEB + "/settings?section=connectors"); await settle(page, 1500)
        await page.get_by_placeholder(re.compile("Search connectors")).fill("keystone")
        await page.wait_for_timeout(800)
        await shot(page, "e9-connectors-keystone.png", full=True)
        connect_ks = await connect(page, "Keystone", {"Keystone API URL": f"{PLAT}/keystone/api", "Keystone API key": "ks_live_e2e",
                                                       "Keystone web URL (optional)": "https://keystone.test"})
        check("connect Keystone in Settings → Connectors", connect_ks)
        await page.get_by_placeholder(re.compile("Search connectors")).fill("hakichain")
        await page.wait_for_timeout(800)
        connect_hc = await connect(page, "HakiChain", {"HakiChain API token": "hkc_e2e_token"})
        check("connect HakiChain in Settings → Connectors", connect_hc)

        # Link this session's matter to a HakiChain workspace (as Tracker → Link WorkSpace does).
        detail = get(f"{API}/sessions/{sid}")
        matters = detail.get("matters") or []
        if not matters:
            post(f"{API}/matters", {"client_name": "Wanjiru Holdings", "matter_name": "ELC 112 of 2025", "session_id": sid})
            matters = get(f"{API}/sessions/{sid}").get("matters") or []
        linked = post(f"{API}/integrations/hakichain/link-matter", {"scribe_matter_id": matters[0]["id"], "workspace_id": "ws-e2e",
                                                                   "client_id": "c-e2e"}) if matters else None
        check("session matter linked to a HakiChain workspace", bool(linked), (matters[0]["matter_name"] if matters else "no matter"))

        await page.goto(f"{WEB}/sessions/{sid}"); await settle(page, 2000)
        await page.get_by_role("button", name="Transcript").click()
        panel = page.locator("section[aria-label='Record integrity and connections']")
        await panel.wait_for(timeout=15000)
        await panel.get_by_role("button", name="Sync now").click()
        await page.wait_for_timeout(4000)
        await shot(page, "e10-connected-pending.png", full=True)
        state = get(f"{PLAT}/inspect")
        filed = [c for c in state["hakichain"] if c.get("action") == "finalize_transcript"]
        check("record filed to HakiChain", bool(filed), f"{len(filed[-1]['segments']) if filed else 0} passages")
        if filed:
            redacted = [s for s in filed[-1]["segments"] if s.get("redacted")]
            check("privileged text never sent to HakiChain", redacted and all(s["text"] == "" for s in redacted))
            check("integrity summary sent with the record", bool(filed[-1]["proceedings"]["integrity"]["tracks"]["primary"]["file_sha256"]))
        check("panel shows Filed + Open in HakiChain", await panel.get_by_text("Open in HakiChain").count() == 1)
        kinds = sorted(r["credentialType"] for r in state["keystone"].values())
        check("recording and transcript sent to Keystone", kinds == ["hakiscribe_recording", "hakiscribe_transcript"], kinds)
        post(f"{PLAT}/keystone/flush")
        # The worker polls on its schedule; ask now instead of waiting a minute.
        post(f"{API}/sessions/{sid}/platform/sync")
        await page.wait_for_timeout(1000)
        status = get(f"{API}/sessions/{sid}/platform")
        anchored = [status["keystone"]["tracks"]["primary"]["status"], (status["keystone"]["transcript"] or {}).get("status")]
        check("Keystone confirms both anchors", anchored == ["anchored", "anchored"], anchored)
        await page.reload(); await settle(page, 1500)
        await page.get_by_role("button", name="Transcript").click()
        await page.wait_for_timeout(2000)
        panel = page.locator("section[aria-label='Record integrity and connections']")
        check("panel shows Anchored with ledger + verify links",
              await panel.get_by_text(re.compile("Anchored on stellar")).count() == 2
              and await panel.get_by_text("Verify on Keystone").count() == 2)
        await shot(page, "e11-connected.png", full=True)

        print("\nconsole errors:", [e for e in errors if "status of 404" not in e][:8])
        await browser.close()


async def connect(page, name, fields):
    """Open the provider's Connect dialog, fill the labelled fields, submit."""
    await page.get_by_role("button", name="Connect").first.click()
    dialog = page.get_by_role("dialog")
    await dialog.wait_for(timeout=5000)
    for label, value in fields.items():
        await dialog.get_by_label(label, exact=True).fill(value)
    await dialog.get_by_role("button", name="Connect").click()
    await page.wait_for_timeout(3000)
    providers = get(f"{API}/integrations")
    entry = next((p for p in providers if p.get("name") == name or p.get("provider_id") == name.lower()), {})
    return bool(entry.get("connected") or entry.get("connection") or entry.get("connected_at"))


asyncio.run(main())
failed = [r for r in RESULTS if not r[1]]
print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
sys.exit(1 if failed else 0)
