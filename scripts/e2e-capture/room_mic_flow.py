"""Room mics by QR, end to end in two real browsers (two "phones").

Phone A records the main track; phone B opens the room-mic link from A's QR sheet and
records at the witness box. A stops → B stops and sends by itself → the record pass lines
the two up and uses the witness mic for the witness. See README.md, section 3.
"""
import asyncio, json, os, re, sys, time, urllib.request
from playwright.async_api import async_playwright

CHROME = os.environ.get("CHROME", "/usr/bin/google-chrome")
PRIMARY = sys.argv[1] if len(sys.argv) > 1 else "primary.wav"
WITNESS = sys.argv[2] if len(sys.argv) > 2 else "witness.wav"
LEAD_S = float(os.environ.get("LEAD_S", "15"))  # witness.wav starts this far into primary.wav
WEB = os.environ.get("WEB", "http://127.0.0.1:3000")
API = os.environ.get("API", "http://127.0.0.1:8000")
OUT = os.environ.get("OUT", ".")


def api(path, body=None, method=None):
    req = urllib.request.Request(f"{API}{path}", data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"}, method=method or ("POST" if body is not None else "GET"))
    return json.loads(urllib.request.urlopen(req).read())


def shot(name):
    return os.path.join(OUT, name)


async def phone(p, clip):
    browser = await p.chromium.launch(executable_path=CHROME, args=[
        "--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream",
        f"--use-file-for-fake-audio-capture={clip}%noloop", "--autoplay-policy=no-user-gesture-required"])
    ctx = await browser.new_context(permissions=["microphone"], viewport={"width": 430, "height": 932},
                                    device_scale_factor=2, is_mobile=True, has_touch=True)
    page = await ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    return browser, page, errors


async def main():
    sid = api("/sessions", {"title": "ELC 112 of 2025 — hearing", "source": "mic", "language_hint": "en"})["id"]
    print("session", sid)
    async with async_playwright() as p:
        a_browser, a, a_errors = await phone(p, PRIMARY)
        await a.goto(f"{WEB}/")
        await a.evaluate("""localStorage.setItem('hakiscribe.session', JSON.stringify({token:'demo', user:{email:'advocate@firm.test', name:'Advocate', demo:true}}))""")
        await a.goto(f"{WEB}/sessions/{sid}?fresh=true")
        await a.get_by_text("Set up the room").wait_for(timeout=60000)
        mic_open = time.time()  # primary.wav starts playing when the setup screen opens the mic
        await a.get_by_role("button", name="Courtroom").click()
        await a.get_by_role("button", name="Start recording").click()
        await a.get_by_text("Recording", exact=True).first.wait_for(timeout=20000)

        await a.get_by_role("button", name=re.compile("Room mics")).click()
        await a.get_by_role("button", name="Witness box").click()
        await a.get_by_alt_text(re.compile("Code for the Witness box")).wait_for(timeout=10000)
        await a.screenshot(path=shot("r1-qr-sheet.png"))
        join_url = api(f"/sessions/{sid}/room-mics")["mics"][0]["join_url"]
        print("join url", join_url[:60] + "…")

        b_browser, b, b_errors = await phone(p, WITNESS)
        await b.goto(join_url)
        await b.get_by_role("button", name="Start recording").wait_for(timeout=30000)
        await b.screenshot(path=shot("r2-join.png"))
        await asyncio.sleep(max(0, mic_open + LEAD_S - time.time()))
        await b.get_by_role("button", name="Start recording").click()  # witness.wav starts now
        await b.get_by_text("Stop and send now").wait_for(timeout=20000)
        await asyncio.sleep(8)
        await b.screenshot(path=shot("r3-room-mic-recording.png"))
        await a.screenshot(path=shot("r4-owner-sees-recording.png"))
        status = api(f"/sessions/{sid}/room-mics")["mics"][0]
        print("owner sees:", status["presence"])

        await b.get_by_role("button", name="Dark screen").click()
        await asyncio.sleep(max(0, mic_open + 58 - time.time()))  # end of the clip
        await a.keyboard.press("Escape")
        await a.get_by_role("button", name="Stop", exact=True).click()
        t = time.time()
        await b.get_by_text("Done, thank you").wait_for(timeout=90000)
        print("room mic sent its recording", round(time.time() - t, 1), "s after Stop")
        await b.screenshot(path=shot("r5-room-mic-done.png"))

        # The record pass re-runs when the room mic's track lands; wait for the run that used it.
        deadline = time.time() + 240
        state = {}
        while time.time() < deadline:
            state = api(f"/sessions/{sid}/record-pass")
            meta = state.get("meta") or {}
            if state.get("state") == "done" and "witness" in json.dumps(meta.get("alignment") or {}):
                break
            await asyncio.sleep(2)
        meta = state.get("meta") or {}
        print("record pass:", state.get("state"), "speakers", meta.get("speakers"))
        print("alignment:", json.dumps(meta.get("alignment", {}).get("witness", {}))[:200])
        print("speaker positions:", meta.get("speaker_positions"))
        print("witness suggestion:", {k: (v["role"], v["evidence"][:1]) for k, v in (meta.get("role_suggestions") or {}).items()})
        detail = api(f"/sessions/{sid}")
        tracks = [s.get("source_raw", {}).get("best_track") for s in detail["transcript"] if (s.get("source_raw") or {}).get("kind") == "speech"]
        print("passages by best mic:", {t: tracks.count(t) for t in set(tracks)})

        await a.reload()
        await a.get_by_text("Who was speaking?").wait_for(timeout=60000)
        await a.wait_for_timeout(1500)
        await a.screenshot(path=shot("r6-speakers.png"), full_page=True)
        print("position line shown:", await a.get_by_text(re.compile("Mostly heard on the")).count())
        listen = a.get_by_role("button", name="Listen to this speaker")
        for i in range(await listen.count()):
            await listen.nth(i).click()
            await a.wait_for_timeout(1200)
            print("listen", i, (await listen.nth(i).inner_text()).strip())
        print("errors A:", [e for e in a_errors if "favicon" not in e][:5])
        print("errors B:", [e for e in b_errors if "favicon" not in e][:5])
        await a_browser.close()
        await b_browser.close()


asyncio.run(main())
