import { useCallback, useEffect, useRef, useState } from "react";
import { Download, HardDrive, UploadCloud } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { RECORDING_PRESETS } from "@/lib/capture/presets";
import { assembleBlob, listUnfinished, type StoredRecording } from "@/lib/capture/segment-store";
import { uploadAllowed } from "@/lib/capture/uploader";
import {
  CAPTURE_CHANGED_EVENT,
  EXTENSIONS,
  uploadKeptRecording,
} from "@/lib/capture/recording-actions";

/** Bottom bar shown while a stopped recording for this session is only on this device. */
export function PendingRecordingBanner({ sessionId }: { sessionId: string }) {
  const [pending, setPending] = useState<StoredRecording[]>([]);
  const [busy, setBusy] = useState(false);
  const pendingRef = useRef<StoredRecording[]>([]);

  const refresh = useCallback(async () => {
    const rows = await listUnfinished(sessionId).catch(() => [] as StoredRecording[]);
    // Room-mic recordings upload through their join link, from the join page.
    const stopped = rows.filter((row) => row.state === "stopped" && !row.joinToken);
    pendingRef.current = stopped;
    setPending(stopped);
  }, [sessionId]);

  const upload = useCallback(
    async (force: boolean) => {
      if (busy) return;
      setBusy(true);
      try {
        for (const recording of pendingRef.current) {
          if (!force && !uploadAllowed(recording)) continue;
          await uploadKeptRecording(sessionId, recording.track, force);
        }
      } finally {
        setBusy(false);
        await refresh();
      }
    },
    [busy, refresh, sessionId],
  );

  const saveCopy = async (recording: StoredRecording) => {
    const blob = await assembleBlob(sessionId, recording.track);
    if (!blob) return;
    const href = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = href;
    link.download = `hakiscribe-${sessionId.slice(0, 8)}-${recording.track}.${EXTENSIONS[recording.container] ?? "bin"}`;
    link.click();
    window.setTimeout(() => URL.revokeObjectURL(href), 10_000);
  };

  useEffect(() => {
    void refresh();
    const onChange = () => void refresh();
    const onOnline = () => {
      if (pendingRef.current.length) void upload(false);
    };
    window.addEventListener(CAPTURE_CHANGED_EVENT, onChange);
    window.addEventListener("online", onOnline);
    return () => {
      window.removeEventListener(CAPTURE_CHANGED_EVENT, onChange);
      window.removeEventListener("online", onOnline);
    };
  }, [refresh, upload]);

  const first = pending[0];
  if (!first) return null;
  const mb = Math.max(
    1,
    Math.round((RECORDING_PRESETS[first.preset].approxMbPerHour * first.durationMs) / 3_600_000),
  );

  return (
    <div className="fixed inset-x-0 bottom-0 z-40 px-3 pb-3 safe-bottom">
      <div className="mx-auto flex max-w-2xl flex-wrap items-center gap-3 rounded-xl border border-border bg-card px-4 py-3 shadow-lg">
        <HardDrive className="size-5 shrink-0 text-muted-foreground" />
        <p className="min-w-0 flex-1 text-sm leading-5">
          <span className="font-semibold">Recording saved on this device</span>
          <span className="block text-xs text-muted-foreground">
            {RECORDING_PRESETS[first.preset].label} · about {mb} MB · not yet in the workspace
          </span>
        </p>
        <Button variant="quiet" size="sm" onClick={() => void saveCopy(first)}>
          <Download /> Save copy
        </Button>
        <Button size="sm" disabled={busy} onClick={() => void upload(true)}>
          <UploadCloud /> {busy ? "Uploading…" : "Upload now"}
        </Button>
      </div>
    </div>
  );
}
