# HakiScribe audio capture: room pickup, speakers, quality, mobile-native

Status: **Phases 1 and 2 implemented (web + API) · native app deferred until adoption (§13.6)**. Author: Claude with Kevin, 4 Dec 2026.
Scope: how HakiScribe hears a room (courtroom, chambers, boardroom, client meeting), tells
speakers apart, lets the user choose audio quality, and does all of it natively on phones
at the scale of many courtrooms.

Deferred (Kevin, 4 Dec): anchoring recording hashes to **Keystone**. This design keeps
per-segment SHA-256 hashes on device so Keystone can be added later without re-architecture.

---

## 1. What the code does today (verified)

| # | Finding | Where | Effect in a room |
|---|---|---|---|
| F1 | `getUserMedia({ audio: true })` with no constraints | `app.tsx` ~L1452 | Browsers default `echoCancellation`, `noiseSuppression`, `autoGainControl` to **on**. These are tuned for one person close to the phone; voices across a courtroom are treated as noise and removed or pumped. This is the main reason far speakers vanish. |
| F2 | No input device choice | `app.tsx` | Cannot use a USB/boundary/conference mic, a court line feed, or pick the right phone mic. |
| F3 | `new MediaRecorder(stream)` with no `mimeType` / `audioBitsPerSecond` | `app.tsx` ~L1473 | Quality is whatever the browser picks; differs on Chrome (WebM/Opus) vs Safari (MP4/AAC). No user control, no record of what was used. |
| F4 | `recorder.start(3000)` and each 3 s blob sent to Whisper on its own | `app.tsx` ~L1482, `stream.py` | With a timeslice, **only the first blob carries the WebM header**; later blobs are header-less fragments that most decoders reject or mis-decode. `chunk_filename()` defaults them to `.webm` but cannot repair them. Also: fixed 3 s cuts split words and sentences, and `stream.py` assumes every chunk is exactly 3000 ms, so timestamps drift. |
| F5 | Speaker = previous segment's speaker, else `"Speaker 1"` | `stream.py` L33–38 | **Every live mic session is one speaker.** No diarization on the live path. The Speakers screen then has only "Speaker 1" to rename. |
| F6 | Diarization exists only for uploaded hearings (`transcribe_file(diarize=…)` → local Whisper + pyannote), never run | `transcription.py` L242, `hearing_pipeline.py` | Code is there; not wired to mic sessions; not verified (`08-implementation-status.md` D10). |
| F7 | Full audio kept only in browser memory (`audioChunks`), uploaded only for Sahara refine | `app.tsx` | A tab crash, phone call, screen lock or low-memory kill during a 3-hour hearing **loses the recording**. Production stream says "audio is not stored here". No durable record. |
| F8 | Web-only PWA; no Wake Lock, no background capture | `pwa-register.tsx` | iOS/Android suspend web audio when the screen locks or the app is backgrounded. Unusable as an all-day court tool. |
| F9 | One recording device per session | whole flow | One phone on counsel's table cannot hear the witness box and the bench equally. |

None of these is a model-quality problem. F1, F4, F5 and F7 are the ones that make the
transcript wrong today; F8 and F9 are what stop it working in a courtroom.

---

## 2. The rooms we must work in

| Setting | Distance / acoustics | Who speaks | What matters most |
|---|---|---|---|
| Open court / mention | 3–10 m, hard walls, echo, fans, corridor noise | Judge/Magistrate, Court Assistant, counsel (2+), witness, accused, interpreter | Every party audible; roles correct; interpreter turns kept; survives 3+ hours |
| Chambers / in-camera | 1–3 m, small room | Judge, counsel | Privacy, consent, off-record moments |
| Virtual / hybrid hearing | Laptop speaker + people in room | Remote parties + in-room | Capture both the call audio and the room |
| Client meeting / boardroom | 1–4 m round a table | Lawyer, client(s), others | Names, quick setup, quiet UX |
| Field (police station, site visit) | Open air, wind, movement | Few | Phone-only, offline, low data |

Design rule: **one phone on a table must work acceptably; more mics must make it better,
never more complicated.**

---

## 3. Solution overview

```
                 ┌──────────────── Capture devices ────────────────┐
  Primary phone ─┤ native capture (no voice processing)            │
  Extra phones  ─┤  ↳ joined by QR as "room mics" (bench, witness) │
  USB / line-in ─┤  ↳ external mic or court PA feed                │
                 └───────────────┬─────────────────────────────────┘
                                 │ each device:
                                 │  • durable local recording at chosen quality (segments, hashed)
                                 │  • 16 kHz PCM frames for live captions (seq + device clock)
                                 ▼
                 FastAPI live gateway (per-session, per-device tracks)
                   • VAD segmentation (no fixed 3 s cuts)
                   • streaming ASR → live captions (provisional)
                                 │  after Stop / on upload complete
                                 ▼
                 Final pass on full-quality audio
                   • ASR on whole recording (better model)
                   • diarization + channel energy + voice enrolment
                   • role mapping (Judge, Counsel for…, Witness, Interpreter)
                                 ▼
                 Speakers screen (confirm roles) → Privilege → Action Tray
```

Two transcripts, honestly labelled:
- **Live captions** — fast, provisional, for following along.
- **Record transcript** — produced after the hearing from the full-quality audio with
  diarization. This is the one used for detection, drafting and filing.

