"""Engine recovery check: headless Chrome + fake mic; suspends audio and pulls the mic mid-recording.
Build first (see README.md)."""
import asyncio, base64, functools, http.server, json, os, subprocess, sys, threading
from pathlib import Path
HERE = Path(__file__).resolve().parent
CHROME = os.environ.get("CHROME", "/usr/bin/google-chrome")
from playwright.async_api import async_playwright

def serve():
    h = functools.partial(http.server.SimpleHTTPRequestHandler, directory=HERE / "out")
    http.server.ThreadingHTTPServer(("127.0.0.1", 8765), h).serve_forever()
threading.Thread(target=serve, daemon=True).start()

async def scenario(page, preset):
    sid = await page.evaluate(f"run('{preset}')")
    await page.wait_for_timeout(6000)
    # 1) OS suspends audio (like a lock / call) for 4 s
    await page.evaluate("window.engine.context.suspend()")
    await page.wait_for_timeout(4000)
    # watchdog should have marked the gap and resumed the context itself
    await page.wait_for_timeout(2000)
    # 2) microphone taken away (unplugged / revoked)
    await page.evaluate("dropMic()")
    await page.wait_for_timeout(13000)
    out = await page.evaluate(f"finish('{sid}')")
    log = await page.evaluate("log")
    return out, log

async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch(executable_path=CHROME, args=[
            "--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream", "--autoplay-policy=no-user-gesture-required"])
        ctx = await b.new_context(permissions=["microphone"])
        page = await ctx.new_page()
        page.on("console", lambda m: print("console:", m.text) if m.type in ("error","warning") else None)
        await page.goto("http://127.0.0.1:8765/index.html")
        await page.wait_for_function("typeof window.run === 'function'")
        for preset in ("court_record", "standard"):
            out, log = await scenario(page, preset)
            rec = out["rec"]
            print(f"== {preset}: container={rec['container']} rate={rec['sampleRate']} duration_ms={rec['durationMs']} segments={rec['segmentCount']}")
            print("   gaps:", json.dumps(rec["gaps"]))
            print("   resumed events:", sum(1 for e in log if 'resumed' in e))
            print("   applied processing:", json.dumps(rec["processing"]["applied"]))
            print("   segments:", out["segments"])
            # rebuild file and check it decodes as one continuous recording
            data = await page.evaluate(f"""(async () => {{
              const {{ listSegments }} = await import('/harness.js').catch(()=>({{}}));
              return null; }})()""")
            blob_b64 = await page.evaluate(f"""(async () => {{
              const req = indexedDB.open('hakiscribe-capture');
              const db = await new Promise(r => req.onsuccess = () => r(req.result));
              const rows = await new Promise(r => {{ const q = db.transaction('segments').objectStore('segments').getAll(); q.onsuccess = () => r(q.result); }});
              const mine = rows.filter(x => x.sessionId === 'e2e-{preset}').sort((a,b)=>a.index-b.index);
              const buf = new Uint8Array(await new Blob(mine.map(m=>m.data)).arrayBuffer());
              let s=''; for (let i=0;i<buf.length;i+=0x8000) s+=String.fromCharCode(...buf.subarray(i,i+0x8000));
              return btoa(s);
            }})()""")
            raw = base64.b64decode(blob_b64)
            path = str(HERE / "out" / f"{preset}.bin")
            open(path, "wb").write(raw)
            if rec["container"] == "pcm_s16le":
                secs = len(raw) / 2 / rec["sampleRate"]
                print(f"   kept PCM: {secs:.1f}s of audio")
            else:
                r = subprocess.run(["ffprobe","-v","error","-show_entries","format=duration:stream=codec_name","-of","json",path],capture_output=True,text=True)
                print("   ffprobe:", r.stdout.replace("\n"," ")[:200], r.stderr[:200])
                r2 = subprocess.run(["ffmpeg","-v","error","-i",path,"-f","null","-"],capture_output=True,text=True)
                print("   full decode errors:", r2.stderr.strip()[:300] or "none")
        await b.close()
asyncio.run(main())
