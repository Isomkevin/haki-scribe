import { useEffect, useRef, useState } from "react";
import {
  FileAudio,
  Gavel,
  HardDrive,
  Landmark,
  Lock,
  Mic,
  TriangleAlert,
  Users,
  Video,
  Wifi,
} from "lucide-react";
import type { ComponentType } from "react";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import {
  inputWarning,
  RECORDING_PRESET_IDS,
  RECORDING_PRESETS,
  ROOM_MODE_IDS,
  ROOM_MODES,
  type RecordingPreset,
  type RoomMode,
} from "@/lib/capture/presets";
import { WebCaptureEngine, type AudioInputInfo } from "@/lib/capture/web-engine";
import { useLevel } from "@/hooks/use-capture-level";
import { loadWorkspaceSettings, resolveCapturePreset } from "@/lib/workspace-settings";
import { IMPORT_ACCEPT } from "@/lib/capture/import";
import { BudgetMicGuide } from "./budget-mics";
import { CallAudioPicker, type SharedCall } from "./call-audio-picker";
import { isIosDevice } from "@/lib/capture/platform";

export interface CaptureChoice {
  roomMode: RoomMode;
  preset: RecordingPreset;
  presetChoice: RecordingPreset | "auto";
  inputId: string;
  /** Virtual hearing on a computer: the shared call tab, recorded as its own track. */
  call?: SharedCall | null;
}

const ROOM_ICONS: Record<RoomMode, ComponentType<{ className?: string }>> = {
  courtroom: Gavel,
  chambers: Landmark,
  meeting: Users,
  virtual: Video,
};

/** dBFS → 0..100 for the meter (-60 dBFS = empty, 0 dBFS = full). */
function meterPercent(dbfs: number) {
  return Math.max(0, Math.min(100, ((dbfs + 60) / 60) * 100));
}

export function LevelMeter({ level, className }: { level: number; className?: string }) {
  const pct = meterPercent(level);
  return (
    <div
      className={cn(
        "h-2.5 w-full overflow-hidden rounded-full bg-primary-foreground/15",
        className,
      )}
      aria-hidden
    >
      <div
        className={cn(
          "h-full rounded-full transition-[width] duration-100",
          level > -6 ? "bg-red-400" : level > -45 ? "bg-emerald-400" : "bg-amber-300",
        )}
        style={{ width: `${pct}%` }}
      />
    </div>
  );
}