---

## 4. Problem 1 — several speakers across the room

### 4.1 Capture without voice processing
- **Web:** `getUserMedia({ audio: { deviceId, echoCancellation: false, noiseSuppression: false, autoGainControl: false, channelCount: 1 } })`. Exception: "Virtual hearing on this laptop" keeps echo cancellation on, because the laptop speaker plays the call.
- **iOS native:** `AVAudioSession` category `.playAndRecord` / `.record`, mode **`.measurement`** (minimal system processing). Not `.voiceChat`.
- **Android native:** `AudioSource.UNPROCESSED` where `AudioManager.PROPERTY_SUPPORT_AUDIO_SOURCE_UNPROCESSED` is true, else `VOICE_RECOGNITION`. Not `VOICE_COMMUNICATION`.
- Our own, controlled processing instead (server side, on the ASR copy only — the archive stays untouched):
  - per-segment loudness levelling so a quiet witness and a loud advocate land at the same level;
  - light denoise (RNNoise or DeepFilterNet);
  - optional dereverberation (WPE) for echoey courtrooms.

### 4.2 More microphones, not better guesses
- **Room mics by QR:** the session owner shows a QR; other phones (a colleague's, a clerk's, a spare device) scan and join as named positions: *Bench*, *Witness box*, *Counsel — Applicant*, *Counsel — Respondent*, *Gallery*. Each sends its own track.
- Each track is kept separately (never mixed before diarization). The loudest track at a moment is strong evidence of who is speaking; combined with diarization this gives role labels almost for free.
- Clock alignment: each device sends monotonic timestamps + periodic server pings; final alignment by cross-correlating overlapping audio.
- **External inputs:** USB-C / Lightning mics, boundary mics, and a line feed from a court PA or recording desk where one exists. Shown in a device picker with a live level meter.
- **Bluetooth warning:** Bluetooth headsets record through the hands-free profile (8–16 kHz), which is poor for a record. The app labels these "Low quality — not for the record".

### 4.3 Who is speaking
1. **Diarization on the final pass** — pyannote (already coded behind `WITH_DIARIZATION`) for self-hosted/GPU; sherpa-onnx diarization as the light CPU/on-device option. Cloud ASR with diarization stays selectable in hybrid mode.
2. **Multi-track evidence** (4.2) fused with diarization clusters.
3. **Voice enrolment (opt-in):** a lawyer records ~10 s once; their voice print is stored in their vault and auto-labels them in every session. Courts: optional per-session enrolment ("Counsel, please state your name for the record" — which courts already do — becomes the enrolment sample).
4. **Roles, not just names:** labels come from a court role list (Judge/Magistrate, Court Assistant, Counsel for the Applicant/Plaintiff/Prosecution, Counsel for the Respondent/Defendant/Defence, Witness, Accused, Interpreter, Other), pre-filled from the hearing/cause-list record when the session is linked to a hearing.
5. **Interpreter turns:** an interpreted exchange is kept as two linked turns (original language + interpretation), never merged.

### 4.4 Live path fixes (needed regardless of native)
- Send **PCM16 16 kHz frames** (AudioWorklet on web, native callback on mobile) with sequence numbers, instead of MediaRecorder fragments. Fixes F4.
- Server-side **Silero VAD** to cut at pauses; lower threshold for far speech; carry ~0.5 s overlap.
- Real timestamps from sample counts, not `chunk_ms = 3000`.
- Reconnect with buffered resend; captions resume without gaps.

---

## 5. Problem 2 — choosing audio quality

Two separate settings, both shown at session start and saved per workspace.

### 5.1 Recording quality (what is kept)

| Preset | Format on device | Approx. size / hour | Upload behaviour | For |
|---|---|---|---|---|
| **Data saver** | Opus, 16 kHz mono, 24 kbps | ~11 MB | Any network | Field work, low data |
| **Standard** (default) | Opus, 48 kHz mono, 48 kbps | ~22 MB | Any network | Meetings, chambers |
| **Court record** | Lossless, 48 kHz mono (WAV on device → FLAC in storage) | ~200 MB as FLAC | Wi-Fi by default; live captions still stream at 16 kHz | Hearings, depositions, anything evidential |
| **Multi-track** | Court record per device | ~200 MB × devices | Wi-Fi | Rooms with room mics |

- The live caption stream is always 16 kHz PCM regardless of preset, so quality choice never slows captions.
- Every session stores its capture metadata: preset, codec, sample rate, device model, input source, processing flags, per-segment hashes. A record must be able to say how it was made.
- Web limitation: browsers cannot encode FLAC natively; on web "Court record" writes PCM from the AudioWorklet into OPFS and converts on upload.

### 5.2 Transcription quality (speed vs accuracy)

| Preset | Live | Final pass |
|---|---|---|
| Fast | small model | medium / cloud default |
| Balanced (default) | small model | large-v3-turbo or Sahara for EN/SW code-switch |
| Accurate | small model | large-v3 + diarization + denoise; Sahara hybrid for Kiswahili |

(Matches the finding in `10-decisions-and-risks.md` that `small` is not fit for a Kiswahili record.)

---

## 6. Mobile-native, properly

**Recommendation: Capacitor shell around the existing React app + one custom native audio plugin.**
The UI, routing and API client are reused; only capture moves to native code.

