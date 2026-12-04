/**
 * Speaker roles for the Speakers screen. Mirrors hakiscribe-backend/app/services/court_roles.py.
 * A confirmed speaker label is "Name (Role)", "Role" or "Name", so roles flow into
 * transcripts and drafted documents without any new field.
 */

import type { TranscriptSegment } from "@/lib/hakiscribe";

export const SPEAKER_ROLES: { id: string; label: string; rooms: "court" | "meeting" | "any" }[] = [
  { id: "judge", label: "Judge / Magistrate", rooms: "court" },
  { id: "court_assistant", label: "Court Assistant", rooms: "court" },
  { id: "counsel_applicant", label: "Counsel for the Applicant", rooms: "court" },
  { id: "counsel_respondent", label: "Counsel for the Respondent", rooms: "court" },
  { id: "counsel", label: "Counsel", rooms: "court" },
  { id: "witness", label: "Witness", rooms: "court" },
  { id: "accused", label: "Accused", rooms: "court" },
  { id: "interpreter", label: "Interpreter", rooms: "any" },
  { id: "advocate", label: "Advocate", rooms: "meeting" },
  { id: "client", label: "Client", rooms: "meeting" },
  { id: "other", label: "Other", rooms: "any" },
];

export const RECORD_NOTE_SPEAKER = "Record note";

export function roleLabel(id: string | null | undefined): string | null {
  return SPEAKER_ROLES.find((role) => role.id === id)?.label ?? null;
}

export function rolesForRoom(roomMode: string | null | undefined) {
  const meeting = roomMode === "meeting" || roomMode === "virtual";
  return [...SPEAKER_ROLES].sort((a, b) => {
    const rank = (r: (typeof SPEAKER_ROLES)[number]) =>
      r.rooms === "any" ? 1 : (r.rooms === "meeting") === meeting ? 0 : 2;
    return rank(a) - rank(b);
  });
}

export interface SpeakerChoice {
  name: string;
  role: string | null;
}

/**
 * Final labels for relabelling. Unnamed speakers sharing a role are numbered
 * ("Witness 1", "Witness 2") so two people are never merged into one label.
 */
export function buildSpeakerLabels(choices: Record<string, SpeakerChoice>): Record<string, string> {
  const unnamedByRole: Record<string, string[]> = {};
  for (const [speaker, choice] of Object.entries(choices)) {
    if (!choice.name.trim() && choice.role) (unnamedByRole[choice.role] ??= []).push(speaker);
  }
  const out: Record<string, string> = {};
  for (const [speaker, choice] of Object.entries(choices)) {
    const name = choice.name.trim();
    const role = roleLabel(choice.role);
    if (name && role) out[speaker] = `${name} (${role})`;
    else if (name) out[speaker] = name;
    else if (role) {
      const same = unnamedByRole[choice.role!] ?? [];
      out[speaker] = same.length > 1 ? `${role} ${same.indexOf(speaker) + 1}` : role;
    }
  }
  return out;
}

export interface SpeakerSummary {
  speaker: string;
  passages: number;
  talkMs: number;
  /** Best passage to listen to: longest, in recording time. */
  sample: { recStartMs: number; recEndMs: number; text: string; track: string } | null;
}

/** Where to listen to a passage: the room mic that heard it best, else the primary. */
export function listenSource(
  raw: Record<string, unknown>,
): { track: string; start: number; end: number } | null {
  const num = (key: string) => (typeof raw[key] === "number" ? (raw[key] as number) : null);
  const bestTrack = typeof raw["best_track"] === "string" ? (raw["best_track"] as string) : null;
  const bestStart = num("best_rec_start_ms");
  const bestEnd = num("best_rec_end_ms");
  if (
    bestTrack &&
    bestTrack !== "primary" &&
    bestStart !== null &&
    bestEnd !== null &&
    bestEnd > bestStart
  )
    return { track: bestTrack, start: bestStart, end: bestEnd };
  const start = num("rec_start_ms");
  const end = num("rec_end_ms");
  if (start !== null && end !== null && end > start) return { track: "primary", start, end };
  return null;
}

export function summarizeSpeakers(transcript: TranscriptSegment[]): SpeakerSummary[] {
  const map = new Map<string, SpeakerSummary>();
  for (const segment of transcript) {
    const speaker = segment.speaker;
    if (!speaker || speaker === RECORD_NOTE_SPEAKER) continue;
    const entry = map.get(speaker) ?? { speaker, passages: 0, talkMs: 0, sample: null };
    entry.passages += 1;
    entry.talkMs += Math.max(0, segment.end_ms - segment.start_ms);
    const raw = segment.source_raw ?? {};
    const source = raw["kind"] !== "asr_failed" ? listenSource(raw) : null;
    if (source) {
      const current = entry.sample ? entry.sample.recEndMs - entry.sample.recStartMs : -1;
      if (source.end - source.start > current)
        entry.sample = {
          recStartMs: source.start,
          recEndMs: Math.min(source.end, source.start + 8000),
          text: segment.text,
          track: source.track,
        };
    }
    map.set(speaker, entry);
  }
  return [...map.values()];
}
