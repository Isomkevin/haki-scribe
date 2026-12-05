"""Capture a virtual hearing from this computer, end to end in real Chrome.

The fake microphone plays the advocate at this laptop; the "call" plays the remote voices.
Chrome's own tab picker cannot run headless in CI (tab capture needs a real display and
GPU), so the test stands in for the picker: getDisplayMedia returns what Chrome would — a
stream with the call's audio track and a video track. Everything after that is the real
app: notice step, mixing, the separate call track, sharing stopping, upload, record pass.

  python serve_call.py <folder with call.wav>   # CORS, port 8200
  python call_capture_flow.py mic_pad.wav

The API on :8000 must use a real speech model (e.g. on-device Whisper): two checks read the
transcript to tell the advocate's lines from the call's. Start it with a fresh
HAKISCRIBE_STORE so earlier runs don't leak in.
"""
import asyncio, json, os, re, sys, time, urllib.request
from playwright.async_api import async_playwright

WEB, API, CALL_WAV = "http://127.0.0.1:3000", "http://127.0.0.1:8000", "http://127.0.0.1:8200/call.wav"
MIC = sys.argv[1] if len(sys.argv) > 1 else "mic_pad.wav"
OUT = os.environ.get("OUT", ".")
PAD_S = float(os.environ.get("PAD_S", "10"))  # mic file's leading silence; the call starts then
RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + (f" — {detail}" if detail else ""), flush=True)


def get(path):
    return json.loads(urllib.request.urlopen(API + path).read())


