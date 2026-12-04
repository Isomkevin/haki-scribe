import { describe, expect, it } from "vitest";
import { Downsampler, floatToInt16, packFrame, rmsDbfs, sha256Hex, wavHeader } from "./pcm";
import {
  audioConstraints,
  classifyInput,
  inputWarning,
  pickRecorderFormat,
  RECORDING_PRESETS,
  ROOM_MODES,
} from "./presets";
import { buildManifest, uploadAllowed } from "./uploader";
import { offsetFromRound, syncClock } from "./clock";
import type { StoredRecording } from "./segment-store";

const sine = (rate: number, freq: number, seconds: number, amp = 0.5) =>
  Float32Array.from(
    { length: Math.round(rate * seconds) },
    (_, i) => amp * Math.sin((2 * Math.PI * freq * i) / rate),
  );

describe("Downsampler", () => {
  it("turns 48 kHz into 16 kHz across block boundaries without drift", () => {
    const ds = new Downsampler(48_000);
    const input = sine(48_000, 440, 1);
    let total = 0;
    for (let i = 0; i < input.length; i += 2048)
      total += ds.process(input.subarray(i, i + 2048)).length;
    expect(Math.abs(total - 16_000)).toBeLessThanOrEqual(2);
  });

  it("handles 44.1 kHz devices", () => {
    const ds = new Downsampler(44_100);
    const out = ds.process(sine(44_100, 300, 1));
    expect(Math.abs(out.length - 16_000)).toBeLessThanOrEqual(2);
    // Speech-band tone survives at roughly the same level.
    expect(Math.abs(rmsDbfs(out) - rmsDbfs(sine(16_000, 300, 1)))).toBeLessThan(1.5);
  });
});

describe("protocol v2 frames", () => {
  it("packs the same 12-byte header the server parses", () => {
    const frame = new DataView(packFrame(7, 48_000, Int16Array.from([1, -2]), true));
    expect([frame.getUint8(0), frame.getUint8(1)]).toEqual([0x48, 0x53]);
    expect(frame.getUint8(2)).toBe(2);
    expect(frame.getUint8(3)).toBe(1);
    expect(frame.getUint32(4, true)).toBe(7);
    expect(frame.getUint32(8, true)).toBe(48_000);
    expect(frame.getInt16(12, true)).toBe(1);
    expect(frame.getInt16(14, true)).toBe(-2);
  });

  it("clips floats into int16", () => {
    expect(Array.from(floatToInt16(Float32Array.from([2, -2, 0])))).toEqual([32767, -32768, 0]);
  });
});

describe("kept recording helpers", () => {
  it("writes a valid WAV header", () => {
    const view = new DataView(wavHeader(48_000, 960_000).buffer);
    expect(view.getUint32(24, true)).toBe(48_000);
    expect(view.getUint32(40, true)).toBe(960_000);
  });

  it("hashes like the server (sha256 hex)", async () => {
    expect(await sha256Hex(new TextEncoder().encode("abc"))).toBe(
      "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
    );
  });
});

describe("presets", () => {
  it("turns off voice processing in rooms and keeps echo cancellation only for virtual hearings", () => {
    expect(audioConstraints("courtroom")).toMatchObject({
      echoCancellation: false,
      noiseSuppression: false,
      autoGainControl: false,
    });
    expect(audioConstraints("virtual").echoCancellation).toBe(true);
    expect(audioConstraints("meeting", "abc").deviceId).toEqual({ exact: "abc" });
  });

  it("defaults courtrooms to the court record preset", () => {
    expect(ROOM_MODES.courtroom.defaultPreset).toBe("court_record");
    expect(RECORDING_PRESETS.court_record.uploadOn).toBe("wifi");
  });

  it("picks WebM/Opus on Chrome and MP4/AAC on Safari", () => {
    expect(pickRecorderFormat((t) => t.startsWith("audio/webm"))?.container).toBe("webm");
    expect(pickRecorderFormat((t) => t === "audio/mp4")).toMatchObject({
      container: "mp4",
      codec: "aac",
    });
    expect(pickRecorderFormat(() => false)).toBeNull();
  });

  it("flags Bluetooth mics as not fit for a record", () => {
    expect(classifyInput("AirPods Pro (Bluetooth)")).toBe("bluetooth");
    expect(classifyInput("Jabra Speak 510 USB")).toBe("usb");
    expect(inputWarning("bluetooth")).toMatch(/telephone quality/);
    expect(inputWarning("usb")).toBeNull();
  });
});

