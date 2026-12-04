/**
 * Capture presets: where the user is recording and how good the kept recording is.
 *
 * Two separate ideas, never mixed:
 * - Room mode decides signal processing (far-field rooms need the browser's / OS's
 *   voice processing OFF, or distant speakers are removed as "noise").
 * - Recording preset decides what is KEPT (codec, bitrate, size, upload policy).
 *   Live captions always stream as 16 kHz PCM, whatever the preset.
 *
 * Design: docs/engineering/hakiscribe-audio-capture/README.md
 */

export const RECORDING_PRESET_IDS = ["data_saver", "standard", "court_record"] as const;
export type RecordingPreset = (typeof RECORDING_PRESET_IDS)[number];

export const ROOM_MODE_IDS = ["courtroom", "chambers", "meeting", "virtual"] as const;
export type RoomMode = (typeof ROOM_MODE_IDS)[number];

export const MIC_POSITIONS = [
  "primary",
  "bench",
  "witness",
  "counsel_applicant",
  "counsel_respondent",
  "gallery",
] as const;
export type MicPosition = (typeof MIC_POSITIONS)[number];

export interface RecordingPresetInfo {
  id: RecordingPreset;
  label: string;
  description: string;
  /** "pcm" = lossless PCM kept on device; "compressed" = MediaRecorder/native codec. */
  kind: "pcm" | "compressed";
  /** Target bitrate for compressed presets (bits per second). */
  bitrate?: number;
  /** Rough size per hour, shown to the user. */
  approxMbPerHour: number;
  /** When the kept recording uploads by default. */
  uploadOn: "any" | "wifi";
  forTheRecord: boolean;
}

export const RECORDING_PRESETS: Record<RecordingPreset, RecordingPresetInfo> = {
  data_saver: {
    id: "data_saver",
    label: "Data saver",
    description: "Smallest files. Field work and low data.",
    kind: "compressed",
    bitrate: 24_000,
    approxMbPerHour: 11,
    uploadOn: "any",
    forTheRecord: false,
  },
  standard: {
    id: "standard",
    label: "Standard",
    description: "Clear speech at a modest size. Meetings and chambers.",
    kind: "compressed",
    bitrate: 48_000,
    approxMbPerHour: 22,
    uploadOn: "any",
    forTheRecord: false,
  },
  court_record: {
    id: "court_record",
    label: "Court record",
    description: "Lossless audio for hearings and anything evidential.",
    kind: "pcm",
    approxMbPerHour: 200,
    uploadOn: "wifi",
    forTheRecord: true,
  },
};

export interface RoomModeInfo {
  id: RoomMode;
  label: string;
  description: string;
  defaultPreset: RecordingPreset;
  /** Keep echo cancellation only when this device also plays the call audio. */
  echoCancellation: boolean;
}

export const ROOM_MODES: Record<RoomMode, RoomModeInfo> = {
  courtroom: {
    id: "courtroom",
    label: "Courtroom",
    description: "Large room, several parties at a distance.",
    defaultPreset: "court_record",
    echoCancellation: false,
  },
  chambers: {
    id: "chambers",
    label: "Chambers",
    description: "Small room, judge and counsel.",
    defaultPreset: "standard",
    echoCancellation: false,
  },
  meeting: {
    id: "meeting",
    label: "Meeting",
    description: "Client or team round a table.",
    defaultPreset: "standard",
    echoCancellation: false,
  },
  virtual: {
    id: "virtual",
    label: "Virtual hearing",
    description: "Call audio plays from this device.",
    defaultPreset: "standard",
    echoCancellation: true,
  },
};

/**
 * getUserMedia constraints. Noise suppression and auto gain are OFF in every room:
 * they are tuned for one close talker and erase or pump distant voices. Levelling and
 * denoise happen server-side on the transcription copy, never on the kept record.
 */
export function audioConstraints(
  roomMode: RoomMode,
  deviceId?: string | null,
): MediaTrackConstraints {
  const constraints: MediaTrackConstraints = {
    echoCancellation: ROOM_MODES[roomMode].echoCancellation,
    noiseSuppression: false,
    autoGainControl: false,
    channelCount: 1,
  };
  if (deviceId) constraints.deviceId = { exact: deviceId };
  return constraints;
}

/** pcm_s16le = assembled from live PCM; the rest are kept byte-for-byte (live MediaRecorder or imported files). */
export type ArchiveContainer = "pcm_s16le" | "webm" | "ogg" | "mp4" | "wav" | "mp3" | "aac" | "3gp";

export interface RecorderFormat {
  mimeType: string;
  container: "webm" | "ogg" | "mp4";
  codec: "opus" | "aac";
}

const RECORDER_CANDIDATES: RecorderFormat[] = [
  { mimeType: "audio/webm;codecs=opus", container: "webm", codec: "opus" },
  { mimeType: "audio/ogg;codecs=opus", container: "ogg", codec: "opus" },
  { mimeType: "audio/mp4;codecs=opus", container: "mp4", codec: "opus" },
  // Safari
  { mimeType: "audio/mp4", container: "mp4", codec: "aac" },
];

export function pickRecorderFormat(
  isTypeSupported: (type: string) => boolean,
): RecorderFormat | null {
  return RECORDER_CANDIDATES.find((candidate) => isTypeSupported(candidate.mimeType)) ?? null;
}

export function estimateSizeMb(preset: RecordingPreset, durationMs: number): number {
  return (RECORDING_PRESETS[preset].approxMbPerHour * durationMs) / 3_600_000;
}

export type InputKind = "builtin" | "usb" | "wired" | "bluetooth" | "unknown";

/** Best-effort input classification from the device label (labels are all browsers give). */
export function classifyInput(label: string): InputKind {
  const value = label.toLowerCase();
  if (/bluetooth|airpods|buds|hands-?free|\bhfp\b|headset \(bt|bt /.test(value)) return "bluetooth";
  if (/usb|jabra|anker|powerconf|rode|shure|blue yeti|boundary|conference|speakerphone/.test(value))
    return "usb";
  if (/lavalier|lapel|boya|headset|headphone|wired|line in|line-in|external|3\.5/.test(value))
    return "wired";
  if (/built-in|internal|default|macbook|iphone|phone|microphone array|realtek/.test(value))
    return "builtin";
  return "unknown";
}

/** Bluetooth mics record through the hands-free profile (8–16 kHz): not fit for a record. */
export function inputWarning(kind: InputKind): string | null {
  if (kind === "bluetooth")
    return "Bluetooth mics record at telephone quality. Use the phone's own mic or a USB mic for a record.";
  return null;
}

export function isRecordingPreset(value: unknown): value is RecordingPreset {
  return typeof value === "string" && (RECORDING_PRESET_IDS as readonly string[]).includes(value);
}

export function isRoomMode(value: unknown): value is RoomMode {
  return typeof value === "string" && (ROOM_MODE_IDS as readonly string[]).includes(value);
}