export function CaptureSetup({
  engine,
  starting,
  onStart,
  onImport,
}: {
  engine: WebCaptureEngine;
  starting: boolean;
  onStart: (choice: CaptureChoice) => void;
  /** Lock-safe fallback: bring in a file recorded with the phone's own recorder app. */
  onImport: (file: File, choice: CaptureChoice) => void;
}) {
  const fileInput = useRef<HTMLInputElement>(null);
  const ios = isIosDevice();
  const defaults = loadWorkspaceSettings().workspace;
  const [roomMode, setRoomMode] = useState<RoomMode>(defaults.captureRoomMode);
  const [presetChoice, setPresetChoice] = useState<RecordingPreset | "auto">(
    defaults.capturePreset,
  );
  const [inputId, setInputId] = useState(defaults.captureInputId);
  const [inputs, setInputs] = useState<AudioInputInfo[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [ready, setReady] = useState(false);
  const [call, setCall] = useState<SharedCall | null>(null);
  useEffect(() => {
    if (roomMode !== "virtual" && call) {
      call.stream.getTracks().forEach((t) => t.stop());
      setCall(null);
    }
  }, [roomMode, call]);
  const level = useLevel(ready ? engine : null);
  const preset = resolveCapturePreset(roomMode, presetChoice);

  useEffect(() => {
    let cancelled = false;
    setReady(false);
    engine
      .prepare(roomMode, inputId || null)
      .then(async () => {
        if (cancelled) return;
        const list = await WebCaptureEngine.listInputs();
        if (cancelled) return;
        setInputs(list);
        setError(null);
        setReady(true);
      })
      .catch((caught: unknown) => {
        if (cancelled) return;
        const name = caught instanceof DOMException ? caught.name : "";
        if (name === "OverconstrainedError" || name === "NotFoundError") {
          // Saved mic no longer present: fall back to the system default.
          setInputId("");
          return;
        }
        setError(
          name === "NotAllowedError"
            ? "Microphone access is blocked. Allow it in the browser or phone settings, then try again."
            : "The microphone could not be opened. Check that no other app is using it.",
        );
      });
    return () => {
      cancelled = true;
    };
  }, [engine, roomMode, inputId]);

  const activeLabel =
    inputs.find((i) => i.deviceId === (inputId || engine.activeInput.deviceId))?.label ??
    engine.activeInput.label;
  const warning = inputWarning(inputs.find((i) => i.label === activeLabel)?.kind ?? "unknown");
  const presetInfo = RECORDING_PRESETS[preset];

  return (
    <div className="mx-auto w-full max-w-2xl space-y-6">
      <section>
        <p className="text-xs font-semibold uppercase tracking-[0.14em] text-primary-foreground/60">
          Where are you recording?
        </p>
        <div className="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-4">
          {ROOM_MODE_IDS.map((id) => {
            const Icon = ROOM_ICONS[id];
            const active = roomMode === id;
            return (
              <button
                key={id}
                type="button"
                onClick={() => setRoomMode(id)}
                aria-pressed={active}
                className={cn(
                  "flex min-h-20 flex-col items-start gap-1 rounded-lg border px-3 py-2.5 text-left transition",
                  active
                    ? "border-action bg-action/20 text-primary-foreground"
                    : "border-primary-foreground/15 bg-primary-foreground/5 text-primary-foreground/80 hover:bg-primary-foreground/10",
                )}
              >
                <Icon className="size-4" />
                <span className="text-sm font-semibold">{ROOM_MODES[id].label}</span>
                <span className="text-[11px] leading-snug text-primary-foreground/60">
                  {ROOM_MODES[id].description}
                </span>
              </button>
            );
          })}
        </div>
      </section>

      {roomMode === "virtual" ? (
        <section>
          <p className="text-xs font-semibold uppercase tracking-[0.14em] text-primary-foreground/60">
            Call audio
          </p>
          <div className="mt-3">
            <CallAudioPicker value={call} onChange={setCall} />
          </div>
        </section>
      ) : null}

      <section>
        <p className="text-xs font-semibold uppercase tracking-[0.14em] text-primary-foreground/60">
          Recording quality
        </p>
        <div className="mt-3 grid gap-2 sm:grid-cols-3">
          {RECORDING_PRESET_IDS.map((id) => {
            const info = RECORDING_PRESETS[id];
            const active = preset === id;
            return (
              <button
                key={id}
                type="button"
                onClick={() =>
                  setPresetChoice(id === ROOM_MODES[roomMode].defaultPreset ? "auto" : id)
                }
                aria-pressed={active}
                className={cn(
                  "rounded-lg border px-3 py-2.5 text-left transition",
                  active
                    ? "border-action bg-action/20"
                    : "border-primary-foreground/15 bg-primary-foreground/5 hover:bg-primary-foreground/10",
                )}
              >
                <span className="flex items-center justify-between gap-2 text-sm font-semibold">
                  {info.label}
                  {info.forTheRecord ? (
                    <span className="rounded-full bg-primary-foreground/15 px-2 py-0.5 text-[10px] font-medium">
                      For the record
                    </span>
                  ) : null}
                </span>
                <span className="mt-1 block text-[11px] leading-snug text-primary-foreground/65">
                  {info.description}
                </span>
                <span className="mt-1.5 flex items-center gap-1 text-[11px] text-primary-foreground/60">
                  <HardDrive className="size-3" /> ~{info.approxMbPerHour} MB per hour
                </span>
              </button>
            );
          })}
        </div>
        {presetInfo.uploadOn === "wifi" ? (
          <p className="mt-2 flex items-center gap-1.5 text-xs text-primary-foreground/65">
            <Wifi className="size-3.5" /> Saved on this device as you record. Uploads on Wi-Fi; live
            captions still use mobile data.
          </p>
        ) : null}
      </section>

      <section>
        <p className="text-xs font-semibold uppercase tracking-[0.14em] text-primary-foreground/60">
          Microphone
        </p>
        <div className="mt-3 rounded-lg border border-primary-foreground/15 bg-primary-foreground/5 p-3">
          <div className="flex items-center gap-2">
            <Mic className="size-4 shrink-0 text-primary-foreground/70" />
            <select
              aria-label="Microphone"
              value={inputId}
              onChange={(event) => setInputId(event.target.value)}
              className="h-10 min-w-0 flex-1 rounded-md border border-primary-foreground/20 bg-primary px-2 text-sm text-primary-foreground outline-none focus:ring-1 focus:ring-action"
            >
              <option value="">System default</option>
              {inputs.map((input) => (
                <option key={input.deviceId} value={input.deviceId}>
                  {input.label}
                </option>
              ))}
            </select>
          </div>
          <LevelMeter level={level} className="mt-3" />
          <p className="mt-2 text-xs leading-5 text-primary-foreground/65">
            {roomMode === "courtroom" || roomMode === "chambers"
              ? "Ask the person furthest away to speak. The bar should reach green. If it stays amber, move the phone closer to them or use a USB or table mic."
              : "Speak normally. The bar should reach green for everyone at the table."}
          </p>
          {warning ? (
            <p className="mt-2 flex items-start gap-1.5 text-xs text-amber-200">
              <TriangleAlert className="mt-0.5 size-3.5 shrink-0" /> {warning}
            </p>
          ) : null}
        </div>
      </section>

      {error ? <p className="text-center text-sm text-primary-foreground">{error}</p> : null}

      <Button
        variant="warm"
        className="h-16 w-full text-lg shadow-lg"
        disabled={!ready || starting}
        onClick={() =>
          onStart({
            roomMode,
            preset,
            presetChoice,
            inputId,
            call: roomMode === "virtual" ? call : null,
          })
        }
      >
        <Mic className="size-6" /> {starting ? "Starting…" : "Start recording"}
      </Button>
      <p className="text-center text-xs text-primary-foreground/55">
        Keep this screen open. On a phone, plug in to charge for long hearings.
      </p>
      {ios ? (
        <p className="rounded-lg border border-amber-200/30 bg-amber-200/10 px-3 py-2 text-xs leading-5 text-amber-100">
          <strong>iPhone:</strong> the microphone stops if the screen locks. Before a long hearing
          set <strong>Settings › Display &amp; Brightness › Auto-Lock</strong> to Never, and turn on{" "}
          <strong>Guided Access</strong> (Settings › Accessibility › Guided Access, then
          triple-click the side button in HakiScribe) to keep HakiScribe on screen. Use{" "}
          <strong>Dark screen</strong> while recording.
        </p>
      ) : null}

      <BudgetMicGuide roomMode={roomMode} />

      <details className="rounded-lg border border-primary-foreground/15 bg-primary-foreground/5 px-3 py-2.5">
        <summary className="flex cursor-pointer items-center gap-2 text-sm font-semibold">
          <Lock className="size-4" /> Need the phone locked during the hearing?
        </summary>
        <div className="mt-2 space-y-2 text-xs leading-5 text-primary-foreground/75">
          <p>
            Browsers stop the microphone when the screen locks. HakiScribe keeps the screen awake,
            offers a dark screen while recording, and if the phone does lock it re-opens the mic
            when you unlock and marks the missing time in the record.
          </p>
          {ios ? (
            <p>
              On iPhone, for a long hearing: set{" "}
              <strong>Settings › Display &amp; Brightness › Auto-Lock</strong> to Never, and use{" "}
              <strong>Guided Access</strong> (Settings › Accessibility) to keep HakiScribe on
              screen.
            </p>
          ) : (
            <p>
              On Android, keep HakiScribe open; it stops the screen from timing out while recording.
            </p>
          )}
          <p>
            If the phone must be locked or put away, record with the phone&apos;s own recorder app
            (it keeps recording when locked) and import the file here afterwards. It is hashed and
            uploaded like any HakiScribe recording.
          </p>
          <input
            ref={fileInput}
            type="file"
            accept={IMPORT_ACCEPT}
            className="hidden"
            onChange={(event) => {
              const file = event.target.files?.[0];
              event.target.value = "";
              if (file) onImport(file, { roomMode, preset, presetChoice, inputId });
            }}
          />
          <Button
            variant="quiet"
            size="sm"
            disabled={starting}
            className="border-primary-foreground/20 bg-primary-foreground/10 text-primary-foreground hover:bg-primary-foreground/20"
            onClick={() => fileInput.current?.click()}
          >
            <FileAudio /> Import a recording
          </Button>
        </div>
      </details>
    </div>
  );
}
