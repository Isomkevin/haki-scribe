/**
 * Resumable upload of hashed recording segments, then a verified "complete".
 * Safe to run repeatedly: the server skips segments it already holds.
 */

import { RECORDING_PRESETS } from "./presets";
import {
  deleteTrack,
  getRecording,
  listSegments,
  markUploaded,
  putRecording,
  type StoredRecording,
} from "./segment-store";

export interface RecordingApi {
  uploadSegment(
    sessionId: string,
    track: string,
    index: number,
    data: Blob,
    sha256: string,
  ): Promise<unknown>;
  receivedSegments(sessionId: string, track: string): Promise<number[]>;
  complete(sessionId: string, track: string, manifest: RecordingManifest): Promise<unknown>;
}

export interface RecordingManifest {
  container: string;
  codec: string;
  sample_rate: number | null;
  bitrate: number | null;
  preset: string;
  room_mode: string;
  position: string;
  duration_ms: number;
  /** When recording began on the server's clock: lines room mics up with the primary. */
  started_at_server_ms: number;
  source?: Record<string, unknown>;
  consent?: Record<string, unknown>;
  segment_sha256: string[];
  gaps: StoredRecording["gaps"];
  device: Record<string, unknown>;
  processing: Record<string, unknown>;
}

type NetworkInfo = { type?: string; saveData?: boolean };

/** Court-record audio waits for Wi-Fi unless the user says otherwise. */
export function uploadAllowed(recording: Pick<StoredRecording, "preset">, force = false): boolean {
  if (force || RECORDING_PRESETS[recording.preset].uploadOn === "any") return true;
  const connection = (
    globalThis.navigator as (Navigator & { connection?: NetworkInfo }) | undefined
  )?.connection;
  if (!connection) return true; // unknown network (iOS, desktop): don't block
  return connection.type !== "cellular" && !connection.saveData;
}

export function buildManifest(recording: StoredRecording, hashes: string[]): RecordingManifest {
  return {
    container: recording.container,
    codec: recording.codec,
    sample_rate: recording.sampleRate,
    bitrate: recording.bitrate,
    preset: recording.preset,
    room_mode: recording.roomMode,
    position: recording.track,
    duration_ms: Math.round(recording.durationMs),
    started_at_server_ms: Math.round(recording.startedAt + (recording.clockOffsetMs ?? 0)),
    ...(recording.source ? { source: recording.source } : {}),
    ...(recording.consent ? { consent: recording.consent } : {}),
    segment_sha256: hashes,
    gaps: recording.gaps,
    device: recording.device,
    processing: recording.processing,
  };
}

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

async function withRetry<T>(fn: () => Promise<T>, attempts = 4): Promise<T> {
  let lastError: unknown;
  for (let attempt = 0; attempt < attempts; attempt++) {
    try {
      return await fn();
    } catch (error) {
      lastError = error;
      await sleep(Math.min(8000, 500 * 2 ** attempt));
    }
  }
  throw lastError instanceof Error ? lastError : new Error("Upload failed");
}

/** Upload every segment not yet on the server. Returns how many remain. */
export async function uploadPending(
  api: RecordingApi,
  sessionId: string,
  track: string,
): Promise<number> {
  const segments = await listSegments(sessionId, track);
  const onServer = new Set(
    await withRetry(() => api.receivedSegments(sessionId, track)).catch(() => []),
  );
  let remaining = 0;
  for (const segment of segments) {
    if (segment.uploaded || onServer.has(segment.index)) {
      if (!segment.uploaded) await markUploaded(sessionId, track, segment.index);
      continue;
    }
    try {
      await withRetry(() =>
        api.uploadSegment(sessionId, track, segment.index, segment.data, segment.sha256),
      );
      await markUploaded(sessionId, track, segment.index);
    } catch {
      remaining++;
    }
  }
  return remaining;
}

export type FinishResult =
  | { status: "completed" }
  | { status: "waiting_for_wifi" }
  | { status: "pending"; remaining: number };

/** Upload what is left and ask the server to verify and assemble the track. */
export async function finishTrack(
  api: RecordingApi,
  sessionId: string,
  track: string,
  { force = false } = {},
): Promise<FinishResult> {
  const recording = await getRecording(sessionId, track);
  if (!recording) return { status: "completed" };
  if (!uploadAllowed(recording, force)) return { status: "waiting_for_wifi" };
  const remaining = await uploadPending(api, sessionId, track);
  if (remaining) return { status: "pending", remaining };
  const segments = await listSegments(sessionId, track);
  const manifest = buildManifest(
    recording,
    segments.map((s) => s.sha256),
  );
  await withRetry(() => api.complete(sessionId, track, manifest));
  await putRecording({ ...recording, state: "completed" });
  await deleteTrack(sessionId, track);
  return { status: "completed" };
}