| Need | iOS | Android |
|---|---|---|
| Record with screen locked / app backgrounded | `UIBackgroundModes: audio`, active `AVAudioSession` | Foreground service, type `microphone` (required since Android 14), persistent notification |
| No voice processing | mode `.measurement` | `UNPROCESSED` / `VOICE_RECOGNITION` |
| External mics / line-in | `AVAudioSession.availableInputs`, `setPreferredInput` | `AudioManager.getDevices(GET_DEVICES_INPUTS)`, `setPreferredDevice` |
| Interruptions (phone call, alarm) | `AVAudioSession.interruptionNotification` → mark gap, auto-resume | Audio focus + `onAudioFocusChange` → mark gap, resume |
| Durable recording | Segmented files in app sandbox, each hashed, survives crash | same |
| Encoding | AAC/Opus for Standard, PCM/FLAC for Court record | MediaCodec Opus/AAC, PCM/FLAC |
| Upload | Background `URLSession`, resumable | WorkManager, resumable, Wi-Fi constraint |

Native plugin API (TypeScript side, shared with a web fallback):

```ts
interface CaptureEngine {
  listInputs(): Promise<AudioInput[]>;            // built-in, USB, wired, BT (flagged low quality)
  start(opts: {
    sessionId: string; inputId?: string;
    preset: "data_saver" | "standard" | "court_record";
    position?: "primary" | "bench" | "witness" | "counsel_applicant" | "counsel_respondent" | "gallery";
    roomMode: "in_person" | "virtual_on_this_device";
  }): Promise<void>;
  onLevel(cb: (dbfs: number) => void): Unsubscribe;      // meter + "too quiet" warning
  onLiveFrame(cb: (pcm16: ArrayBuffer, seq: number, tMs: number) => void): Unsubscribe;
  onGap(cb: (g: { fromMs: number; toMs: number; reason: string }) => void): Unsubscribe;
  stop(): Promise<RecordingManifest>;             // segments, hashes, metadata
}
```

`WebCaptureEngine` (AudioWorklet + OPFS + Wake Lock) implements the same interface, so
laptops and desktop browsers keep working and the PWA stays a valid fallback.

---

## 7. UX for lawyers and courts

- **Session start sheet** (one screen): Where are you? (Courtroom / Chambers / Meeting / Virtual hearing) → sets processing defaults. Quality preset. Mic picker with live meter. "Add room mic" → QR.
- **Room check (30 s, optional, recommended in court):** each party says their name/role; the app shows a green/amber/red bar per party and suggests moving a phone. Doubles as voice enrolment.
- **While recording:** big timer, level meter, per-device status dots, "Gap" markers if a device dropped, Flag and Off-record buttons (existing). Works with the screen off.
- **Lock-screen / notification controls:** Flag, Off-record, Stop.
- **After Stop:** "Live captions are provisional. Building the record transcript…" then the Speakers screen shows role suggestions with confidence and a 3-second audio sample per speaker to confirm.
- **Plain disclosures:** a recording-in-progress indicator visible to the room on request (court etiquette), and a consent note for client meetings.

---

## 8. Scale (many courtrooms, poor connectivity)

- **Offline-first:** recording never depends on the network. Live captions are a bonus when connected; the record transcript is built when the audio arrives.
- **Resumable chunked upload** (tus-style) of hashed segments; server verifies hashes on arrival.
- **Cost control:** VAD drops silence before ASR (courts have long silences); live ASR on a shared faster-whisper GPU pool with per-tenant queues instead of one API call per 3 s per room.
- **Storage:** recordings in object storage (S3-compatible) per tenant, lifecycle rules per firm retention policy; local volume only for `local_only` deployments (ADR-008 stands).
- **Observability:** per-session capture health (dropped frames, gaps, input level distribution, devices) so support can answer "why is this part missing?".

---

## 9. Decisions (Kevin, 4 Dec 2026)

1. **Native shell: Capacitor** around the current React app + one custom audio plugin — **deferred (4 Dec, later): build only after significant adoption justifies it**; the web workarounds (§12.3) carry the product until then.
2. **Room mics by QR: in the first release** (Phase 4 moves ahead of scale work).
3. **Courtroom default: Court record** (lossless, uploads on Wi-Fi by default).
4. Keystone anchoring of recording hashes: **later** (chain hash already computed and stored).

## 10. Delivery plan

| Phase | Work | Fixes |
|---|---|---|
| 1. Capture core | `CaptureEngine` interface; `WebCaptureEngine` (constraints off, device picker, AudioWorklet PCM live stream, OPFS durable segments, Wake Lock); quality + transcription presets in Settings and session start; capture metadata on session | F1–F4, F7 |
| 2. Live gateway + final pass | PCM WebSocket protocol with seq/timestamps; Silero VAD; real timestamps; post-Stop final pass on full audio with diarization (pyannote / sherpa-onnx); role list on Speakers screen | F4, F5, F6 |
| 3. Native | Capacitor shell; iOS + Android capture plugin (background, unprocessed source, external inputs, interruptions); resumable background upload | F8 |
| 4. Room mics | QR join, per-device tracks, clock alignment, track-energy + diarization fusion, room check + enrolment | F9 |
| 5. Scale & record integrity | GPU ASR pool + queues, tenant object storage, capture health dashboard; Keystone anchoring of segment hashes (deferred) | — |

