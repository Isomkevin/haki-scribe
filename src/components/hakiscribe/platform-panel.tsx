import { useCallback, useEffect, useState } from "react";
import { Link } from "@tanstack/react-router";
import {
  Anchor,
  CheckCircle2,
  Download,
  ExternalLink,
  Loader2,
  RefreshCw,
  ShieldCheck,
} from "lucide-react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import {
  friendlyErrorMessage,
  platformApi,
  type AnchorReceipt,
  type PlatformStatus,
} from "@/lib/hakiscribe";

const short = (hash?: string) => (hash ? `${hash.slice(0, 10)}…${hash.slice(-6)}` : "—");
const trackLabel = (track: string) =>
  track === "primary" ? "Main recording" : `Room mic · ${track.replace(/_/g, " ")}`;

function receiptLine(receipt: AnchorReceipt | null | undefined): {
  text: string;
  tone: "ok" | "wait" | "warn";
} {
  if (!receipt) return { text: "Not anchored yet", tone: "wait" };
  switch (receipt.status) {
    case "anchored": {
      const where = [receipt.anchor?.chain, receipt.anchor?.network].filter(Boolean).join(" ");
      return { text: `Anchored${where ? ` on ${where}` : ""}`, tone: "ok" };
    }
    case "submitted":
      return { text: "Sent to the ledger, waiting for confirmation", tone: "wait" };
    case "retrying":
      return {
        text: `Keystone unreachable, retrying${receipt.error ? ` (${receipt.error})` : ""}`,
        tone: "warn",
      };
    case "failed":
      return { text: `Could not anchor${receipt.error ? `: ${receipt.error}` : ""}`, tone: "warn" };
    case "revoked":
      return { text: "Revoked in Keystone", tone: "warn" };
    default:
      return { text: "Queued for the next ledger batch", tone: "wait" };
  }
}

function Dot({ tone }: { tone: "ok" | "wait" | "warn" }) {
  return (
    <span
      aria-hidden
      className={cn(
        "mt-1.5 size-2 shrink-0 rounded-full",
        tone === "ok" && "bg-emerald-500",
        tone === "wait" && "bg-amber-400",
        tone === "warn" && "bg-destructive",
      )}
    />
  );
}

/**
 * Record integrity and connections for one session. HakiScribe works on its own; when
 * HakiChain or Keystone is connected, this shows what was filed or anchored and lets
 * the user retry. Nothing here blocks the user's work.
 */