describe("uploader", () => {
  it("lets compressed presets upload anywhere", () => {
    expect(uploadAllowed({ preset: "standard" })).toBe(true);
  });

  it("builds the manifest the server expects", () => {
    const recording: StoredRecording = {
      sessionId: "s",
      track: "primary",
      state: "stopped",
      preset: "court_record",
      roomMode: "courtroom",
      container: "pcm_s16le",
      codec: "pcm",
      mimeType: null,
      sampleRate: 48_000,
      bitrate: 768_000,
      startedAt: 0,
      durationMs: 12_345.6,
      segmentCount: 2,
      gaps: [{ from_ms: 1000, to_ms: 4000, reason: "interrupted (call or system audio)" }],
      device: { engine: "web" },
      processing: {},
    };
    const manifest = buildManifest(recording, ["a".repeat(64), "b".repeat(64)]);
    expect(manifest).toMatchObject({
      container: "pcm_s16le",
      sample_rate: 48_000,
      preset: "court_record",
      room_mode: "courtroom",
      position: "primary",
      duration_ms: 12_346,
    });
    expect(manifest.segment_sha256).toHaveLength(2);
    expect(manifest.started_at_server_ms).toBe(0);
    const synced = buildManifest(
      { ...recording, startedAt: 1_000_000, clockOffsetMs: -250, track: "witness_2" },
      [],
    );
    expect(synced).toMatchObject({ started_at_server_ms: 999_750, position: "witness_2" });
  });
});

describe("clock sync for room mics", () => {
  it("assumes the server stamped its time halfway through the round trip", () => {
    expect(offsetFromRound(1000, 5100, 1200)).toEqual({ offsetMs: 4000, rttMs: 200 });
  });
  it("trusts the round with the shortest trip and survives lost rounds", async () => {
    let clock = 0;
    const replies = [
      { delay: 400, server: 10_300 }, // slow round: jittery
      null, // lost
      { delay: 40, server: 10_000 + 400 + 0 + 20 + 2000 }, // fast round
    ];
    let round = 0;
    const offset = await syncClock(
      async () => {
        const reply = replies[round++];
        if (!reply) throw new Error("lost");
        clock += reply.delay;
        return reply.server;
      },
      { now: () => clock + 10_000 },
    );
    // Fast round: sent at 10_400, received at 10_440, server said 12_420 → offset 2000.
    expect(offset).toBe(2000);
  });
  it("returns undefined when the server never answers", async () => {
    expect(await syncClock(() => Promise.reject(new Error("down")), { rounds: 2 })).toBeUndefined();
  });
});

describe("lock-safe import", async () => {
  const { detectImportFormat } = await import("./import");
  it("recognises phone recorder files by extension or type", () => {
    expect(detectImportFormat("Voice Memo 12.m4a", "")).toEqual({ container: "mp4", codec: "aac" });
    expect(detectImportFormat("Recording_001.3gp", "")).toMatchObject({ container: "3gp" });
    expect(detectImportFormat("hearing", "audio/mpeg")).toMatchObject({ container: "mp3" });
    expect(detectImportFormat("notes.pdf", "application/pdf")).toBeNull();
  });
});

describe("budget mic guide", async () => {
  const { MIC_OPTIONS, micOptionsFor } = await import("./hardware");
  it("always offers free options first and never suggests Bluetooth", () => {
    for (const room of ["courtroom", "chambers", "meeting", "virtual"] as const) {
      expect(micOptionsFor(room)[0]?.priceKsh).toBe("Free");
    }
    expect(MIC_OPTIONS.some((o) => /bluetooth/i.test(o.example))).toBe(false);
  });
  it("puts the long-cable clip-on mic in front of courtrooms", () => {
    expect(micOptionsFor("courtroom").map((o) => o.id)).toContain("lav-long-cable");
    expect(classifyInput("BOYA BY-M1 lavalier")).toBe("wired");
  });
});

