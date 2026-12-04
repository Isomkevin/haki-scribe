"""Full flow in a real browser: setup → record (WAV as the mic) → dark screen → Stop →
verified upload → record pass → Speakers. See README.md."""
import asyncio, json, os, sys, time, urllib.request
CHROME = os.environ.get("CHROME", "/usr/bin/google-chrome")
CLIP = sys.argv[1] if len(sys.argv) > 1 else "four-speakers.wav"
WEB = os.environ.get("WEB", "http://127.0.0.1:3000")
from playwright.async_api import async_playwright

API = "http://127.0.0.1:8000"
req = urllib.request.Request(f"{API}/sessions", data=json.dumps({"title": "ELC 112 of 2025 — mention", "source": "mic", "language_hint": "en"}).encode(), headers={"Content-Type": "application/json"}, method="POST")
session = json.loads(urllib.request.urlopen(req).read())
SID = session["id"]
print("session", SID)

async def main():
    async with async_playwright() as p:
        browser = await p.chromium.launch(executable_path=CHROME, args=[
            "--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream",
            f"--use-file-for-fake-audio-capture={CLIP}%noloop",
            "--autoplay-policy=no-user-gesture-required"])
        ctx = await browser.new_context(permissions=["microphone"], viewport={"width": 430, "height": 932}, device_scale_factor=2, is_mobile=True, has_touch=True)
        page = await ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        await page.goto(f"{WEB}/")
        await page.evaluate("""localStorage.setItem('hakiscribe.session', JSON.stringify({token:'demo', user:{email:'advocate@firm.test', name:'Advocate', demo:true}}))""")
        await page.goto(f"{WEB}/sessions/{SID}?fresh=true")
        await page.get_by_text("Set up the room").wait_for(timeout=60000)
        await page.get_by_role("button", name="Courtroom").click()
        await page.wait_for_timeout(1500)
        await page.screenshot(path="1-setup.png", full_page=True)
        await page.get_by_role("button", name="Start recording").click()
        await page.get_by_text("Recording", exact=True).first.wait_for(timeout=20000)
        await page.wait_for_timeout(30000)
        await page.screenshot(path="2-recording.png", full_page=True)
        await page.get_by_role("button", name="Dark screen").click()
        await page.wait_for_timeout(1500)
        await page.screenshot(path="3-dark.png")
        # press and hold to wake
        box = await page.locator("[aria-label^='Recording continues']").bounding_box()
        await page.mouse.move(box["x"] + 100, box["y"] + 200)
        await page.mouse.down(); await page.wait_for_timeout(900); await page.mouse.up()
        await page.wait_for_timeout(30000)
        await page.get_by_role("button", name="Stop").click()
        t = time.time()
        await page.get_by_text("Transcribing the full recording").wait_for(timeout=60000)
        await page.wait_for_timeout(2500)
        await page.screenshot(path="4-record-pass.png", full_page=True)
        await page.get_by_text("Who was speaking?").wait_for(timeout=180000)
        print("record pass took", round(time.time() - t, 1), "s")
        await page.wait_for_timeout(1000)
        await page.screenshot(path="5-speakers.png", full_page=True)
        listen = page.get_by_role("button", name="Listen to this speaker").first
        await listen.click()
        await page.wait_for_timeout(1500)
        print("listen button text:", await listen.inner_text())
        use = page.get_by_role("button", name="Use this role")
        print("suggestions shown:", await use.count())
        if await use.count():
            await use.first.click()
        await page.get_by_label("Name for Speaker 1").fill("Hon. Lady Justice Mugo")
        await page.wait_for_timeout(500)
        await page.screenshot(path="6-speakers-filled.png", full_page=True)
        print("page errors:", [e for e in errors if "favicon" not in e][:8])
        await browser.close()

asyncio.run(main())
state = json.loads(urllib.request.urlopen(f"{API}/sessions/{SID}/record-pass").read())
print("pass:", state["state"], "speakers:", state["meta"]["speakers"], "segments:", state["meta"]["segments"], "diar:", state["meta"]["diarization"].get("backend"))
print("roles:", {k: v["role"] for k, v in state["meta"]["role_suggestions"].items()})
detail = json.loads(urllib.request.urlopen(f"{API}/sessions/{SID}").read())
print("capture:", json.dumps({k: detail["capture"]["tracks"]["primary"].get(k) for k in ("container","sample_rate","preset","room_mode","gaps")}))
print("first lines:", [(s["speaker"], s["text"][:40]) for s in detail["transcript"][:6]])
