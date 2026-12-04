import { useRef } from "react";
import { formatDuration } from "@/lib/hakiscribe";

/**
 * Black screen while recording: keeps the phone awake (so the OS never locks and stops
 * the mic) without lighting up the courtroom. Near-zero power on OLED screens.
 * Press and hold to return, so a brush against the phone cannot stop anything.
 */
export function DarkRecordingScreen({
  elapsed,
  gaps,
  onWake,
  label = "Recording",
}: {
  elapsed: number;
  gaps: number;
  onWake: () => void;
  label?: string;
}) {
  const hold = useRef<number | null>(null);
  const release = () => {
    if (hold.current) window.clearTimeout(hold.current);
    hold.current = null;
  };
  return (
    <div
      className="fixed inset-0 z-50 flex select-none flex-col items-center justify-center bg-black text-[#3a3a3a]"
      onPointerDown={() => {
        hold.current = window.setTimeout(onWake, 700);
      }}
      onPointerUp={release}
      onPointerLeave={release}
      role="button"
      aria-label="Recording continues. Press and hold to show controls."
    >
      <span className="size-2 rounded-full bg-[#5a1a1a]" />
      <p className="mt-3 font-mono text-lg tabular-nums">{formatDuration(elapsed)}</p>
      {gaps ? (
        <p className="mt-1 text-[11px]">
          {gaps} interruption{gaps === 1 ? "" : "s"} marked
        </p>
      ) : null}
      <p className="mt-6 text-[11px]">{label} · press and hold to show controls</p>
    </div>
  );
}
