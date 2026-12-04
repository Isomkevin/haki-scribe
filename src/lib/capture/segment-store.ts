/**
 * Device-side durable recording: every ~10 s segment is written to IndexedDB with
 * its SHA-256 the moment it exists, so a crash, a phone call, a low-memory kill or
 * a dead network never loses the hearing. Segments are deleted only after the
 * server has verified and assembled the whole track.
 */

import type { ArchiveContainer, MicPosition, RecordingPreset, RoomMode } from "./presets";

const DB_NAME = "hakiscribe-capture";
const DB_VERSION = 1;

export interface StoredSegment {
  sessionId: string;
  track: string;
  index: number;
  data: Blob;
  sha256: string;
  bytes: number;
  uploaded: boolean;
}

export interface CaptureGap {
  from_ms: number;
  to_ms: number;
  reason: string;
}

export interface StoredRecording {
  sessionId: string;
  /** "primary", or a room mic's track name such as "witness" or "witness_2". */
  track: MicPosition | (string & {});
  state: "recording" | "stopped" | "completed";
  preset: RecordingPreset;
  roomMode: RoomMode;
  container: ArchiveContainer;
  codec: string;
  mimeType: string | null;
  sampleRate: number | null;
  bitrate: number | null;
  startedAt: number;
  /** Server clock minus this device's clock when recording began (ms), if measured. */
  clockOffsetMs?: number;
  /** Set on a room mic: the signed join link this recording uploads through. */
  joinToken?: string;
  /** What fed the track, when not only a microphone (shared call audio). */
  source?: Record<string, unknown>;
  /** The recording notice confirmed before a call was captured. */
  consent?: Record<string, unknown>;
  durationMs: number;
  segmentCount: number;
  gaps: CaptureGap[];
  device: Record<string, unknown>;
  processing: Record<string, unknown>;
}

function available(): boolean {
  return typeof indexedDB !== "undefined";
}

let dbPromise: Promise<IDBDatabase> | null = null;

function open(): Promise<IDBDatabase> {
  if (!available()) return Promise.reject(new Error("IndexedDB is not available on this device"));
  dbPromise ??= new Promise((resolve, reject) => {
    const request = indexedDB.open(DB_NAME, DB_VERSION);
    request.onupgradeneeded = () => {
      const db = request.result;
      if (!db.objectStoreNames.contains("segments"))
        db.createObjectStore("segments", { keyPath: ["sessionId", "track", "index"] });
      if (!db.objectStoreNames.contains("recordings"))
        db.createObjectStore("recordings", { keyPath: ["sessionId", "track"] });
    };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => {
      dbPromise = null;
      reject(request.error ?? new Error("Could not open capture storage"));
    };
  });
  return dbPromise;
}

function done<T>(request: IDBRequest<T>): Promise<T> {
  return new Promise((resolve, reject) => {
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error ?? new Error("Capture storage error"));
  });
}

async function store(name: "segments" | "recordings", mode: IDBTransactionMode) {
  const db = await open();
  return db.transaction(name, mode).objectStore(name);
}

export async function putSegment(segment: StoredSegment): Promise<void> {
  await done((await store("segments", "readwrite")).put(segment));
}

export async function getSegment(sessionId: string, track: string, index: number) {
  return (await done((await store("segments", "readonly")).get([sessionId, track, index]))) as
    StoredSegment | undefined;
}

export async function listSegments(sessionId: string, track: string): Promise<StoredSegment[]> {
  const range = IDBKeyRange.bound(
    [sessionId, track, 0],
    [sessionId, track, Number.MAX_SAFE_INTEGER],
  );
  const rows = (await done((await store("segments", "readonly")).getAll(range))) as StoredSegment[];
  return rows.sort((a, b) => a.index - b.index);
}

export async function markUploaded(sessionId: string, track: string, index: number): Promise<void> {
  const row = await getSegment(sessionId, track, index);
  if (!row) return;
  await putSegment({ ...row, uploaded: true });
}

export async function putRecording(recording: StoredRecording): Promise<void> {
  await done((await store("recordings", "readwrite")).put(recording));
}

export async function getRecording(sessionId: string, track: string) {
  return (await done((await store("recordings", "readonly")).get([sessionId, track]))) as
    StoredRecording | undefined;
}

/** Recordings on this device the server has not confirmed yet (for recovery). */
export async function listUnfinished(sessionId?: string): Promise<StoredRecording[]> {
  if (!available()) return [];
  const rows = (await done((await store("recordings", "readonly")).getAll())) as StoredRecording[];
  return rows.filter(
    (row) => row.state !== "completed" && (!sessionId || row.sessionId === sessionId),
  );
}

export async function deleteTrack(sessionId: string, track: string): Promise<void> {
  const range = IDBKeyRange.bound(
    [sessionId, track, 0],
    [sessionId, track, Number.MAX_SAFE_INTEGER],
  );
  await done((await store("segments", "readwrite")).delete(range));
  await done((await store("recordings", "readwrite")).delete([sessionId, track]));
}

/** Rebuild the kept recording as one Blob (used for short Sahara refines and local export). */
export async function assembleBlob(sessionId: string, track: string): Promise<Blob | null> {
  const recording = await getRecording(sessionId, track);
  const segments = await listSegments(sessionId, track);
  if (!recording || !segments.length) return null;
  if (recording.container === "pcm_s16le") {
    const { wavHeader } = await import("./pcm");
    const bytes = segments.reduce((sum, s) => sum + s.bytes, 0);
    const header = wavHeader(recording.sampleRate ?? 48_000, bytes);
    return new Blob([header as unknown as BlobPart, ...segments.map((s) => s.data)], {
      type: "audio/wav",
    });
  }
  return new Blob(
    segments.map((s) => s.data),
    { type: recording.mimeType ?? "application/octet-stream" },
  );
}
