import { useEffect, useState } from "react";
import { Check, Copy, Headphones, Loader2, MonitorUp, ShieldAlert, X } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import {
  callCaptureSupport,
  CallAudioError,
  pickCallAudio,
  RECORDING_NOTICE,
  stopStream,
  type CallConsent,
  type CallSource,
  type ConsentBasis,
} from "@/lib/capture/call-audio";
import { useStreamLevel } from "@/hooks/use-stream-level";
import { LevelMeter } from "./capture-setup";

export interface SharedCall {
  stream: MediaStream;
  source: CallSource;
  consent: CallConsent;
}

const BASES: { id: ConsentBasis; label: string; help: string }[] = [
  {
    id: "told_everyone",
    label: "Everyone on the call knows it is being recorded",
    help: "Client calls, mediations, arbitrations, team meetings. Read or paste the notice below.",
  },
  {
    id: "court_leave",
    label: "The court has given leave to record this sitting",
    help: "Courts may prohibit recording virtual proceedings. Record a court sitting only with leave.",
  },
];

/**
 * Virtual hearings and calls on a laptop: share the call's tab so its audio is recorded
 * as its own clean track, after the person confirms everyone has been told.
 */
export function CallAudioPicker({
  value,
  onChange,
}: {
  value: SharedCall | null;
  onChange: (call: SharedCall | null) => void;
}) {
  const support = callCaptureSupport();
  const [basis, setBasis] = useState<ConsentBasis | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const level = useStreamLevel(value?.stream ?? null);

  // If the person stops sharing from the browser's own bar before recording starts.
  useEffect(() => {
    const track = value?.stream.getAudioTracks()[0];
    if (!track) return;
    const ended = () => onChange(null);
    track.addEventListener("ended", ended);
    return () => track.removeEventListener("ended", ended);
  }, [value, onChange]);

  if (!support.supported) {
    return (
      <p className="rounded-lg border border-primary-foreground/15 bg-primary-foreground/5 p-3 text-xs leading-5 text-primary-foreground/75">
        {support.reason}
      </p>
    );
  }

  const choose = async () => {
    if (!basis) return;
    setBusy(true);
    setProblem(null);
    try {
      const { stream, source } = await pickCallAudio();
      onChange({
        stream,
        source,
        consent: { confirmed: true, basis, at: Date.now(), notice: RECORDING_NOTICE },
      });
    } catch (error) {
      if (error instanceof CallAudioError && error.reason === "cancelled") setProblem(null);
      else setProblem(error instanceof Error ? error.message : "The call could not be shared.");
    } finally {
      setBusy(false);
    }
  };

  if (value) {
    return (
      <div className="rounded-lg border border-action/60 bg-action/15 p-3">
        <div className="flex items-center gap-2">
          <Check className="size-4 shrink-0" />
          <p className="min-w-0 flex-1 text-sm font-semibold">Capturing {value.source.label}</p>
          <Button
            size="sm"
            variant="ghost"
            className="h-8 text-primary-foreground hover:bg-primary-foreground/10"
            onClick={() => {
              stopStream(value.stream);
              onChange(null);
            }}
          >
            <X /> Stop sharing
          </Button>
        </div>
        <LevelMeter level={level} className="mt-3" />
        <p className="mt-2 text-xs leading-5 text-primary-foreground/70">
          The bar moves when people on the call speak. Recorded as its own track; your microphone
          records you.
        </p>
      </div>
    );
  }

  return (
    <div className="space-y-3 rounded-lg border border-primary-foreground/15 bg-primary-foreground/5 p-3">
      <p className="text-sm leading-6">
        On this computer HakiScribe can record the call itself: Teams, Zoom or Google Meet in a
        browser tab. Clearer than letting the microphone hear the speakers, and no bot joins the
        call.
      </p>
      <fieldset className="space-y-2">
        <legend className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-[0.12em] text-primary-foreground/60">
          <ShieldAlert className="size-3.5" /> Before you record
        </legend>
        {BASES.map((item) => (
          <label
            key={item.id}
            className={cn(
              "flex cursor-pointer gap-2.5 rounded-md border px-3 py-2",
              basis === item.id ? "border-action bg-action/15" : "border-primary-foreground/15",
            )}
          >
            <input
              type="radio"
              name="call-consent"
              className="mt-1 accent-[var(--color-action)]"
              checked={basis === item.id}
              onChange={() => setBasis(item.id)}
            />
            <span>
              <span className="block text-sm font-medium">{item.label}</span>
              <span className="block text-xs leading-5 text-primary-foreground/65">
                {item.help}
              </span>
            </span>
          </label>
        ))}
      </fieldset>
      <div className="rounded-md bg-primary-foreground/10 p-2.5 text-xs leading-5">
        <p className="text-primary-foreground/85">“{RECORDING_NOTICE}”</p>
        <Button
          size="sm"
          variant="ghost"
          className="mt-1 h-7 px-2 text-primary-foreground hover:bg-primary-foreground/10"
          onClick={() => {
            void navigator.clipboard
              .writeText(RECORDING_NOTICE)
              .then(() => toast.success("Notice copied. Paste it into the meeting chat."));
          }}
        >
          <Copy /> Copy for the meeting chat
        </Button>
      </div>
      <Button
        variant="quiet"
        className="h-12 w-full border-primary-foreground/25 bg-primary-foreground/10 text-primary-foreground hover:bg-primary-foreground/20"
        disabled={!basis || busy}
        onClick={() => void choose()}
      >
        {busy ? <Loader2 className="animate-spin" /> : <MonitorUp />} Choose the call&apos;s tab
      </Button>
      <p className="text-xs leading-5 text-primary-foreground/65">
        In the window that opens, pick the call&apos;s tab and switch on{" "}
        <strong>Also share tab audio</strong>. The picture is never recorded.
      </p>
      <p className="flex items-start gap-1.5 text-xs leading-5 text-primary-foreground/65">
        <Headphones className="mt-0.5 size-3.5 shrink-0" /> Wear headphones so your microphone does
        not hear the call a second time.
      </p>
      {problem ? <p className="text-sm text-amber-100">{problem}</p> : null}
    </div>
  );
}
