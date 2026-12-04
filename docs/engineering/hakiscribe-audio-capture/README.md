# HakiScribe audio capture: room pickup, speakers, quality, mobile-native

Status: **Design — approved pending decisions in §9**. Author: Claude with Kevin, 4 Dec 2026.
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

## 9. Decisions needed

1. **Native shell:** Capacitor around the current React app (recommended — fastest, reuses everything) vs React Native/Expo rewrite of the UI.
2. **Room mics by QR** in the first release, or primary-device-only first.
3. **Default quality** for courtroom sessions: Court record (recommended) vs Standard.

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
