import { ROOM_MIC_POSITIONS, type RoomMic, type RoomMicPosition } from "@/lib/hakiscribe";

export type RoomMicTone = "waiting" | "ok" | "warn" | "done";

/** One line the owner can read at a glance from across the bar table. */
export function roomMicStatus(
  mic: RoomMic,
  roomState: "recording" | "stopped" = "recording",
): {
  text: string;
  tone: RoomMicTone;
} {
  if (mic.uploaded) return { text: "Recording received", tone: "done" };
  const presence = mic.presence ?? {};
  const state = presence.state;
  if (!state) return { text: "Waiting for the phone to scan", tone: "waiting" };
  if (!presence.online) {
    if (roomState === "stopped")
      return { text: "Not sent yet. It sends when that phone is back online", tone: "warn" };
    return { text: "Phone out of touch. It keeps recording and sends later", tone: "warn" };
  }
  if (state === "uploaded") return { text: "Recording received", tone: "done" };
  if (state === "uploading") return { text: "Sending its recording…", tone: "ok" };
  if (state === "recording") {
    const parts = presence.segments ?? 0;
    return {
      text: parts ? `Recording · ${parts} part${parts === 1 ? "" : "s"} sent` : "Recording",
      tone: "ok",
    };
  }
  return { text: "Joined. Waiting for them to tap Start", tone: "waiting" };
}

/** Courtrooms start with the bench and witness box; meetings with the table and client. */
export function positionsForRoom(roomMode: string | null | undefined): RoomMicPosition[] {
  const court: RoomMicPosition[] = [
    "bench",
    "witness",
    "counsel_applicant",
    "counsel_respondent",
    "gallery",
  ];
  const meeting: RoomMicPosition[] = ["table", "client", "counsel_applicant", "counsel_respondent"];
  const first = roomMode === "meeting" || roomMode === "chambers" ? meeting : court;
  return [...first, ...ROOM_MIC_POSITIONS.map((p) => p.id).filter((id) => !first.includes(id))];
}

export function svgDataUrl(svg: string): string {
  return `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;
}
