import { useEffect, useRef, useState } from "react";
import { Check, CircleAlert, Loader2, Pause, Play, RotateCcw } from "lucide-react";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import {
  friendlyErrorMessage,
  hakiApi,
  recordPassApi,
  type RecordPassState,
  type SessionDetail,
} from "@/lib/hakiscribe";
import { PageShell } from "./shell";
import { recordPassActive, useRecordPass } from "@/hooks/use-record-pass";

const STEPS: { id: string; label: string }[] = [
  { id: "decode", label: "Preparing the recording" },
  { id: "speakers", label: "Telling speakers apart" },
  { id: "segment", label: "Finding speech" },
  { id: "transcribe", label: "Transcribing every passage" },
  { id: "roles", label: "Suggesting who is who" },
  { id: "write", label: "Saving the record transcript" },
];

function stepIndex(step: string | undefined) {
  if (step === "complete") return STEPS.length;
  const index = STEPS.findIndex((s) => s.id === step);
  return index < 0 ? 0 : index;
}

/** Full-screen progress while the record transcript is built. */
export function RecordPassScreen({
  session,
  onDone,
  onSkip,
}: {
  session: SessionDetail;
  onDone: (detail: SessionDetail) => void;
  onSkip: () => void;
}) {
  const pass = useRecordPass(session.id, session.record_pass);
  const state = pass.data;
  const [restarting, setRestarting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const finished = useRef(false);

  useEffect(() => {
    if (state?.state !== "done" || finished.current) return;
    finished.current = true;
    void hakiApi
      .getSession(session.id)
      .then(onDone)
      .catch((caught) => setError(friendlyErrorMessage(caught)));
  }, [state?.state, session.id, onDone]);

  const restart = async () => {
    setRestarting(true);
    setError(null);
    try {
      await recordPassApi.start(session.id);
      await pass.refetch();
    } catch (caught) {
      setError(friendlyErrorMessage(caught));
    } finally {
      setRestarting(false);
    }
  };

  const current = stepIndex(state?.step);
  const pct = Math.round((state?.progress ?? 0) * 100);
  const failed = state?.state === "error";

  return (
    <PageShell back>
      <main className="mx-auto max-w-2xl px-4 py-12 sm:px-6">
        <p className="text-xs font-semibold uppercase tracking-[0.14em] text-muted-foreground">
          Building the record
        </p>
        <h1 className="mt-2 font-serif text-3xl">
          {failed ? "The record transcript could not be built" : "Transcribing the full recording"}
        </h1>
        <p className="mt-3 text-sm leading-6 text-muted-foreground">
          Live captions were a first draft. HakiScribe now works through the whole kept recording:
          every passage, who said it, and when. You can leave this page; it keeps running on the
          server.
        </p>

        {!failed ? (
          <div className="mt-8">
            <div className="h-2 w-full overflow-hidden rounded-full bg-muted" aria-hidden>
              <div
                className="h-full rounded-full bg-primary transition-[width] duration-500"
                style={{ width: `${pct}%` }}
              />
            </div>
            <p className="mt-2 text-xs text-muted-foreground" aria-live="polite">
              {pct}%{state?.detail ? ` · ${state.detail}` : ""}
            </p>
            <ol className="mt-6 space-y-3">
              {STEPS.map((step, index) => (
                <li key={step.id} className="flex items-center gap-3 text-sm">
                  {index < current ? (
                    <Check className="size-4 text-primary" />
                  ) : index === current ? (
                    <Loader2 className="size-4 animate-spin text-primary" />
                  ) : (
                    <span className="size-4 rounded-full border border-border" />
                  )}
                  <span className={cn(index > current && "text-muted-foreground")}>
                    {step.label}
                  </span>
                </li>
              ))}
            </ol>
          </div>
        ) : (
          <div className="mt-8 rounded-xl border border-destructive/30 bg-destructive/5 p-4 text-sm">
            <p className="flex items-start gap-2">
              <CircleAlert className="mt-0.5 size-4 shrink-0 text-destructive" />
              {state?.error ?? "Something went wrong."}
            </p>
          </div>
        )}

        {error ? <p className="mt-4 text-sm text-destructive">{error}</p> : null}

        <div className="mt-8 flex flex-wrap justify-end gap-3">
          {session.transcript.length ? (
            <Button variant="ghost" onClick={onSkip}>
              Continue with live captions
            </Button>
          ) : null}
          {failed ? (
            <Button onClick={() => void restart()} disabled={restarting}>
              <RotateCcw /> {restarting ? "Starting…" : "Try again"}
            </Button>
          ) : null}
        </div>
      </main>
    </PageShell>
  );
}

/** Compact status for screens that show live captions while the record pass runs or failed. */
export function RecordPassBanner({
  session,
  onReady,
}: {
  session: SessionDetail;
  onReady: () => void;
}) {
  const pass = useRecordPass(session.id, session.record_pass);
  const state = pass.data;
  const notified = useRef(false);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (state?.state === "done" && session.record_pass?.state !== "done" && !notified.current) {
      notified.current = true;
      onReady();
    }
  }, [state?.state, session.record_pass?.state, onReady]);
  if (!state || state.state === "none") return null;
  if (state.state === "done") {
    const meta = state.meta ?? {};
    const diar = meta.diarization ?? {};
    return (
      <p className="mb-4 rounded-lg border border-border bg-muted/40 px-3 py-2 text-xs leading-5 text-muted-foreground">
        Record transcript built from the full recording
        {typeof meta.speakers === "number"
          ? ` · ${meta.speakers} speaker${meta.speakers === 1 ? "" : "s"} told apart`
          : ""}
        {meta.gaps_noted
          ? ` · ${meta.gaps_noted} interruption${meta.gaps_noted === 1 ? "" : "s"} noted`
          : ""}
        {meta.asr_failed
          ? ` · ${meta.asr_failed} passage${meta.asr_failed === 1 ? "" : "s"} marked “Not transcribed”`
          : ""}
        {diar.available === false
          ? ". Speakers could not be told apart automatically on this server; name them by listening."
          : "."}
      </p>
    );
  }
  if (recordPassActive(state))
    return (
      <p className="mb-4 flex items-center gap-2 rounded-lg border border-border bg-muted/40 px-3 py-2 text-xs text-muted-foreground">
        <Loader2 className="size-3.5 animate-spin" /> Building the record transcript (
        {Math.round((state.progress ?? 0) * 100)}%). These are live captions until it is ready.
      </p>
    );
  return (
    <div className="mb-4 flex flex-wrap items-center gap-3 rounded-lg border border-destructive/30 bg-destructive/5 px-3 py-2 text-xs">
      <span className="flex-1">Record transcript not built: {state.error}</span>
      <Button
        size="sm"
        variant="quiet"
        disabled={busy}
        onClick={async () => {
          setBusy(true);
          try {
            await recordPassApi.start(session.id);
            await pass.refetch();
          } finally {
            setBusy(false);
          }
        }}
      >
        <RotateCcw /> Try again
      </Button>
    </div>
  );
}