export function PlatformPanel({ sessionId }: { sessionId: string }) {
  const [status, setStatus] = useState<PlatformStatus | null>(null);
  const [syncing, setSyncing] = useState(false);

  const refresh = useCallback(async () => {
    const next = await platformApi.status(sessionId).catch(() => null);
    if (next) setStatus(next);
  }, [sessionId]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const waiting =
    Boolean(status?.pending.length) ||
    Object.values(status?.keystone.tracks ?? {}).some((r) => r.status !== "anchored") ||
    (status?.keystone.transcript && status.keystone.transcript.status !== "anchored");
  useEffect(() => {
    if (!waiting) return;
    const timer = window.setInterval(() => void refresh(), 10_000);
    return () => window.clearInterval(timer);
  }, [refresh, waiting]);

  const syncNow = async () => {
    setSyncing(true);
    try {
      const result = await platformApi.sync(sessionId);
      setStatus(result.status);
      toast.success(result.queued.length ? "Sync started" : "Nothing to sync");
    } catch (error) {
      toast.error(friendlyErrorMessage(error, "Sync could not start."));
    } finally {
      setSyncing(false);
    }
  };

  const downloadText = async () => {
    try {
      const blob = await platformApi.transcriptText(sessionId);
      const href = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = href;
      link.download = `${sessionId}-record-transcript.txt`;
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(href), 10_000);
    } catch (error) {
      toast.error(friendlyErrorMessage(error, "Could not download the transcript text."));
    }
  };

  if (!status) return null;
  const tracks = Object.entries(status.local_integrity);
  const hakichain = status.hakichain;
  const keystone = status.keystone;
  const anyConfigured = hakichain.configured || keystone.configured;

  return (
    <section
      className="chamber-card mt-8 rounded-xl border border-border bg-card px-4 py-4 sm:px-5"
      aria-label="Record integrity and connections"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <ShieldCheck className="size-4 text-primary" />
          <h2 className="text-sm font-semibold">Record integrity & connections</h2>
          <Badge variant={status.mode === "connected" ? "default" : "secondary"}>
            {status.mode === "connected" ? "Connected" : "Standalone"}
          </Badge>
        </div>
        {anyConfigured ? (
          <Button size="sm" variant="quiet" onClick={() => void syncNow()} disabled={syncing}>
            {syncing ? <Loader2 className="animate-spin" /> : <RefreshCw />} Sync now
          </Button>
        ) : null}
      </div>

      <div className="mt-4 space-y-4 text-sm">
        <div>
          <p className="text-xs font-semibold uppercase tracking-[0.12em] text-muted-foreground">
            Kept by HakiScribe
          </p>
          {tracks.length ? (
            <ul className="mt-2 space-y-1.5">
              {tracks.map(([track, info]) => (
                <li
                  key={track}
                  className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-0.5"
                >
                  <span>{trackLabel(track)}</span>
                  <span
                    className="font-mono text-xs text-muted-foreground"
                    title={info.file_sha256}
                  >
                    SHA-256 {short(info.file_sha256)} · {info.segments ?? 0} sealed parts
                  </span>
                </li>
              ))}
            </ul>
          ) : (
            <p className="mt-2 text-muted-foreground">No verified recording on this session yet.</p>
          )}
        </div>

        <div>
          <p className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-[0.12em] text-muted-foreground">
            <Anchor className="size-3" /> Keystone ledger anchor
          </p>
          {!keystone.configured ? (
            <p className="mt-2 text-muted-foreground">
              Not connected. The fingerprints above are kept here;{" "}
              <Link
                to="/connectors"
                className="font-medium text-primary underline-offset-4 hover:underline"
              >
                connect Keystone
              </Link>{" "}
              to also anchor them on a public ledger anyone can check.
            </p>
          ) : (
            <ul className="mt-2 space-y-2">
              {[
                ...tracks.map(([track]) => [trackLabel(track), keystone.tracks[track]] as const),
                ["Record transcript", keystone.transcript] as const,
              ].map(([label, receipt]) => {
                const line = receiptLine(receipt);
                return (
                  <li key={label} className="flex gap-2">
                    <Dot tone={line.tone} />
                    <div className="min-w-0 flex-1">
                      <p>
                        {label}: <span className="text-muted-foreground">{line.text}</span>
                      </p>
                      <div className="flex flex-wrap gap-x-3 text-xs">
                        {receipt?.anchor?.explorerUrl ? (
                          <a
                            href={receipt.anchor.explorerUrl}
                            target="_blank"
                            rel="noreferrer"
                            className="inline-flex items-center gap-1 text-primary"
                          >
                            Ledger transaction <ExternalLink className="size-3" />
                          </a>
                        ) : null}
                        {receipt?.verify_url ? (
                          <a
                            href={receipt.verify_url}
                            target="_blank"
                            rel="noreferrer"
                            className="inline-flex items-center gap-1 text-primary"
                          >
                            Verify on Keystone <ExternalLink className="size-3" />
                          </a>
                        ) : null}
                      </div>
                    </div>
                  </li>
                );
              })}
              {keystone.transcript ? (
                <li>
                  <Button
                    size="sm"
                    variant="ghost"
                    className="h-8 px-2 text-xs"
                    onClick={() => void downloadText()}
                  >
                    <Download /> Transcript text to verify
                  </Button>
                </li>
              ) : null}
            </ul>
          )}
        </div>

        <div>
          <p className="text-xs font-semibold uppercase tracking-[0.12em] text-muted-foreground">
            HakiChain matter workspace
          </p>
          {!hakichain.configured || hakichain.state === "standalone" ? (
            <p className="mt-2 text-muted-foreground">
              Not connected. Everything stays in HakiScribe;{" "}
              <Link
                to="/connectors"
                className="font-medium text-primary underline-offset-4 hover:underline"
              >
                connect HakiChain
              </Link>{" "}
              to file records to your matter workspaces.
            </p>
          ) : hakichain.state === "synced" ? (
            <p className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1">
              <span className="inline-flex items-center gap-1.5">
                <CheckCircle2 className="size-4 text-emerald-600" /> Filed
                {hakichain.passages ? ` (${hakichain.passages} passages)` : ""}
              </span>
              {hakichain.workspace_url ? (
                <a
                  href={hakichain.workspace_url}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center gap-1 text-primary"
                >
                  Open in HakiChain <ExternalLink className="size-3" />
                </a>
              ) : null}
            </p>
          ) : hakichain.state === "not_linked" ? (
            <p className="mt-2 text-muted-foreground">{hakichain.error}</p>
          ) : hakichain.state === "retrying" || hakichain.state === "failed" ? (
            <p className="mt-2 flex gap-2">
              <Dot tone="warn" />
              <span>
                {hakichain.state === "retrying"
                  ? "HakiChain unreachable, retrying automatically."
                  : "Could not file."}{" "}
                <span className="text-muted-foreground">{hakichain.error}</span>
              </span>
            </p>
          ) : (
            <p className="mt-2 text-muted-foreground">
              Files automatically once the record transcript is ready.
            </p>
          )}
        </div>
      </div>
    </section>
  );
}