Tests to add per phase: decode test proving every streamed unit is independently decodable;
far-field fixture clips (speaker at 1 m / 4 m / 8 m) with WER per distance; diarization error
rate on a 4-party mock hearing; crash-mid-recording recovery test; background/lock-screen
test on a real iPhone and a mid-range Android.


---

## 11. Phase 1 — what shipped (4 Dec 2026)

| Area | Files | Fixes |
|---|---|---|
| Presets (room mode, recording quality, constraints, input classification) | `src/lib/capture/presets.ts` | F1, F2, F3 |
| PCM / protocol v2 framing / WAV / SHA-256 | `src/lib/capture/pcm.ts` | F4 |
| Audio worklet (raw samples off the audio thread) | `public/capture-worklet.js` | F4 |
| Capture engine: native-rate capture, own resampling, live PCM stream with offline queue + reconnect, kept recording in hashed 10 s segments, gap detection (calls, interruptions, unplugged mic), screen wake lock | `src/lib/capture/web-engine.ts` | F1–F4, F7, part of F8 |
| Crash-proof device store (IndexedDB) | `src/lib/capture/segment-store.ts` | F7 |
| Resumable upload + verified complete, Wi-Fi policy for Court record | `src/lib/capture/uploader.ts`, `recording-actions.ts` | F7 |
| Setup sheet (room, quality with MB/hour, mic picker, live level meter, Bluetooth warning) | `src/components/hakiscribe/capture-setup.tsx` | F2, F3 |
| Pending-recording bar (survives leaving the screen; Upload now / Save copy; auto-retry when back online) | `src/components/hakiscribe/pending-recording.tsx` | F7 |
| Recording screen wired to the engine; quality + live status badges; level meter | `src/components/hakiscribe/app.tsx` | — |
| Settings → Workspace: usual room + recording quality | `settings.tsx`, `workspace-settings.ts` | F3 |
| Backend protocol v2: adaptive-energy VAD segmenter (far-field floor −55 dBFS, follows room noise), real timestamps, silence never sent to ASR, gap/dedupe handling, stop→done drain; v1 clients still work | `app/services/live_audio.py`, `live_stream.py`, `routers/stream.py`, `routers/production_sessions.py` | F4 |
| Session recordings: per-segment SHA-256 verify, resumable, WAV assembly (FLAC when ffmpeg present), chain hash, S3 mirror via streaming upload, capture metadata on the session | `app/services/session_recordings.py`, `routers/sessions.py`, `models/schemas.py` (`Session.capture`, `RecordingManifest`) | F7 |

Endpoints (demo/workspace API):
`PUT /sessions/{id}/recording/{track}/segments/{index}` (header `X-Content-SHA256`) ·
`GET /sessions/{id}/recording/{track}/segments` ·
`POST /sessions/{id}/recording/{track}/complete` (RecordingManifest) ·
`GET /sessions/{id}/recording/{track}`.

Verification done in the cloud workspace (not on a device):
- Backend: 19 new tests pass — `tests/test_live_audio.py`, `tests/test_session_recordings.py`, `tests/test_live_stream_ws.py` (real WebSocket through the router with a fake ASR: hello → frames → stop → done; bad hello refused; legacy blobs still work).
- Frontend: 12 new vitest tests pass (`src/lib/capture/capture.test.ts`); `tsc` clean for all new/changed code (6 pre-existing errors in tracker/contact/privacy untouched); `vite build` succeeds.

Not yet verified — needs a real device:
- Recording on iPhone Safari and a mid-range Android Chrome, screen on, 30+ minutes.
- Far-field check in a real room (speaker at 1 m / 4 m / 8 m) — tune `SegmenterConfig.min_speech_dbfs` / `margin_db` from that.
- Upload of a long Court record on Wi-Fi and a resume after killing the tab mid-upload.

Known limits of Phase 1:
- ~~Production (firm) API has no recording endpoints~~ — done in Phase 1.1 (§12).
- Web cannot record while the screen is locked; Phase 1.1 adds the web workarounds (§12) and Phase 3 (Capacitor) removes the limit.
- Live captions keep provisional speaker labels; real speakers/roles come with the Phase 2 post-Stop diarization pass.
- Sahara refine still only runs on recordings up to ~12 MB (~90 s); longer ones keep live captions.

Next order of work (per decisions, see also §12): Phase 2 (final pass + diarization + roles), then Phase 4 (room mics by QR) and Phase 3 (Capacitor) together — both ship in the first release — then Phase 5.


---

## 12. Phase 1.1 — follow-ups (4 Dec 2026)

### 12.1 Firm (production) API recordings
`PUT|GET /production/{id}/recording/{track}/segments[/{index}]`, `POST /production/{id}/recording/{track}/complete`, `GET /production/{id}/recording/{track}` (`app/routers/production_sessions.py`).
- Verified firm membership + session/matter access on every call (`require_organisation`, `require_session_access`); CSRF on writes.
- Audio stored under `orgs/<organisation>/sessions/<session>/<track>/` (and the same S3 key prefix) — one firm's files never share a path with another's.
- On complete: an append-only `capture` record (manifest + stored file + hashes) and a `recording_completed` audit event (preset, segments, bytes, chain hash, file hash, gap count). Downloads write `recording_downloaded`.
- `GET /production/{id}` now returns `capture`, rebuilt from the records.
- **Needs migration `006_session_capture_records.sql`** (adds `capture` to the `haki_session_records.record_type` check) before deploying.
- Tests: `tests/test_production_recordings.py` — full flow, another firm gets 404, writes without CSRF get 403.
- Limit: segments are on the API instance's volume until complete; running more than one API instance needs the segment store on shared storage (S3) — Phase 5.

