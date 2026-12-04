import { useEffect, useState } from "react";
import { Loader2, Plus, QrCode, Share2, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet";
import { cn } from "@/lib/utils";
import {
  friendlyErrorMessage,
  roomMicApi,
  roomMicPositionLabel,
  type RoomMic,
  type RoomMicList,
  type RoomMicPosition,
} from "@/lib/hakiscribe";
import { positionsForRoom, roomMicStatus, svgDataUrl } from "@/lib/capture/room-mic-status";

const MAX_ROOM_MICS = 6;

/**
 * Room mics by QR: a spare phone near the witness box or the bench scans a code and
 * records its own copy, which the record pass lines up with this phone's recording.
 * Nothing is installed on that phone and it never sees the transcript.
 */
export function RoomMicsSheet({
  sessionId,
  roomMode,
  preset,
  open,
  onOpenChange,
  list,
  onChanged,
}: {
  sessionId: string;
  roomMode: string | null | undefined;
  preset: string | null | undefined;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  list: RoomMicList | null;
  onChanged: () => Promise<unknown>;
}) {
  const [shown, setShown] = useState<RoomMic | null>(null);
  const [creating, setCreating] = useState<RoomMicPosition | null>(null);
  const active = (list?.mics ?? []).filter((mic) => !mic.revoked);
  const full = active.length >= MAX_ROOM_MICS;

  // Once the phone has scanned the code, put the code away and say so.
  const joined = shown
    ? active.find((mic) => mic.nonce === shown.nonce)?.presence?.state
    : undefined;
  useEffect(() => {
    if (!shown || !joined) return;
    toast.success(`${shown.position_label} mic connected`);
    setShown(null);
  }, [joined, shown]);

  const add = async (position: RoomMicPosition) => {
    setCreating(position);
    try {
      const mic = await roomMicApi.create(sessionId, position, { preset, roomMode });
      setShown(mic);
      await onChanged();
    } catch (caught) {
      toast.error(friendlyErrorMessage(caught, "Could not add that room mic."));
    } finally {
      setCreating(null);
    }
  };

  const showQr = async (mic: RoomMic) => {
    try {
      setShown(await roomMicApi.qr(sessionId, mic.nonce));
    } catch (caught) {
      toast.error(friendlyErrorMessage(caught, "Could not show that code."));
    }
  };

  const remove = async (mic: RoomMic) => {
    try {
      await roomMicApi.revoke(sessionId, mic.nonce);
      if (shown?.nonce === mic.nonce) setShown(null);
      toast.success(`${mic.position_label} mic removed. Its link no longer works.`);
      await onChanged();
    } catch (caught) {
      toast.error(friendlyErrorMessage(caught, "Could not remove that room mic."));
    }
  };

  const share = async (mic: RoomMic) => {
    const text = `HakiScribe room mic (${mic.position_label}). Open on the phone placed there:`;
    if (navigator.share) {
      await navigator
        .share({ title: "HakiScribe room mic", text, url: mic.join_url })
        .catch(() => undefined);
      return;
    }
    await navigator.clipboard.writeText(mic.join_url).catch(() => undefined);
    toast.success("Link copied");
  };

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent
        side="bottom"
        className="max-h-[92svh] overflow-y-auto rounded-t-2xl pb-[max(1.5rem,env(safe-area-inset-bottom))]"
      >
        <SheetHeader>
          <SheetTitle>Room mics</SheetTitle>
          <SheetDescription>
            Put a spare phone where people speak: the witness box, the bench, the far end of the
            table. Scan the code with that phone&apos;s camera. It records its own copy and sends it
            when you stop, and the record uses whichever mic heard each person best.
          </SheetDescription>
        </SheetHeader>

        {shown && shown.qr_svg ? (
          <div className="mx-auto mt-5 max-w-xs text-center">
            <p className="text-sm font-semibold">{shown.position_label}</p>
            <img
              src={svgDataUrl(shown.qr_svg)}
              alt={`Code for the ${shown.position_label} room mic`}
              className="mx-auto mt-2 aspect-square w-64 max-w-full rounded-lg bg-white p-2"
            />
            <p className="mt-2 text-xs text-muted-foreground">
              Scan with the camera on the phone at the {shown.position_label.toLowerCase()}. Keep it
              plugged in if the hearing is long.
            </p>
            <CantScan mic={shown} />
            <div className="mt-3 flex justify-center gap-2">
              <Button size="sm" variant="quiet" onClick={() => void share(shown)}>
                <Share2 /> Send link
              </Button>

              <Button size="sm" variant="ghost" onClick={() => setShown(null)}>
                Done
              </Button>
            </div>
          </div>
        ) : null}

        {active.length ? (
          <ul className="mt-5 divide-y divide-border rounded-lg border border-border">
            {active.map((mic) => {
              const status = roomMicStatus(mic, list?.state);
              return (
                <li key={mic.nonce} className="flex items-center gap-3 px-3 py-3">
                  <span
                    className={cn(
                      "size-2.5 shrink-0 rounded-full",
                      status.tone === "ok" && "bg-emerald-500",
                      status.tone === "done" && "bg-sky-500",
                      status.tone === "warn" && "bg-amber-500",
                      status.tone === "waiting" && "bg-muted-foreground/40",
                    )}
                    aria-hidden
                  />
                  <div className="min-w-0 flex-1">
                    <p className="text-sm font-medium">
                      {mic.position_label}
                      {mic.track !== mic.position ? (
                        <span className="text-muted-foreground">
                          {" "}
                          · {mic.track.replace(/_/g, " ")}
                        </span>
                      ) : null}
                    </p>
                    <p className="text-xs text-muted-foreground">{status.text}</p>
                  </div>
                  {!mic.uploaded ? (
                    <Button
                      size="icon"
                      variant="ghost"
                      aria-label={`Show code for ${mic.position_label}`}
                      onClick={() => void showQr(mic)}
                    >
                      <QrCode />
                    </Button>
                  ) : null}
                  <Button
                    size="icon"
                    variant="ghost"
                    aria-label={`Remove ${mic.position_label} mic`}
                    onClick={() => void remove(mic)}
                  >
                    <Trash2 />
                  </Button>
                </li>
              );
            })}
          </ul>
        ) : null}

        <div className="mt-5">
          <p className="text-xs font-semibold uppercase tracking-[0.12em] text-muted-foreground">
            {active.length ? "Add another" : "Where is the phone going?"}
          </p>
          <div className="mt-2 flex flex-wrap gap-2">
            {positionsForRoom(roomMode).map((position) => (
              <Button
                key={position}
                size="sm"
                variant="quiet"
                disabled={full || creating !== null}
                onClick={() => void add(position)}
              >
                {creating === position ? <Loader2 className="animate-spin" /> : <Plus />}
                {roomMicPositionLabel(position)}
              </Button>
            ))}
          </div>
          {full ? (
            <p className="mt-2 text-xs text-muted-foreground">
              Up to {MAX_ROOM_MICS} room mics per session.
            </p>
          ) : null}
          <p className="mt-4 text-xs leading-5 text-muted-foreground">
            The link only lets that phone send audio for this session. It cannot see the transcript,
            and you can remove it at any time. Any phone with a browser works; a clip-on mic (about
            KSh 1,900) on it helps in large rooms.
          </p>
        </div>
      </SheetContent>
    </Sheet>
  );
}

