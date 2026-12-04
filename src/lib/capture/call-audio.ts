/**
 * Capture a virtual meeting's audio from this computer: the person shares the browser
 * tab (or, on Windows, the screen) the Teams / Zoom / Google Meet call runs in, with its
 * audio. No bot joins the call and nothing is installed.
 *
 * The call audio becomes a second track ("call") next to the microphone, so remote
 * speakers are transcribed from the clean digital audio and the person at this computer
 * from their microphone. Phones cannot do this: iOS and Android do not let a web page
 * capture another app's call audio.
 */

export type ConsentBasis = "told_everyone" | "court_leave";

export interface CallConsent {
  confirmed: true;
  basis: ConsentBasis;
  at: number;
  notice: string;
}

export interface CallSource {
  kind: "call_audio";
  /** "browser" (a tab), "window" or "monitor", as the browser reports it. */
  surface: string;
  label: string;
}

export class CallAudioError extends Error {
  constructor(
    public readonly reason: "unsupported" | "cancelled" | "no_audio" | "failed",
    message: string,
  ) {
    super(message);
  }
}

export const RECORDING_NOTICE =
  "Notice: this call is being recorded and transcribed with HakiScribe for the record of this matter. " +
  "Please say now if you do not agree.";

interface DisplayCapable {
  getDisplayMedia?: (options?: unknown) => Promise<MediaStream>;
}

/** Desktop Chrome / Edge (and Firefox/Safari for the mic only). Phones and tablets: no. */
export function callCaptureSupport(
  nav:
    | { userAgent: string; maxTouchPoints?: number; mediaDevices?: unknown }
    | undefined = typeof navigator !== "undefined" ? navigator : undefined,
): { supported: boolean; reason: string | null } {
  if (!nav) return { supported: false, reason: "No browser" };
  const ua = nav.userAgent;
  const mobile =
    /Android|iPhone|iPad|iPod|Mobile/i.test(ua) ||
    (/Macintosh/.test(ua) && (nav.maxTouchPoints ?? 0) > 1);
  if (mobile)
    return {
      supported: false,
      reason:
        "Phones and tablets cannot capture another app's call audio. Join the call on a laptop in Chrome or Edge to capture it, or let this phone listen to the speaker.",
    };
  const media = nav.mediaDevices as DisplayCapable | undefined;
  if (!media?.getDisplayMedia)
    return {
      supported: false,
      reason: "This browser cannot share a tab's audio. Use Chrome or Edge.",
    };
  if (!/Chrome|Chromium|Edg\//.test(ua) || /Firefox|FxiOS/.test(ua))
    return {
      supported: false,
      reason:
        "Only Chrome and Edge can share a call's audio with HakiScribe. Open HakiScribe in Chrome or Edge.",
    };
  return { supported: true, reason: null };
}

/** Name the call from what was shared: "Microsoft Teams", "Zoom", "Google Meet" or the tab title. */
export function describeCall(label: string): string {
  if (/teams/i.test(label)) return "Microsoft Teams";
  if (/zoom/i.test(label)) return "Zoom";
  if (/meet\.google|google meet|^Meet\s[-–]/i.test(label)) return "Google Meet";
  // Chrome names tab captures "web-contents-media-stream://…" and screens "screen:…": not a title.
  const trimmed = label.trim();
  // An id rather than a title (no spaces, long), as some browsers report: not useful to show.
  if (
    !trimmed ||
    /^(web-contents-media-stream|screen:|window:)/i.test(trimmed) ||
    (!/\s/.test(trimmed) && trimmed.length > 20)
  )
    return "the call";
  return trimmed;
}

/**
 * Ask the person to pick the call's tab. Must run inside a click handler. Resolves with a
 * stream that has an audio track, or throws CallAudioError with a reason to show.
 */
export async function pickCallAudio(): Promise<{ stream: MediaStream; source: CallSource }> {
  const media = (typeof navigator !== "undefined" ? navigator.mediaDevices : undefined) as
    DisplayCapable | undefined;
  if (!media?.getDisplayMedia)
    throw new CallAudioError("unsupported", "This browser cannot share call audio.");
  let stream: MediaStream;
  try {
    stream = await media.getDisplayMedia({
      // Browsers require video to share a tab; one frame a second keeps it cheap. It is never recorded.
      video: { frameRate: 1, displaySurface: "browser" },
      audio: {
        echoCancellation: false,
        noiseSuppression: false,
        autoGainControl: false,
        // Keep hearing the call yourself while HakiScribe records it.
        suppressLocalAudioPlayback: false,
      },
      preferCurrentTab: false,
      selfBrowserSurface: "exclude",
      surfaceSwitching: "include",
      systemAudio: "include",
    });
  } catch (error) {
    const name = error instanceof DOMException ? error.name : "";
    if (name === "NotAllowedError" || name === "AbortError")
      throw new CallAudioError("cancelled", "Sharing was cancelled.");
    throw new CallAudioError("failed", "The call could not be shared.");
  }
  const audio = stream.getAudioTracks()[0];
  if (!audio) {
    stream.getTracks().forEach((t) => t.stop());
    throw new CallAudioError(
      "no_audio",
      "No sound came with that share. Pick the call's tab and switch on “Also share tab audio”.",
    );
  }
  const video = stream.getVideoTracks()[0];
  const surface = String(
    (video?.getSettings() as { displaySurface?: string } | undefined)?.displaySurface ?? "browser",
  );
  return {
    stream,
    source: { kind: "call_audio", surface, label: describeCall(video?.label || audio.label) },
  };
}

export function stopStream(stream: MediaStream | null | undefined) {
  stream?.getTracks().forEach((track) => track.stop());
}