### 12.2 Microphones from free to firm-standard
Shown on the setup sheet ("Better sound on a budget", filtered by room) from `src/lib/capture/hardware.ts`. Approximate Nairobi retail, Dec 2026:

| Option | Example | Approx. price | Best for |
|---|---|---|---|
| Better placement (nearest the quietest party, on a cloth, away from fans) | the phone you have | Free | all rooms |
| A second phone as a room mic (own track; QR join in Phase 4) | any spare phone | Free | courtroom, meeting |
| Clip-on mic with ~6 m cable — clip at witness box/bench, phone stays with you | Boya BY-M1 type | KSh 1,900–3,200 | courtroom, chambers |
| Two clip-on mics into one plug | Boya BY-M1DM type | ~KSh 2,300 | courtroom, meeting |
| USB table speakerphone | Anker PowerConf S330 type | ~KSh 11,000 | chambers, meetings, virtual |
| Firm-standard speakerphone | Jabra Speak 510 / 750 type | KSh 22,500–35,000 | meeting rooms |

Clip-on mics need a headphone jack or a USB-C/Lightning headphone adapter. No Bluetooth options: hands-free Bluetooth records at telephone quality. The input picker now recognises lavalier/lapel mics as wired.

### 12.3 Screen-lock workaround on the web
No browser keeps recording from a locked iPhone, so the web build works around it in three layers:
1. **Don't lock:** screen wake lock while recording, plus a **Dark screen** mode (black, press-and-hold to return) that keeps the phone awake without lighting the room and protects against accidental taps. iPhone tips on the setup sheet: Auto-Lock → Never, and Guided Access to keep HakiScribe on screen.
2. **Recover automatically:** a 1-second watchdog notices when audio stops (lock, call, app switch, unplugged mic), marks the gap, and re-opens the microphone as soon as the page is visible again. Compressed recordings now come from the audio graph rather than the raw mic, so the kept recording continues as **one file** after the mic is re-opened. The user gets a vibration and a notice stating how many seconds were not captured; the count shows on screen and every gap is in the manifest.
3. **Lock-safe fallback:** record with the phone's own recorder app (keeps recording when locked) and **Import a recording** on the setup sheet. The file is split, hashed and uploaded through the same resumable path (M4A, AAC, WAV, MP3, OGG/Opus, WEBM, 3GP/AMR, up to 2 GB), kept byte-for-byte, with its file name and timestamps in the manifest. Its transcript comes with the Phase 2 record pass.

Native lock-screen recording (iOS background audio, Android foreground service) remains Phase 3.

### 12.4 Phases remaining
Superseded by §13.6.


---

## 13. Phase 2 — the record pass (4 Dec 2026)

Live captions are a first draft. After Stop (or an import), once the kept recording is
uploaded and verified, the **record pass** rebuilds the transcript from the full
recording with speakers, then hands over to the Speakers screen.

