/**
 * Lock-safe fallback: a recording made with the phone's own recorder app (Voice
 * Memos, Samsung/Google Recorder…) keeps going with the screen locked. The file is
 * brought into the session through the same hashed, resumable path as live capture.
 */

import { sha256Hex } from "./pcm";
import type { ArchiveContainer, RecordingPreset, RoomMode } from "./presets";
import { putRecording, putSegment, type StoredRecording } from "./segment-store";

export type ImportContainer = Exclude<ArchiveContainer, "pcm_s16le">;

const BY_EXTENSION: Record<string, { container: ImportContainer; codec: string }> = {
  m4a: { container: "mp4", codec: "aac" },
  mp4: { container: "mp4", codec: "aac" },
  aac: { container: "aac", codec: "aac" },
  wav: { container: "wav", codec: "pcm" },
  mp3: { container: "mp3", codec: "mp3" },
  ogg: { container: "ogg", codec: "opus" },
  opus: { container: "ogg", codec: "opus" },
  webm: { container: "webm", codec: "opus" },
  "3gp": { container: "3gp", codec: "amr" },
  amr: { container: "3gp", codec: "amr" },
};

const BY_MIME: Record<string, string> = {
  "audio/mp4": "m4a",
  "audio/x-m4a": "m4a",
  "audio/m4a": "m4a",
  "audio/aac": "aac",
  "audio/wav": "wav",
  "audio/x-wav": "wav",
  "audio/wave": "wav",
  "audio/mpeg": "mp3",
  "audio/ogg": "ogg",
  "audio/opus": "opus",
  "audio/webm": "webm",
  "audio/3gpp": "3gp",
  "audio/amr": "amr",
};

export const IMPORT_ACCEPT = "audio/*,.m4a,.aac,.wav,.mp3,.ogg,.opus,.webm,.3gp,.amr";
const SEGMENT_BYTES = 8 * 1024 * 1024;
export const MAX_IMPORT_BYTES = 2 * 1024 * 1024 * 1024;

export function detectImportFormat(name: string, mime: string) {
  const ext = name.toLowerCase().split(".").pop() ?? "";
  return BY_EXTENSION[ext] ?? BY_EXTENSION[BY_MIME[mime.toLowerCase()] ?? ""] ?? null;
}

/** Best-effort duration from the browser's decoder; 0 if it cannot tell. */
async function probeDurationMs(file: File): Promise<number> {
  if (typeof document === "undefined") return 0;
  return new Promise((resolve) => {
    const audio = document.createElement("audio");
    const url = URL.createObjectURL(file);
    const done = (ms: number) => {
      URL.revokeObjectURL(url);
      resolve(Number.isFinite(ms) && ms > 0 ? Math.round(ms) : 0);
    };
    audio.preload = "metadata";
    audio.onloadedmetadata = () => done(audio.duration * 1000);
    audio.onerror = () => done(0);
    setTimeout(() => done(0), 5000);
    audio.src = url;
  });
}

export async function importRecordingFile(
  sessionId: string,
  file: File,
  opts: { preset: RecordingPreset; roomMode: RoomMode },
): Promise<StoredRecording> {
  const format = detectImportFormat(file.name, file.type);
  if (!format)
    throw new Error("This file type isn't supported. Use M4A, WAV, MP3, OGG, WEBM or 3GP.");
  if (file.size > MAX_IMPORT_BYTES) throw new Error("This file is larger than 2 GB.");
  const durationMs = await probeDurationMs(file);
  const recording: StoredRecording = {
    sessionId,
    track: "primary",
    state: "recording",
    preset: opts.preset,
    roomMode: opts.roomMode,
    container: format.container,
    codec: format.codec,
    mimeType: file.type || null,
    sampleRate: null,
    bitrate: durationMs ? Math.round((file.size * 8) / (durationMs / 1000)) : null,
    startedAt: file.lastModified ? file.lastModified - durationMs : Date.now(),
    durationMs,
    segmentCount: 0,
    gaps: [],
    device: {
      engine: "import",
      file_name: file.name,
      file_bytes: file.size,
      file_last_modified: file.lastModified || null,
      user_agent: typeof navigator !== "undefined" ? navigator.userAgent : "",
    },
    processing: { source: "device recorder app (imported file)" },
  };
  await putRecording(recording);
  let index = 0;
  for (let offset = 0; offset < file.size; offset += SEGMENT_BYTES) {
    const part = file.slice(offset, offset + SEGMENT_BYTES);
    const bytes = new Uint8Array(await part.arrayBuffer());
    await putSegment({
      sessionId,
      track: recording.track,
      index,
      data: part,
      sha256: await sha256Hex(bytes),
      bytes: bytes.byteLength,
      uploaded: false,
    });
    index++;
  }
  recording.segmentCount = index;
  recording.state = "stopped";
  await putRecording(recording);
  return recording;
}
