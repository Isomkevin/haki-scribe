import { toast } from "sonner";
import { recordPassApi, sessionRecordingApi } from "@/lib/hakiscribe";
import { finishTrack } from "./uploader";

/** Fired whenever a local recording changes state (stopped, uploaded). */
export const CAPTURE_CHANGED_EVENT = "hakiscribe:capture-changed";

export function notifyCaptureChanged() {
  if (typeof window !== "undefined") window.dispatchEvent(new Event(CAPTURE_CHANGED_EVENT));
}

export const EXTENSIONS: Record<string, string> = {
  pcm_s16le: "wav",
  wav: "wav",
  webm: "webm",
  ogg: "ogg",
  mp4: "m4a",
  mp3: "mp3",
  aac: "aac",
  "3gp": "3gp",
};

/**
 * Upload a stopped recording and report the outcome to the user.
 * Returns true once the server has verified and stored it.
 */
export async function uploadKeptRecording(
  sessionId: string,
  track: string,
  force = false,
): Promise<boolean> {
  try {
    const result = await finishTrack(sessionRecordingApi, sessionId, track, { force });
    if (result.status === "completed") {
      toast.success("Recording uploaded and verified. Building the record transcript…");
      // The record pass (full transcript with speakers) starts as soon as the audio is verified.
      await recordPassApi.start(sessionId, track).catch(() => undefined);
      return true;
    }
    if (result.status === "waiting_for_wifi")
      toast.info("Court record saved on this device. It uploads on Wi-Fi, or tap Upload now.");
    else
      toast.warning(`${result.remaining} part(s) still to upload. They are safe on this device.`);
  } catch {
    toast.warning("Upload paused. The recording is safe on this device.");
  } finally {
    notifyCaptureChanged();
  }
  return false;
}