### 13.1 Pipeline (`app/services/record_pass.py`)
1. **Decode** any kept or imported file to 16 kHz mono PCM, streamed from disk
   (`audio_decode.py`; ffmpeg from PATH or the `imageio-ffmpeg` wheel, so it works on Render's native runtime).
2. **Tell speakers apart** (`diarization.py`): sherpa-onnx, CPU only, no torch.
   pyannote segmentation-3.0 (int8) and CAM++ voice embeddings (zh/en).
   - It handles long hearings in 10-minute windows, and links speakers across windows
     by voice similarity, so one advocate keeps one label all day.
   - Measured here: about 0.075× real time on 2 threads, so a 3-hour hearing takes roughly 15 minutes.
   - With the same 4 voices played twice across two windows, it found 4 speakers with
     identical labels the second time.
3. **Find speech**: the same VAD as live capture, with passages then **split at every speaker change**.
   - Real rooms rarely fall silent, so energy VAD alone ran several speakers into one 25 s passage.
   - The browser test caught this; with the split, each passage has one voice.
4. **Transcribe** each passage with the active ASR provider, 4 at a time (`HAKISCRIBE_RECORD_PASS_CONCURRENCY`), with one retry.
   - Failures stay visible as "[Not transcribed… Listen to the recording.]".
   - If more than half the passages fail, the pass errors instead of producing a thin record.
   - With local Whisper, the file is transcribed whole, with timestamps.
5. **Hearing time**: positions in the recording are converted to time since the start, adding back every gap.
   - Each gap of 2 s or more becomes a "Record note" line, e.g. "[Recording interrupted for about 12 s (screen locked…). Nothing in this period was captured.]".
6. **Role suggestions** (`court_roles.py`): explainable rules in English and common Kiswahili forms.
   - Roles: Judge, Court Assistant, Counsel for each side, Witness, Accused, Interpreter, and Advocate/Client in meetings.
   - Each suggestion carries the quoted line and its time; Judge and Court Assistant are given to one person only.
   - Nothing is renamed automatically.

### 13.2 Running it (`record_pass_jobs.py`)
- Background task, one per session, with state on the session (`record_pass`: state, step, progress, detail, meta).
- A heartbeat runs every 60 s. A run that stops heart-beating (restart, spin-down) shows as
  "interrupted" and can be started again; the pass is idempotent.
- It starts automatically after every verified upload: Stop, Import, or the pending-upload bar.
- Workspace writes run on the event loop, because the in-memory store is not thread-safe.
- Firm writes are append-only `record_pass` records plus a `record_pass_completed` audit event.
- If the local copy is gone (no persistent disk), the recording is **restored from the S3 mirror** using the key in the capture record.

### 13.3 Endpoints
`POST|GET /sessions/{id}/record-pass` and `/production/{id}/record-pass` (firm access + CSRF on start);
`GET …/recording/{track}/clip?start_ms&end_ms` returns up to 15 s as WAV, for speaker samples
(fetched with the firm's headers, so tenancy holds; `<audio src>` cannot send them).

### 13.4 UI
- **Record pass screen:** progress through the steps. It notes that the user can leave the page,
  offers Try again on error, and offers Continue with live captions.
- **Speakers screen:**
  - per speaker: passages and speaking time, plus **Listen** (the longest passage);
  - the suggested role with "Because at 00:52 they said '…'" and **Use this role**;
  - a role picker (court roles first in court, meeting roles in meetings) and a name field;
  - a live preview of the final label, "Hon. Lady Justice Mugo (Judge / Magistrate)".
- Unnamed people with the same role are numbered (Witness 1, Witness 2), so they are never merged.
- A status banner shows the speaker count, noted interruptions and failed passages, or says
  when diarization is unavailable on the server.
- Imported recordings now go straight into the record pass.

### 13.5 Verification
- Backend: **201 tests pass** (your existing suite plus new ones). New suites: `test_record_pass.py`
  (incl. real diarization on a 4-speaker clip and an M4A import), `test_record_pass_api.py`
  (workspace and firm, end to end through the routes), `test_court_roles.py`, and mirror restore in `test_session_recordings.py`.
- Frontend: 18 unit tests, `tsc` clean for changed code, production build OK.
- **Browser, end to end** (`scripts/e2e-capture/`), headless Chrome, real API with scripted ASR, real diarization:
  - setup → Court record → live captions → Dark screen (hold to wake) → Stop → verified upload;
  - the record pass took 8.8 s for about 60 s of audio, and 4 speakers were told apart;
  - role suggestions with quotes were shown, Listen played the sample, and the label preview was right;
  - Import of an iPhone-style M4A went to the record pass and Speakers, Save relabelled the record, and the iPhone tip was visible.
- **Lock-screen layers, in the browser:** a 3 s audio suspension was detected, marked and resumed. After the
  mic was pulled, recording continued, and the WebM decodes as **one continuous file** (22.0 s = 25 s − 3 s gap).
- iPhone has no web vibration, so there the "resumed" notice stays on screen until tapped.

Needs real-world validation:
- Accuracy on real Kenyan courtroom audio, with Kiswahili/English code-switching and an interpreter.
- Tuning `HAKISCRIBE_SPEAKER_LINK` (default 0.55) and the VAD floor from those recordings.
- Memory and time on the Render plan for a 3-hour hearing.

Deploy steps:
1. Run migration `006` (now also allows `record_pass`).
2. Render rebuilds with the new `buildCommand`, which fetches the models.
3. Set `HAKISCRIBE_DIARIZATION_THREADS` to the instance's cores.

### 13.6 Phases remaining
Superseded by 14.7.

## 14. Phase 4 — room mics by QR (4 Dec 2026)

A spare phone (any browser, no account, no install) becomes a mic at a position in the room.
The record pass lines its recording up with the main phone's and transcribes each passage from
whichever mic heard it best. This is the cheapest answer to "several speakers across the room":
a borrowed phone at the witness box beats any software on a phone at the bar table.

### 14.1 Flow
1. While recording, the owner taps **Room mics**, picks a position (bench, witness box, counsel
   applicant/respondent, gallery, client, table). A QR code and a shareable link appear.
2. The second phone scans it and opens `/join/<token>` (public route). It shows only the session
   title and the position — never the transcript. **Start recording** records with the primary's
   preset and room mode, no live captions. Dark screen, wake lock, watchdog and gap marking all apply.
3. Parts upload about once a minute (Court record waits for Wi-Fi unless the person taps
   *Send now on mobile data*). The owner's sheet shows each phone: waiting, joined, recording,
   out of touch, received. The QR closes itself once the phone connects.
4. When the main phone stops, room mics see it within 5 s, stop and send. **Done, thank you.**
5. The record pass re-runs when a room mic's track lands (`start_or_queue`).

### 14.2 Security
- Join token: HMAC-SHA256 over `{session, track, position, nonce, expiry, org, owner}` with
  `HAKISCRIBE_JOIN_SECRET` (falls back to `BACKEND_INTERNAL_SECRET`; a dev secret otherwise, which
  breaks links on restart). It authorises one track of one session, write-only.
- A workspace token is refused in firm mode and vice versa; firm tokens re-check the organisation.
- Revoke = 403 on every join route; the phone keeps its copy and can save it locally.
- Firm completions append a `capture` record and a `room_mic_completed` audit event.
- Limit: 6 room mics per session. The join page sets `noindex` and `no-referrer`.

### 14.3 Alignment and fusion (`app/services/multitrack.py`)
- Each manifest carries `started_at_server_ms` (device clock + offset from 3 round-trips to
  `GET /join/time`, shortest round wins). Coarse offset = difference of the two.
- Refined by cross-correlating 100 Hz speech envelopes over ±3 s; confidence < 0.3 keeps coarse.
- Gaps on either phone are expanded onto the wall clock so a lost stretch doesn't shift later audio.
- Diarization runs on an RMS-normalised mix; each passage is transcribed from the loudest track.
- `dominant_positions`: a speaker loud on one mic (≥ 60 % of their passages, ≥ 4 dB margin) gets
  position evidence ("Loudest on the Witness box mic") that feeds the role suggestions.

### 14.4 Endpoints
Owner (`/sessions/{id}` or `/production/{id}`): `POST|GET room-mics`, `GET room-mics/{nonce}/qr`,
`POST room-mics/stop`, `DELETE room-mics/{nonce}`.
Join (`/join`): `GET time`, `GET {token}[?status=ready|recording|uploading]`,
`PUT|GET {token}/segments`, `POST {token}/complete`.

### 14.5 UI
- Recording screen: **Room mics** button with a count, bottom sheet with QR, Send link / Copy,
  live status per phone, remove.
- Join page: `src/routes/join.$token.tsx` → `components/hakiscribe/join-page.tsx`.
- Speakers screen: "Mostly heard on the Witness box mic", position evidence without a timestamp,
  and Listen plays the clip from the mic that heard that speaker best.

### 14.6 Verification
- Backend: 221 tests pass (alignment within 25 ms synthetic, 40 ms on the two-mic four-speaker
  simulation; witness passages use the witness mic; tokens, revocation, firm isolation, status).
- Frontend: vitest 24 pass (clock sync, manifest, room-mic status, listen source); tsc unchanged
  (6 pre-existing errors); build OK.
- Two-browser E2E (`scripts/e2e-capture/room_mic_flow.py`): the room mic joined from the QR link,
  showed as Recording on the owner's sheet, stopped and sent itself 7 s after the main Stop;
  alignment 14 841 ms against a true ≈ 14 800–15 000 ms (confidence 0.87); the witness speaker
  was "Mostly heard on the Witness box mic"; their passages were transcribed from that mic.

### 14.7 Ops and phases remaining
- Set `HAKISCRIBE_JOIN_SECRET` on Render (render.yaml generates one); `segno` added to requirements.
- Presence (online / recording) is held in memory per process: fine on one instance; Phase 5 moves
  it to shared storage alongside segments.

Superseded by 15.6.

## 15. Phase 5 — platform connections, integrity anchoring, scale (4 Dec 2026)

### 15.1 Room-mic fallback for phones that can't scan
Under every QR code: the join link (tap to copy, with a select-and-copy fallback for old
browsers) and a six-character code (`K7M 2QX`; no 0/O/1/I/L) typed at `<app>/j`.
`GET /join/code/{code}` → token; 31⁶ ≈ 887 M codes, each live only while its mic is, removed
on revoke, and lookups are limited to 20 a minute per client.

### 15.2 Standalone first, connected when set up (`platform_sync.py`)
HakiScribe needs nothing else to work. Two optional connectors (Settings → Connectors):
- **HakiChain**: when the session's matter is linked to a HakiChain workspace, the record
  transcript (speakers, flags, record-pass summary) and its integrity summary (per track: file
  SHA-256, chain hash, parts, gaps, Keystone receipts) are filed with the existing ingress action
  `finalize_transcript`, keyed by the session id (re-filing updates in place). Privileged
  passages go as timing only — their text never leaves HakiScribe. Linking a matter later files
  its existing sessions. No HakiChain change is needed.
- **Keystone**: each verified recording's file SHA-256 and each version of the record transcript
  (canonical text, `transcript.txt`, privileged lines replaced by a marker) are anchored via
  `POST /v1/records` (`externalRef` makes it idempotent, private by default). Receipts update by
  polling (1 min → 24 h backoff) or instantly from a signed `record.anchored` webhook at
  `/webhooks/keystone`.
- Triggers: a track completes (owner upload, room mic) → anchor it; record pass done, speakers
  saved, privilege toggled → re-anchor and re-file (15 s debounce). "Sync now" queues everything.
- Outbox: jobs live in the shared kv store and retry with backoff (30 s … 1 h, 12 attempts), so
  a HakiChain or Keystone outage, or a sleeping server, never loses a sync.
- UI: Transcript tab → **Record integrity & connections**: Standalone/Connected, the hashes kept
  locally, each Keystone anchor (ledger transaction, Verify on Keystone, transcript text to
  verify) and HakiChain filing (Open in HakiChain, or why it hasn't filed).
- Anchoring is an interface (`AnchorProvider`); Keystone is the first provider. Config by
  connector or env: `KEYSTONE_API_URL`, `KEYSTONE_API_KEY`, `KEYSTONE_WEB_URL`,
  `KEYSTONE_ANCHOR_TARGET`, `KEYSTONE_WEBHOOK_SECRET`.

### 15.3 Scale
- `kv_store.py`: shared expiring state — Supabase table `haki_kv` (firm mode, migration 007),
  a JSON file (workspace), memory (tests); degrades to memory on a database error. Holds room-mic
  presence, join codes and the platform outbox, so several API instances agree.
- Firm sessions keep connector state as append-only `platform` records (migration 007).
- `GET /health/capture`: ffmpeg, diarization models, recordings disk, S3 mirror, shared-state
  backend, join secret, connectors, outbox backlog — with plain-language problems.
- Still single-volume: recording segments must reach the instance that stores them. Run one API
  instance with the recordings disk (current Render setup), or add shared storage before scaling
  out. The record pass already detects stale jobs from another instance.

### 15.4 Accessibility fix found by testing
Connector dialog fields now have labels bound to their inputs (and help text as descriptions).

### 15.5 Verification
- Backend 238 tests (platform sync against a fake that follows KeyStone's real API: anchoring,
  idempotency, outage retry, signed webhook, firm-mode records; HakiChain filing, not-linked,
  outage then recovery; codes, rate limit; kv store; capture health).
- Frontend 24 tests; build OK; tsc unchanged (6 pre-existing errors).
- Full-app browser E2E (`scripts/e2e-capture/full_app_e2e.py`, phone viewport): **35/35** —
  public pages, sign-in, new session, room setup, recording with flag and Dark screen, record
  pass (4 speakers, 8 s), role suggestions, Listen, speakers, privilege, analysis (7 actions),
  generation (6 results), integrity panel standalone, library pages, then connecting Keystone and
  HakiChain in Settings, linking the matter, filing (privileged text withheld), both anchors
  confirmed and shown. No console errors.
- Room-mic E2E re-run with shared presence: alignment 14 853 ms (confidence 0.88), witness mic
  used; fallback: link copied, code opens the join page, wrong code explained.

### 15.6 Ops and phases remaining
- Run migration `007_haki_kv.sql`. Optional: Keystone env vars or connector; Keystone webhook.
- All active phases (1, 1.1, 2, 4, 5) are done. Deferred: **Phase 3 — native app (Capacitor)**,
  until adoption justifies it. Keystone goes live by connecting it; no code change.

## 16. Virtual meetings: capture the call from this computer (4 Dec 2026)

Kenyan courts sit mostly on Teams, sometimes Zoom or Google Meet, and firms meet clients
on all three. A live bot is not the first answer: the Supreme Court's virtual-hearings page
says recording of proceedings is strictly prohibited, a bot must be admitted by the host,
and Teams media bots need Windows servers. So HakiScribe records the call where the person
already is: their own laptop.

### 16.1 How it works
- Set up the room → **Virtual hearing** (desktop Chrome or Edge). Before anything is shared
  the person confirms the basis: *everyone on the call knows it is being recorded* (client
  calls, mediations, arbitrations, meetings) or *the court has given leave to record this
  sitting*. A ready-made notice can be copied into the meeting chat.
- **Choose the call's tab** opens the browser's share picker; the person picks the
  Teams / Zoom / Meet tab with "Also share tab audio". The picture is never recorded
  (1 frame/s, discarded). No bot joins and nothing is installed.
- Two tracks are kept: `primary` = microphone + call mixed (also feeds live captions), and
  `call` = the call alone (`source: {kind: "call_audio"}`, with the confirmed `consent`).
  The record pass aligns them (same device clock; cross-correlation confirms) and
  transcribes each passage from the cleaner track: remote speakers from `call`, the person
  at this laptop from the microphone.
- If sharing stops (Chrome's "Stop sharing" bar, the tab closed), the microphone keeps
  recording, the call track pauses and marks a gap, and **Share the call again** resumes it.
- Phones and tablets cannot capture another app's call audio; there HakiScribe says so and
  the phone can still listen to the speaker. Firefox and Safari cannot share tab audio.
- Headphones are recommended so the microphone does not hear the call a second time.

### 16.2 Code
`src/lib/capture/call-audio.ts` (support check, picker, notice), `call-audio-picker.tsx`
(notice step, meter), `WebCaptureEngine.prepareFromStream / mixIn / replaceExternalStream`
(external sources pause the graph when they end, so gaps are exact), recording screen
(call chip, share again; the call track uploads before the main one so the first record
pass already uses it). Manifest: `consent`, `source` (stored with the track).

### 16.3 Verification
Browser E2E `scripts/e2e-capture/call_capture_flow.py`: **13/13** — notice required before
sharing; call shared; recording shows it; sharing stopped → mic continues, gap of 3.3 s
marked on the call track only; share again resumes; two tracks kept with source and consent;
call track aligned (35 ms); 9 remote passages transcribed from the call track and the
advocate's from the microphone. Chrome's own tab picker cannot run headless in CI (tab
capture needs a real display), so the test stands in for the picker by returning the
stream Chrome would; everything after it is the real app.

### 16.4 Next, if demand appears
Live bots: Zoom first (Meeting SDK, Linux, raw audio, host admits it); Teams via a Windows
media bot or a vendor (audio then passes through a third party: a privilege question);
Google Meet last. For court sittings the strongest version is the Judiciary recording its
own sessions.