describe("speaker roles", async () => {
  const { buildSpeakerLabels, listenSource, summarizeSpeakers, rolesForRoom } =
    await import("./speaker-roles");
  it("combines names and roles and never merges two unnamed witnesses", () => {
    expect(
      buildSpeakerLabels({
        "Speaker 1": { name: "Hon. Mugo", role: "judge" },
        "Speaker 2": { name: "", role: "witness" },
        "Speaker 3": { name: "", role: "witness" },
        "Speaker 4": { name: "Wanjiku", role: null },
        "Speaker 5": { name: "", role: null },
      }),
    ).toEqual({
      "Speaker 1": "Hon. Mugo (Judge / Magistrate)",
      "Speaker 2": "Witness 1",
      "Speaker 3": "Witness 2",
      "Speaker 4": "Wanjiku",
    });
  });
  it("summarises speakers, skips record notes, and picks the longest passage to listen to", () => {
    const seg = (speaker: string, s: number, e: number, kind = "speech") => ({
      id: `${speaker}${s}`,
      session_id: "x",
      speaker,
      text: "t",
      start_ms: s,
      end_ms: e,
      confidence: null,
      redacted: false,
      source_raw: { rec_start_ms: s, rec_end_ms: e, kind },
    });
    const out = summarizeSpeakers([
      seg("Speaker 1", 0, 2000),
      seg("Speaker 1", 3000, 20000),
      seg("Record note", 0, 9000, "gap"),
    ]);
    expect(out).toHaveLength(1);
    expect(out[0]?.sample).toMatchObject({ recStartMs: 3000, recEndMs: 11000, track: "primary" });
  });
  it("listens on the room mic that heard a passage best", () => {
    expect(
      listenSource({
        rec_start_ms: 100,
        rec_end_ms: 900,
        best_track: "witness",
        best_rec_start_ms: 40,
        best_rec_end_ms: 840,
      }),
    ).toEqual({ track: "witness", start: 40, end: 840 });
    // Primary was best, or the room mic's position is unknown: use the primary recording.
    expect(listenSource({ rec_start_ms: 100, rec_end_ms: 900, best_track: "primary" })).toEqual({
      track: "primary",
      start: 100,
      end: 900,
    });
    expect(listenSource({ rec_start_ms: 100, rec_end_ms: 900, best_track: "bench" })).toMatchObject(
      { track: "primary" },
    );
    expect(listenSource({})).toBeNull();
  });
  it("puts court roles first in court and meeting roles first in meetings", () => {
    expect(rolesForRoom("courtroom")[0]?.id).toBe("judge");
    expect(rolesForRoom("meeting")[0]?.id).toBe("advocate");
  });
});

describe("room mics", async () => {
  const { positionsForRoom, roomMicStatus } = await import("./room-mic-status");
  const mic = (extra: Record<string, unknown> = {}) =>
    ({
      nonce: "n",
      track: "witness",
      position: "witness",
      position_label: "Witness box",
      label: null,
      created_at: 0,
      expires_at: 0,
      join_url: "https://x/join/t",
      revoked: false,
      ...extra,
    }) as Parameters<typeof roomMicStatus>[0];
  it("tells the owner where each phone is at", () => {
    expect(roomMicStatus(mic()).tone).toBe("waiting");
    expect(roomMicStatus(mic({ presence: { online: true, state: "joined" } })).text).toMatch(
      /tap Start/,
    );
    expect(
      roomMicStatus(mic({ presence: { online: true, state: "recording", segments: 3 } })).text,
    ).toBe("Recording · 3 parts sent");
    expect(roomMicStatus(mic({ presence: { online: false, state: "recording" } })).tone).toBe(
      "warn",
    );
    expect(roomMicStatus(mic({ uploaded: true, presence: { online: false } })).tone).toBe("done");
  });
  it("offers court positions first in court and table positions in meetings", () => {
    expect(positionsForRoom("courtroom").slice(0, 2)).toEqual(["bench", "witness"]);
    expect(positionsForRoom("meeting")[0]).toBe("table");
    expect(new Set(positionsForRoom("courtroom")).size).toBe(7);
  });
});

describe("capturing a call from this computer", async () => {
  const { callCaptureSupport, describeCall } = await import("./call-audio");
  const media = { getDisplayMedia: () => Promise.reject(new Error("x")) };
  it("is offered on desktop Chrome and Edge only", () => {
    const chrome =
      "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36";
    const edge = chrome + " Edg/131.0";
    const firefox = "Mozilla/5.0 (Windows NT 10.0; rv:133.0) Gecko/20100101 Firefox/133.0";
    const android =
      "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Mobile Safari/537.36";
    const ipad =
      "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 Version/18.0 Safari/605.1.15";
    expect(callCaptureSupport({ userAgent: chrome, mediaDevices: media }).supported).toBe(true);
    expect(callCaptureSupport({ userAgent: edge, mediaDevices: media }).supported).toBe(true);
    expect(callCaptureSupport({ userAgent: firefox, mediaDevices: media }).supported).toBe(false);
    expect(callCaptureSupport({ userAgent: android, mediaDevices: media }).reason).toMatch(
      /laptop/,
    );
    expect(
      callCaptureSupport({ userAgent: ipad, maxTouchPoints: 5, mediaDevices: media }).supported,
    ).toBe(false);
    expect(callCaptureSupport({ userAgent: chrome, mediaDevices: {} }).supported).toBe(false);
  });
  it("names the platform from the shared tab", () => {
    expect(describeCall("Meeting with Wanjiru | Microsoft Teams")).toBe("Microsoft Teams");
    expect(describeCall("Zoom Meeting")).toBe("Zoom");
    expect(describeCall("Meet - abc-defg-hij")).toBe("Google Meet");
    expect(describeCall("meet.google.com/abc")).toBe("Google Meet");
    expect(describeCall("web-contents-media-stream://6:8")).toBe("the call");
  });
});
