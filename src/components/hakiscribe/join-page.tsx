import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  CheckCircle2,
  Download,
  Loader2,
  Mic,
  Moon,
  Square,
  UploadCloud,
  WifiOff,
} from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import logoAsset from "@/assets/hakiscribe-logo.png";
import { ApiError, formatDuration, joinApi, type JoinInfo } from "@/lib/hakiscribe";
import { syncClock } from "@/lib/capture/clock";
import { sha256Hex } from "@/lib/capture/pcm";
import type { MicPosition } from "@/lib/capture/presets";
import {
  assembleBlob,
  listUnfinished,
  putRecording,
  type StoredRecording,
} from "@/lib/capture/segment-store";
import { finishTrack, uploadPending } from "@/lib/capture/uploader";
import { canVibrate, WebCaptureEngine } from "@/lib/capture/web-engine";
import { EXTENSIONS } from "@/lib/capture/recording-actions";
import { useLevel } from "@/hooks/use-capture-level";
import { LevelMeter } from "./capture-setup";
import { DarkRecordingScreen } from "./dark-screen";

type Phase =
  | "loading"
  | "invalid"
  | "unsupported"
  | "ready"
  | "starting"
  | "recording"
  | "sending"
  | "waiting_for_wifi"
  | "done"
  | "closed"
  | "removed";

const POLL_MS = 5000;

/**
 * The page a room-mic phone opens from the QR code. No sign-in: the signed link is the
 * only credential, and it can only send audio for one position in one session.
 * The phone records its own copy, keeps it on the device, and sends it when the main
 * phone stops (or when it is back online).
 */