/** For a phone that cannot scan: tap the link to copy it, or type the short code. */
function CantScan({ mic }: { mic: RoomMic }) {
  const [copied, setCopied] = useState<"link" | "code" | null>(null);
  const copy = async (text: string, what: "link" | "code") => {
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      // Older browsers and non-secure pages: select-and-copy fallback.
      const area = document.createElement("textarea");
      area.value = text;
      document.body.appendChild(area);
      area.select();
      document.execCommand("copy");
      area.remove();
    }
    setCopied(what);
    toast.success(
      what === "link" ? "Link copied. Paste it into a message to that phone." : "Code copied",
    );
    window.setTimeout(() => setCopied(null), 2500);
  };
  const codeHost = mic.code_url?.replace(/^https?:\/\//, "");
  return (
    <div className="mt-4 rounded-lg border border-border bg-muted/40 p-3 text-left">
      <p className="text-xs font-semibold">Phone can&apos;t scan?</p>
      <button
        type="button"
        onClick={() => void copy(mic.join_url, "link")}
        className="mt-2 flex w-full items-center gap-2 rounded-md border border-border bg-background px-3 py-2 text-left"
        aria-label="Copy the room-mic link"
      >
        <span className="min-w-0 flex-1 truncate font-mono text-xs text-muted-foreground">
          {mic.join_url}
        </span>
        <span className="shrink-0 text-xs font-medium">
          {copied === "link" ? "Copied" : "Tap to copy"}
        </span>
      </button>
      {mic.join_code && codeHost ? (
        <p className="mt-3 text-xs leading-6 text-muted-foreground">
          Or on that phone open{" "}
          <span className="font-mono font-semibold text-foreground">{codeHost}</span> and type{" "}
          <button
            type="button"
            onClick={() => void copy(mic.join_code ?? "", "code")}
            className="rounded bg-background px-1.5 py-0.5 font-mono text-sm font-semibold tracking-[0.2em] text-foreground"
            aria-label={`Join code ${mic.join_code}`}
          >
            {mic.join_code.slice(0, 3)} {mic.join_code.slice(3)}
          </button>
        </p>
      ) : null}
    </div>
  );
}