/** Play a few seconds of the kept recording. One sample plays at a time. */
let stopCurrent: (() => void) | null = null;

export function ListenButton({
  sessionId,
  startMs,
  endMs,
  track = "primary",
}: {
  sessionId: string;
  startMs: number;
  endMs: number;
  /** A room mic's track when it heard this speaker best. */
  track?: string;
}) {
  const [state, setState] = useState<"idle" | "loading" | "playing" | "error">("idle");
  const audio = useRef<HTMLAudioElement | null>(null);
  const url = useRef<string | null>(null);
  useEffect(
    () => () => {
      audio.current?.pause();
      if (url.current) URL.revokeObjectURL(url.current);
    },
    [],
  );
  const stop = () => {
    audio.current?.pause();
    setState("idle");
  };
  const play = async () => {
    if (state === "playing") return stop();
    stopCurrent?.();
    try {
      if (!url.current) {
        setState("loading");
        url.current = URL.createObjectURL(
          await recordPassApi.clip(sessionId, startMs, endMs, track),
        );
      }
      const element = audio.current ?? new Audio();
      audio.current = element;
      element.src = url.current;
      element.onended = () => setState("idle");
      await element.play();
      stopCurrent = stop;
      setState("playing");
    } catch {
      setState("error");
    }
  };
  return (
    <Button
      variant="ghost"
      size="sm"
      onClick={() => void play()}
      disabled={state === "loading"}
      aria-label="Listen to this speaker"
    >
      {state === "playing" ? (
        <Pause />
      ) : state === "loading" ? (
        <Loader2 className="animate-spin" />
      ) : (
        <Play />
      )}
      {state === "error" ? "Unavailable" : state === "playing" ? "Stop" : "Listen"}
    </Button>
  );
}
