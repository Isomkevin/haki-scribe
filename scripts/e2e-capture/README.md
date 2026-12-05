# Capture & record-pass browser checks

Device-free checks run in headless Chrome. They cover what unit tests can't: real
microphone APIs, the audio worklet, IndexedDB, MediaRecorder, and the full UI flow.

## 1. Recovery (lock / call / unplugged mic)

```bash
mkdir -p out && cp ../../public/capture-worklet.js out/
npx esbuild recovery-harness.ts --bundle --format=esm --outfile=out/harness.js
echo '<!doctype html><script type="module" src="/harness.js"></script>' > out/index.html
python recovery_check.py
```
Expected on both presets: one gap of about 3 s marked and resumed. After the mic is pulled,
recording continues. The kept audio is the wall time minus the gap, and the WebM file
decodes from end to end with no errors (one continuous file).

## 2. Full flow (setup → record → Stop → record pass → Speakers)

```bash
# multi-speaker test clip (sherpa-onnx's 4-speaker sample)
curl -L -o four-speakers.wav https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-segmentation-models/0-four-speakers-zh.wav
(cd ../../hakiscribe-backend && python -m app.services.diarization --fetch-models)
uvicorn fake_backend:app --port 8000          # real API, scripted transcription (no keys)
VITE_API_BASE_URL=http://127.0.0.1:8000 npx vite dev --port 3000   # from the repo root
python full_flow.py four-speakers.wav
```
Expected: the record pass finishes; 4 speakers are told apart with role suggestions; Listen plays a sample.
Screenshots are written next to the script.

## 3. Room mics by QR (two phones)

Two browsers, each with its own fake mic: `primary.wav` (everyone, far away) and `witness.wav`
(one speaker close up, starting 15 s into the primary). Build them from the four-speaker clip
with the generator in `tests/test_multitrack.py` (same gains), then with the two servers above:

```bash
HAKISCRIBE_JOIN_SECRET=e2e uvicorn fake_backend:app --port 8000
python room_mic_flow.py primary.wav witness.wav
```
Expected: the owner sees the witness phone as Recording; after Stop the room mic sends by itself
("Done, thank you"); alignment ≈ 15 000 ms with confidence > 0.8; one speaker is "Mostly heard on
the Witness box mic" and their passages use that mic.

## 4. The whole app, standalone then connected

`fake_platforms.py` stands in for HakiChain's `hakiscribe-ingress` and Keystone's API with the
same request and response shapes.

```bash
uvicorn fake_platforms:app --port 8100
HAKICHAIN_API_BASE=http://127.0.0.1:8100/hakichain HAKICHAIN_SUPABASE_ANON_KEY=anon \
  HAKISCRIBE_JOIN_SECRET=e2e uvicorn fake_backend:app --port 8000
VITE_API_BASE_URL=http://127.0.0.1:8000 npx vite dev --port 3000
python full_app_e2e.py four-speakers.wav     # 35 checks; screenshots e1…e11
```

## 5. Capturing a virtual hearing from this computer

```bash
python serve_call.py <folder with call.wav>     # the remote voices, CORS, port 8200
python call_capture_flow.py mic_pad.wav          # the advocate at the laptop as the mic
```
13 checks: notice step, sharing, the separate call track, stop sharing → gap + share again,
consent and source stored, remote voices transcribed from the call track.
The last two checks read the words, so run the API with a real speech model, not the
scripted `fake_backend` (whose fixed lines cannot tell the advocate from the call).

**Clean state:** the API keeps sessions and connector settings in `data/` next to where it
runs. Start each run with `HAKISCRIBE_STORE=/tmp/e2e/store.json` (a new folder), or the
full-app test's *Standalone* check sees the previous run's connections.