async def main():
    async with async_playwright() as p:
        browser = await p.chromium.launch(executable_path="/usr/bin/google-chrome", args=[
            "--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream",
            f"--use-file-for-fake-audio-capture={MIC}%noloop", "--autoplay-policy=no-user-gesture-required"])
        ctx = await browser.new_context(permissions=["microphone", "clipboard-read", "clipboard-write"],
                                        viewport={"width": 1280, "height": 900})
        page = await ctx.new_page()
        # Stand-in for Chrome's tab picker: the shared tab's audio (the call) plus a video track.
        await page.add_init_script("""(() => { const md = navigator.mediaDevices; if (!md) return;
          md.getDisplayMedia = async () => {
            const ctx = new AudioContext();
            const data = await (await fetch('""" + CALL_WAV + """')).arrayBuffer();
            const audio = await ctx.decodeAudioData(data);
            const dest = ctx.createMediaStreamDestination();
            window.__playCall = () => { const src = ctx.createBufferSource(); src.buffer = audio; src.connect(dest); src.start(); };
            const canvas = document.createElement('canvas'); canvas.width = 2; canvas.height = 2;
            canvas.getContext('2d').fillRect(0, 0, 2, 2);
            const s = new MediaStream([dest.stream.getAudioTracks()[0], canvas.captureStream(1).getVideoTracks()[0]]);
            window.__shared = s; return s;
          }; })()""")
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        await page.goto(WEB + "/login"); await page.wait_for_load_state("networkidle"); await page.wait_for_timeout(800)
        await page.get_by_role("button", name="Use demo credentials").click()
        await page.wait_for_timeout(2500)
        await page.goto(WEB + "/new"); await page.wait_for_load_state("networkidle"); await page.wait_for_timeout(800)
        await page.get_by_placeholder(re.compile("Wanjiku")).fill("ELC 112 of 2025 — virtual mention")
        await page.get_by_role("button", name="Start recording").click()
        await page.get_by_text("Set up the room").wait_for(timeout=60000)
        mic_open = time.time()
        sid = re.search(r"/sessions/([0-9a-f-]{36})", page.url).group(1)
        await page.get_by_role("button", name=re.compile("Virtual hearing")).click()
        await page.get_by_text("Before you record").wait_for(timeout=5000)
        choose = page.get_by_role("button", name=re.compile("Choose the call"))
        check("can't capture until the recording notice is confirmed", await choose.is_disabled())
        await page.get_by_text("Everyone on the call knows it is being recorded").click()
        await choose.click()
        await page.get_by_text(re.compile("Capturing")).wait_for(timeout=15000)
        await page.wait_for_timeout(600)
        await page.screenshot(path=os.path.join(OUT, "v1-call-picked.png"), full_page=True)
        check("call tab shared with its audio", True)
        await page.wait_for_timeout(max(0, (mic_open + PAD_S - 1.5 - time.time()) * 1000))
        await page.get_by_role("button", name="Start recording").click()
        await page.get_by_text("Call audio on").wait_for(timeout=15000)
        # The hearing starts on the call when the advocate's mic content starts.
        await asyncio.sleep(max(0, mic_open + PAD_S - time.time()))
        await page.evaluate("window.__playCall()")
        check("recording shows the call is being captured", True)
        await asyncio.sleep(40)
        await page.screenshot(path=os.path.join(OUT, "v2-recording.png"), full_page=True)
        await asyncio.sleep(max(0, mic_open + PAD_S + 69 - time.time()))
        # The participant presses Chrome's "Stop sharing": the tracks end (as the browser fires it).
        await page.evaluate("window.__shared.getTracks().forEach(t => { t.stop(); t.dispatchEvent(new Event('ended')); })")
        await page.get_by_role("button", name="Share the call again").wait_for(timeout=10000)
        check("sharing stopped → mic keeps recording, offer to share again", True)
        await page.screenshot(path=os.path.join(OUT, "v3-call-lost.png"), full_page=True)
        await page.wait_for_timeout(3000)
        await page.get_by_role("button", name="Share the call again").click()
        await page.get_by_text("Call audio on").wait_for(timeout=10000)
        check("sharing again resumes the call track", True)
        await page.wait_for_timeout(2500)
        await page.get_by_role("button", name="Stop", exact=True).click()
        t = time.time()
        await page.get_by_text("Who was speaking?").wait_for(timeout=900000)
        check("record pass finished", True, f"{time.time() - t:.0f}s after Stop")
        await page.wait_for_timeout(1500)
        await page.screenshot(path=os.path.join(OUT, "v4-speakers.png"), full_page=True)

        detail = get(f"/sessions/{sid}")
        tracks = (detail.get("capture") or {}).get("tracks") or {}
        check("two tracks kept: microphone + call", set(tracks) == {"primary", "call"}, sorted(tracks))
        callt = tracks.get("call") or {}
        check("call track says what it is", (callt.get("source") or {}).get("kind") == "call_audio", callt.get("source"))
        check("recording notice stored with the track", (callt.get("consent") or {}).get("basis") == "told_everyone")
        gaps = [g for g in callt.get("gaps") or [] if "sharing" in (g.get("reason") or "")]
        check("gap marked where sharing stopped", gaps and 2500 <= gaps[0]["to_ms"] - gaps[0]["from_ms"] <= 8000,
              [(g.get("reason"), g["to_ms"] - g["from_ms"]) for g in callt.get("gaps") or []])
        check("the main recording has no gap (the mic kept going)", not (tracks["primary"].get("gaps") or []),
              tracks["primary"].get("gaps"))
        meta = (detail.get("record_pass") or {}).get("meta") or {}
        print("alignment:", json.dumps(meta.get("alignment"))[:200])
        segs = [s for s in detail["transcript"] if (s.get("source_raw") or {}).get("kind") == "speech"]
        by_track = {}
        for s in segs:
            by_track.setdefault((s.get("source_raw") or {}).get("best_track"), []).append(s)
        check("remote voices transcribed from the call track", len(by_track.get("call", [])) >= 4,
              {k: len(v) for k, v in by_track.items()})
        local = [s["text"] for s in by_track.get("primary", [])]
        check("advocate at this laptop transcribed from the mic", any("applicant" in t.lower() or "witness" in t.lower() for t in local), local[:3])
        for s in segs:
            print(f"  {s['start_ms']//1000:>3}s {s['speaker']:<10} [{(s.get('source_raw') or {}).get('best_track')}] {s['text'][:80]}")
        print("page errors:", errors[:3])
        await browser.close()


asyncio.run(main())
print(f"\n{sum(RESULTS)}/{len(RESULTS)} checks passed")
sys.exit(0 if all(RESULTS) else 1)