export function JoinPage({ token }: { token: string }) {
  const [phase, setPhase] = useState<Phase>("loading");
  const [info, setInfo] = useState<JoinInfo | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [elapsed, setElapsed] = useState(0);
  const [gaps, setGaps] = useState(0);
  const [dimmed, setDimmed] = useState(false);
  const [localKey, setLocalKey] = useState<string | null>(null);
  const engine = useMemo(() => (WebCaptureEngine.supported() ? new WebCaptureEngine() : null), []);
  const level = useLevel(phase === "recording" ? engine : null);
  const api = useMemo(() => joinApi.recording(token), [token]);
  const phaseRef = useRef<Phase>("loading");
  const startedAt = useRef(0);
  const uploading = useRef(false);
  const background = useRef<Promise<unknown> | null>(null);
  phaseRef.current = phase;
  // Measured while the person reads the page, so Start stays inside the tap gesture.
  const clockSync = useMemo(() => syncClock(joinApi.serverTime, { timeoutMs: 2500 }), []);

  const fail = (error: unknown) => {
    const status = error instanceof ApiError ? error.status : undefined;
    if (status === 403) {
      setPhase("removed");
      return true;
    }
    if (status === 401 || status === 404) {
      setProblem(
        status === 404
          ? "This session no longer exists."
          : "This room-mic link has expired or is not valid. Ask for a new code.",
      );
      setPhase("invalid");
      return true;
    }
    return false;
  };

  /** Send what is kept on this phone; safe to call repeatedly. */
  const send = useCallback(
    async (key: string, track: string, force = false) => {
      if (uploading.current) return;
      uploading.current = true;
      setPhase("sending");
      void joinApi.info(token, "uploading").catch(() => undefined);
      await background.current; // let a background send finish first
      try {
        const result = await finishTrack(api, key, track, { force });
        if (result.status === "completed") {
          setPhase("done");
          if (canVibrate()) navigator.vibrate(80);
        } else if (result.status === "waiting_for_wifi") setPhase("waiting_for_wifi");
        else {
          setProblem(
            `${result.remaining} part(s) still to send. They are safe on this phone; retrying.`,
          );
          window.setTimeout(() => {
            uploading.current = false;
            void send(key, track, force);
          }, 15_000);
          return;
        }
      } catch (error) {
        if (!fail(error)) {
          setProblem("Could not reach HakiScribe. The recording is safe on this phone; retrying.");
          window.setTimeout(() => {
            uploading.current = false;
            void send(key, track, force);
          }, 15_000);
          return;
        }
      } finally {
        uploading.current = false;
      }
    },
    [api, token],
  );

  const stopAndSend = useCallback(async () => {
    if (!engine || !localKey || !info) return;
    if (phaseRef.current !== "recording") return;
    setDimmed(false);
    setPhase("sending");
    await engine.stop().catch(() => null);
    await send(localKey, info.track);
  }, [engine, info, localKey, send]);

  // Load the link, and pick up a recording a reload left behind on this phone.
  useEffect(() => {
    let cancelled = false;
    void (async () => {
      const key = `join-${(await sha256Hex(new TextEncoder().encode(token))).slice(0, 24)}`;
      setLocalKey(key);
      let next: JoinInfo;
      try {
        next = await joinApi.info(token);
      } catch (error) {
        if (!cancelled && !fail(error)) {
          setProblem("Could not reach HakiScribe. Check this phone's connection and reload.");
          setPhase("invalid");
        }
        return;
      }
      if (cancelled) return;
      setInfo(next);
      const left = (await listUnfinished(key).catch(() => [] as StoredRecording[]))[0];
      if (left) {
        // The page was closed mid-recording: keep what was captured and send it.
        if (left.state === "recording") await putRecording({ ...left, state: "stopped" });
        void send(key, left.track);
        return;
      }
      if (next.uploaded) setPhase("done");
      else if (next.state === "stopped") setPhase("closed");
      else if (!engine) setPhase("unsupported");
      else setPhase("ready");
    })();
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [token]);

  // Watch for the main phone stopping (and tell it we're alive).
  useEffect(() => {
    if (!["ready", "recording"].includes(phase)) return;
    const timer = window.setInterval(() => {
      const status = phaseRef.current === "recording" ? "recording" : "ready";
      joinApi
        .info(token, status)
        .then((next) => {
          setInfo(next);
          if (next.state === "stopped") {
            if (phaseRef.current === "recording") void stopAndSend();
            else if (phaseRef.current === "ready") setPhase("closed");
          }
        })
        .catch((error) => {
          if (
            error instanceof ApiError &&
            error.status === 403 &&
            phaseRef.current === "recording"
          ) {
            void engine?.stop().catch(() => null);
            setDimmed(false);
          }
          fail(error);
        });
    }, POLL_MS);
    return () => window.clearInterval(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [phase, token, stopAndSend]);

  useEffect(() => {
    if (phase !== "recording") return;
    const timer = window.setInterval(() => setElapsed(Date.now() - startedAt.current), 1000);
    return () => window.clearInterval(timer);
  }, [phase]);

  // Back online: finish sending.
  useEffect(() => {
    const onOnline = () => {
      if (localKey && info && ["sending", "waiting_for_wifi"].includes(phaseRef.current))
        void send(localKey, info.track);
    };
    window.addEventListener("online", onOnline);
    return () => window.removeEventListener("online", onOnline);
  }, [info, localKey, send]);

  useEffect(() => () => void engine?.dispose(), [engine]);

  const start = async () => {
    if (!engine || !info || !localKey) return;
    setPhase("starting");
    setProblem(null);
    try {
      await engine.prepare(info.room_mode);
      const clockOffsetMs = await Promise.race([
        clockSync,
        new Promise<undefined>((resolve) => window.setTimeout(() => resolve(undefined), 500)),
      ]);
      await engine.start({
        sessionId: localKey,
        preset: info.preset,
        // Room-mic positions beyond the primary's list (client, table) are stored as given.
        position: info.position as MicPosition,
        track: info.track,
        clockOffsetMs,
        joinToken: token,
        websocketUrl: null,
        onCaption: () => undefined,
        onResumed: () => {
          setGaps((n) => n + 1);
          toast.warning("Recording resumed after an interruption. The gap is marked.", {
            duration: canVibrate() ? 15_000 : Infinity,
          });
        },
        onSegmentStored: (index) => {
          // Send finished parts about once a minute so the end has little left.
          if ((index + 1) % 6 !== 0 || background.current) return;
          background.current = uploadPending(api, localKey, info.track)
            .catch(() => undefined)
            .finally(() => {
              background.current = null;
            });
        },
      });
      startedAt.current = Date.now();
      setElapsed(0);
      setPhase("recording");
      void joinApi.info(token, "recording").catch(() => undefined);
    } catch (error) {
      setProblem(
        error instanceof Error &&
          /denied|permission|notallowed/i.test(`${error.name} ${error.message}`)
          ? "This phone did not allow the microphone. Allow it in the browser settings, then tap Start again."
          : "The microphone could not start. Close other apps using it and try again.",
      );
      setPhase("ready");
    }
  };

  const saveCopy = async () => {
    if (!localKey || !info) return;
    const rows = await listUnfinished(localKey).catch(() => [] as StoredRecording[]);
    const blob = await assembleBlob(localKey, info.track);
    if (!blob) return;
    const href = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = href;
    link.download = `hakiscribe-room-mic-${info.track}.${EXTENSIONS[rows[0]?.container ?? "webm"] ?? "bin"}`;
    link.click();
    window.setTimeout(() => URL.revokeObjectURL(href), 10_000);
  };

  const where = info ? info.position_label : "Room mic";

  return (
    <div className="relative flex min-h-[100svh] flex-col bg-primary text-primary-foreground">
      {dimmed && phase === "recording" ? (
        <DarkRecordingScreen
          elapsed={elapsed}
          gaps={gaps}
          label={`Room mic · ${where}`}
          onWake={() => setDimmed(false)}
        />
      ) : null}
      <header className="flex items-center justify-between gap-3 border-b border-primary-foreground/15 px-4 py-3">
        <img src={logoAsset} alt="HakiScribe" className="h-10 w-auto object-contain" />
        <span className="rounded-full border border-primary-foreground/20 bg-primary-foreground/10 px-3 py-1 text-xs">
          Room mic
        </span>
      </header>
      <main className="mx-auto flex w-full max-w-md flex-1 flex-col px-5 py-8 text-center">
        {info ? (
          <>
            <p className="text-sm text-primary-foreground/70">{info.session_title || "Hearing"}</p>
            <h1 className="mt-1 font-serif text-3xl font-semibold">{where}</h1>
          </>
        ) : null}

        {phase === "loading" ? <Loader2 className="mx-auto mt-16 size-8 animate-spin" /> : null}

        {phase === "invalid" || phase === "unsupported" ? (
          <p className="mt-16 leading-7">
            {phase === "unsupported"
              ? "This browser cannot record here. Open the link in Chrome (Android) or Safari (iPhone)."
              : problem}
          </p>
        ) : null}

        {phase === "ready" || phase === "starting" ? (
          <div className="mt-10 flex flex-1 flex-col">
            <p className="leading-7 text-primary-foreground/85">
              Leave this phone at the {where.toLowerCase()}, screen up and plugged in if you can. It
              records its own copy so the record catches everyone clearly. It stops and sends by
              itself when the main phone stops.
            </p>
            <p className="mt-3 text-xs text-primary-foreground/65">
              This page only sends audio. It cannot see the transcript or anything else in
              HakiScribe.
            </p>
            {problem ? <p className="mt-4 text-sm">{problem}</p> : null}
            <Button
              variant="warm"
              className="mt-auto h-20 w-full text-lg"
              disabled={phase === "starting"}
              onClick={() => void start()}
            >
              {phase === "starting" ? (
                <Loader2 className="animate-spin" />
              ) : (
                <Mic className="size-6" />
              )}{" "}
              Start recording
            </Button>
          </div>
        ) : null}

        {phase === "recording" ? (
          <div className="mt-8 flex flex-1 flex-col">
            <p className="flex items-center justify-center gap-2 text-sm">
              <span className="size-2 animate-live-dot rounded-full bg-action" /> Recording
            </p>
            <p className="mt-3 font-mono text-5xl tabular-nums">{formatDuration(elapsed)}</p>
            <LevelMeter level={level} className="mt-6" />
            {gaps ? (
              <p className="mt-2 text-xs text-primary-foreground/70">
                {gaps} interruption{gaps === 1 ? "" : "s"} marked
              </p>
            ) : null}
            <p className="mt-6 text-sm leading-6 text-primary-foreground/80">
              Keep this page open. Use Dark screen to save battery without the phone locking.
            </p>
            <div className="mt-auto grid gap-3">
              <Button variant="warm" className="h-16 text-base" onClick={() => setDimmed(true)}>
                <Moon /> Dark screen
              </Button>
              <Button
                variant="quiet"
                className="h-12 border-primary-foreground/25 bg-primary-foreground/10 text-primary-foreground hover:bg-primary-foreground/20"
                onClick={() => void stopAndSend()}
              >
                <Square className="fill-current" /> Stop and send now
              </Button>
            </div>
          </div>
        ) : null}

        {phase === "sending" || phase === "waiting_for_wifi" ? (
          <div className="mt-16">
            {phase === "sending" ? (
              <Loader2 className="mx-auto size-8 animate-spin" />
            ) : (
              <WifiOff className="mx-auto size-8" />
            )}
            <p className="mt-4 leading-7">
              {phase === "sending"
                ? "Sending the recording. Keep this page open."
                : "This is a full-quality court recording. It sends on Wi-Fi to spare your data."}
            </p>
            {problem ? <p className="mt-3 text-sm text-primary-foreground/75">{problem}</p> : null}
            {phase === "waiting_for_wifi" && localKey && info ? (
              <Button
                variant="warm"
                className="mt-6 h-14 w-full"
                onClick={() => void send(localKey, info.track, true)}
              >
                <UploadCloud /> Send now on mobile data
              </Button>
            ) : null}
          </div>
        ) : null}

        {phase === "done" ? (
          <div className="mt-16">
            <CheckCircle2 className="mx-auto size-12" />
            <p className="mt-4 text-xl font-semibold">Done, thank you</p>
            <p className="mt-2 leading-7 text-primary-foreground/80">
              The recording arrived and was checked. You can close this page.
            </p>
          </div>
        ) : null}

        {phase === "closed" ? (
          <p className="mt-16 leading-7">
            This recording has already ended. Nothing more is needed from this phone.
          </p>
        ) : null}

        {phase === "removed" ? (
          <div className="mt-16">
            <p className="leading-7">
              The person recording removed this mic, so it can no longer send. Anything recorded is
              still on this phone.
            </p>
            <Button
              variant="quiet"
              className="mt-6 text-foreground"
              onClick={() => void saveCopy()}
            >
              <Download /> Save a copy
            </Button>
          </div>
        ) : null}
      </main>
    </div>
  );
}
