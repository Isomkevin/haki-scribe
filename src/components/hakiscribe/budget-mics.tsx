import { Sparkles } from "lucide-react";
import { micOptionsFor } from "@/lib/capture/hardware";
import { ROOM_MODES, type RoomMode } from "@/lib/capture/presets";

/** "Better sound on a budget": options from free to firm-standard for the chosen room. */
export function BudgetMicGuide({ roomMode }: { roomMode: RoomMode }) {
  const options = micOptionsFor(roomMode);
  return (
    <details className="rounded-lg border border-primary-foreground/15 bg-primary-foreground/5 px-3 py-2.5">
      <summary className="flex cursor-pointer items-center gap-2 text-sm font-semibold">
        <Sparkles className="size-4" /> Better sound on a budget · {ROOM_MODES[roomMode].label}
      </summary>
      <ul className="mt-3 space-y-3">
        {options.map((option) => (
          <li key={option.id} className="text-xs leading-5 text-primary-foreground/75">
            <p className="flex flex-wrap items-baseline justify-between gap-x-3 text-sm font-semibold text-primary-foreground">
              {option.title}
              <span className="text-xs font-medium text-primary-foreground/70">
                {option.priceKsh}
              </span>
            </p>
            <p className="text-primary-foreground/60">{option.example}</p>
            <p className="mt-0.5">{option.why}</p>
            {option.needs ? (
              <p className="text-primary-foreground/55">Needs: {option.needs}</p>
            ) : null}
          </li>
        ))}
      </ul>
      <p className="mt-3 text-[11px] text-primary-foreground/50">
        Prices are a rough Nairobi guide and change often. Avoid Bluetooth mics for a record.
      </p>
    </details>
  );
}
