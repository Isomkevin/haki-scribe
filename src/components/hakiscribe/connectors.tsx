import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState, type ReactNode } from "react";
import { Link, useNavigate, useSearch } from "@tanstack/react-router";
import {
  AlertTriangle,
  ChevronDown,
  Search,
  XCircle,
  CheckCircle2,
  Copy,
  ExternalLink,
  Headphones,
  LayoutGrid,
  Link2,
  List,
  Loader2,
  LockKeyhole,
  Plug,
  RefreshCw,
  ShieldCheck,
  Unplug,
} from "lucide-react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  friendlyErrorMessage,
  hakiApi,
  omiMiniappUrls,
  startIntegrationOAuth,
  type ConnectorHealth,
  type ConnectorHealthState,
  type Integration,
  type IntegrationField,
  type OmiStatus,
} from "@/lib/hakiscribe";
import { SectionHeading } from "./shell";
import { cn } from "@/lib/utils";

const GROUP_LABELS: Record<string, string> = {
  ai: "AI assistants",
  research: "Research",
  storage: "Cloud storage",
  practice: "Practice suite",
};

/** Summary strip labels (same groups, clearer “what’s live” wording). */
const ACTIVE_GROUP_LABELS: Record<string, string> = {
  ai: "AI Compute",
  research: "Research",
  storage: "Storage",
  practice: "Practice",
};

const ACTIVE_GROUP_ORDER = ["ai", "research", "storage", "practice"] as const;

type ConnectorView = "grid" | "list";

export function ConnectorsSection() {
  const queryClient = useQueryClient();
  const integrations = useQuery({
    queryKey: ["integrations"],
    queryFn: hakiApi.listIntegrations,
    retry: false,
  });
  const omiStatus = useQuery({
    queryKey: ["omi-status"],
    queryFn: hakiApi.omiStatus,
    retry: false,
  });

  const [dialogProvider, setDialogProvider] = useState<Integration | null>(null);
  const [dialogValues, setDialogValues] = useState<Record<string, string>>({});
  const [dialogError, setDialogError] = useState<string | null>(null);
  const [omiDialogOpen, setOmiDialogOpen] = useState(false);
  const [oauthPending, setOauthPending] = useState<string | null>(null);
  const [manualUid, setManualUid] = useState("");
  const [oauthNotice, setOauthNotice] = useState<{ provider: Integration; title: string; message: string } | null>(null);
  const search = useSearch({ strict: false }) as { q?: string; group?: string; status?: string; view?: string };
  const navigate = useNavigate();
  const q = search.q ?? "";
  const groupFilter = search.group ?? "all";
  const statusFilter = search.status ?? "any";
  const view: ConnectorView = search.view === "list" ? "list" : "grid";
  const setFilter = (patch: Record<string, string | undefined>) =>
    void navigate({
      to: "/settings",
      search: (prev: Record<string, unknown>) => ({ ...prev, section: "connectors", ...patch }),
      replace: true,
    } as never);

  const health = useQuery({
    queryKey: ["integrations-health"],
    queryFn: hakiApi.checkAllIntegrations,
    retry: false,
    refetchOnWindowFocus: true,
    staleTime: 60_000,
  });
  const [checkingOne, setCheckingOne] = useState<string | null>(null);
  const [healthOverrides, setHealthOverrides] = useState<Record<string, ConnectorHealth>>({});

  async function checkOne(providerId: string) {
    setCheckingOne(providerId);
    try {
      const result = await hakiApi.checkIntegration(providerId);
      setHealthOverrides((prev) => ({ ...prev, [providerId]: result }));
    } catch (error) {
      toast.error(friendlyErrorMessage(error, "Could not run the check."));
    } finally {
      setCheckingOne(null);
    }
  }

  function healthFor(item: Integration): ConnectorHealth {
    const override = healthOverrides[item.provider_id];
    if (override) return override;
    const fromCheck = health.data?.find((h) => h.provider_id === item.provider_id);
    if (fromCheck) return fromCheck;
    return {
      provider_id: item.provider_id,
      health: item.connected ? (item.health ?? "unchecked") : "not_connected",
      health_error: item.health_error ?? null,
      last_checked_at: item.last_checked_at ?? null,
    };
  }

  const connect = useMutation({
    mutationFn: ({ providerId, credentials }: { providerId: string; credentials: Record<string, string> }) =>
      hakiApi.connectIntegration(providerId, credentials),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["integrations"] });
      void queryClient.invalidateQueries({ queryKey: ["models"] });
      void queryClient.invalidateQueries({ queryKey: ["omi-status"] });
      void queryClient.invalidateQueries({ queryKey: ["health"] });
      setDialogProvider(null);
      setOmiDialogOpen(false);
      setDialogValues({});
      setManualUid("");
      setDialogError(null);
      void queryClient.invalidateQueries({ queryKey: ["integrations-health"] });
      setHealthOverrides({});
      toast.success("Connector linked");
    },
    onError: (error: Error) => {
      setDialogError(friendlyErrorMessage(error, "Could not verify that connector. Check the key and try again."));
    },
  });

  const disconnect = useMutation({
    mutationFn: (providerId: string) => hakiApi.disconnectIntegration(providerId),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["integrations"] });
      void queryClient.invalidateQueries({ queryKey: ["models"] });
      void queryClient.invalidateQueries({ queryKey: ["omi-status"] });
      void queryClient.invalidateQueries({ queryKey: ["health"] });
      toast.success("Connector disconnected");
    },
  });

  const needsAttention = (h: ConnectorHealthState) => h === "expired" || h === "invalid" || h === "unreachable";
  const filtered = useMemo(() => {
    const term = q.trim().toLowerCase();
    return (integrations.data ?? []).filter((item) => {
      const h = healthFor(item).health;
      if (term && !`${item.name} ${item.what_it_does} ${item.capabilities.join(" ")}`.toLowerCase().includes(term)) return false;
      if (groupFilter === "attention" ? !needsAttention(h) : groupFilter !== "all" && item.group !== groupFilter) return false;
      if (statusFilter !== "any" && h !== statusFilter) return false;
      return true;
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [integrations.data, health.data, healthOverrides, q, groupFilter, statusFilter]);
  const allHealth = (integrations.data ?? []).map((item) => healthFor(item).health);
  const validCount = allHealth.filter((h) => h === "valid").length;
  const attentionCount = allHealth.filter(needsAttention).length;

  const grouped: Record<string, Integration[]> = {};
  for (const item of filtered) {
    const group = item.group;
    if (!grouped[group]) grouped[group] = [];
    grouped[group].push(item);
  }

  const connectedCount = (integrations.data ?? []).filter((item) => item.connected).length;

  const activeByGroup = useMemo(() => {
    const rows: { group: string; label: string; names: string[] }[] = [];
    for (const group of ACTIVE_GROUP_ORDER) {
      const names = (integrations.data ?? [])
        .filter((item) => item.group === group && item.connected)
        .map((item) => item.name);
      if (group === "practice" && omiStatus.data?.linked) {
        names.push("Omi wearable");
      }
      if (names.length) {
        rows.push({ group, label: ACTIVE_GROUP_LABELS[group] ?? GROUP_LABELS[group] ?? group, names });
      }
    }
    return rows;
  }, [integrations.data, omiStatus.data?.linked]);

  async function beginOAuth(provider: Integration, params?: Record<string, string>) {
    setOauthPending(provider.provider_id);
    setDialogProvider(null);
    setDialogValues({});
    try {
      const result = await startIntegrationOAuth(provider.provider_id, params);
      if (result.outcome === "connected") {
        setOauthNotice(null);
        toast.success(`${provider.name} connected`);
        void checkOne(provider.provider_id);
      } else {
        setOauthNotice({
          provider,
          title: result.outcome === "closed" ? `${provider.name} sign-in not finished` : `${provider.name} sign-in failed`,
          message: result.message || `${provider.name} didn't complete the sign-in. Try again.`,
        });
      }
    } catch (error) {
      toast.error(friendlyErrorMessage(error, `Could not open the ${provider.name} sign-in window.`));
    } finally {
      setOauthPending(null);
      void queryClient.invalidateQueries({ queryKey: ["integrations"] });
      void queryClient.invalidateQueries({ queryKey: ["health"] });
    }
  }

  function openConnect(provider: Integration) {
    if (provider.oauth && provider.oauth_configured) {
      // Some sign-ins need a detail first (e.g. the Google Cloud project for Gemini).
      if ((provider.fields ?? []).length > 0) {
        setDialogProvider(provider);
        setDialogValues({});
        setDialogError(null);
        return;
      }
      void beginOAuth(provider);
      return;
    }
    if (provider.provider_id === "omi") {
      setOmiDialogOpen(true);
      setDialogError(null);
      setManualUid("");
      return;
    }
    setDialogProvider(provider);
    setDialogValues({});
    setDialogError(null);
  }

  function submitConnect() {
    if (!dialogProvider) return;
    if (dialogProvider.oauth && dialogProvider.oauth_configured) {
      const required = (dialogProvider.fields ?? [])[0];
      if (required && !(dialogValues[required.id] ?? "").trim()) {
        setDialogError(`${required.label} is needed before signing in.`);
        return;
      }
      void beginOAuth(dialogProvider, dialogValues);
      return;
    }
    connect.mutate({ providerId: dialogProvider.provider_id, credentials: dialogValues });
  }

  function submitManualOmiUid() {
    const uid = manualUid.trim();
    if (!uid) {
      setDialogError("Paste the Omi uid from the Auth URL or Developer tools.");
      return;
    }
    connect.mutate({ providerId: "omi", credentials: { uid } });
  }

  return (
    <div id="connectors">
      <header className="mb-7">
        <div className="flex flex-wrap items-end justify-between gap-3">
          <div className="min-w-0">
            <p className="text-[11px] font-semibold uppercase tracking-[0.18em] text-primary">Connectors</p>
            <h2 className="mt-2 max-w-3xl font-serif text-2xl font-semibold leading-tight sm:text-3xl">
              Link HakiScribe to the tools your practice already uses
            </h2>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant="outline" className="gap-1.5">
              <Plug className="size-3" />
              {connectedCount} connected · {validCount} valid
              {attentionCount > 0 ? ` · ${attentionCount} need attention` : ""}
            </Badge>
            <Button
              type="button"
              size="sm"
              variant="outline"
              onClick={() => {
                setHealthOverrides({});
                void health.refetch();
              }}
              disabled={health.isFetching}
            >
              {health.isFetching ? <Loader2 className="size-3.5 animate-spin" /> : <RefreshCw className="size-3.5" />}
              Check all
            </Button>
          </div>
        </div>
        <p className="mt-3 max-w-2xl text-sm leading-6 text-muted-foreground">
          Connect your own AI keys, cloud storage, Omi wearable and practice suite so drafted documents, research and
          calendar events flow to where your work lives. Credentials are stored on the server — never in the browser.
        </p>
      </header>

      <ActiveConnectorsSummary
        rows={activeByGroup}
        loading={integrations.isLoading}
        onRefresh={() => {
          void integrations.refetch();
          void omiStatus.refetch();
          void health.refetch();
        }}
        refreshing={integrations.isFetching || health.isFetching}
      />

      {integrations.isError ? (
        <div className="mb-6 rounded-lg border border-destructive/30 bg-destructive/5 p-4 sm:p-5">
          <p className="font-medium text-destructive">Connectors could not load</p>
          <p className="mt-1 text-sm leading-6 text-destructive/90">
            {friendlyErrorMessage(
              integrations.error,
              "Connectors are unavailable right now. Confirm the HakiScribe backend is running, then try again.",
            )}
          </p>
          <Button type="button" variant="outline" size="sm" className="mt-4" onClick={() => void integrations.refetch()}>
            <RefreshCw className="size-3.5" />
            Try again
          </Button>
        </div>
      ) : null}

      <div className="mb-6 space-y-3">
        <div className="relative">
          <Search className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" />
          <input
            type="search"
            value={q}
            onChange={(e) => setFilter({ q: e.target.value || undefined })}
            placeholder="Search connectors — Claude, Drive, Groq…"
            aria-label="Search connectors"
            className="w-full rounded-md border border-border bg-background py-2 pl-9 pr-3 text-sm outline-none focus:border-primary"
          />
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {[
            ["all", "All"],
            ["ai", "AI assistants"],
            ["research", "Research"],
            ["storage", "Storage"],
            ["practice", "Practice suite"],
            ["attention", `Needs attention${attentionCount ? ` (${attentionCount})` : ""}`],
          ].map(([value, label]) => (
            <Button
              key={value}
              type="button"
              size="sm"
              variant={groupFilter === value ? "default" : "outline"}
              onClick={() => setFilter({ group: value === "all" ? undefined : value })}
            >
              {label}
            </Button>
          ))}
          <div className="ml-auto flex flex-wrap items-center gap-2">
            <select
              aria-label="Filter by status"
              value={statusFilter}
              onChange={(e) => setFilter({ status: e.target.value === "any" ? undefined : e.target.value })}
              className="rounded-md border border-border bg-background px-2 py-1.5 text-sm outline-none focus:border-primary"
            >
              <option value="any">Any status</option>
              <option value="valid">Valid</option>
              <option value="expired">Expired</option>
              <option value="invalid">Invalid</option>
              <option value="not_connected">Not connected</option>
            </select>
            <ViewToggle view={view} onChange={(next) => setFilter({ view: next === "grid" ? undefined : next })} />
          </div>
        </div>
      </div>

      {oauthNotice ? (
        <div role="alert" className="mb-6 rounded-lg border border-accent/50 bg-accent/15 p-4 sm:p-5">
          <p className="flex items-center gap-2 font-medium text-foreground">
            <AlertTriangle className="size-4 text-accent-foreground" />
            {oauthNotice.title}
          </p>
          <p className="mt-1 text-sm leading-6 text-muted-foreground">{oauthNotice.message}</p>
          <div className="mt-3 flex gap-2">
            <Button type="button" size="sm" onClick={() => openConnect(oauthNotice.provider)}>
              Try again
            </Button>
            <Button type="button" size="sm" variant="ghost" onClick={() => setOauthNotice(null)}>
              Dismiss
            </Button>
          </div>
        </div>
      ) : null}

      {!integrations.isLoading && integrations.data && filtered.length === 0 ? (
        <p className="mb-6 rounded-lg border border-dashed border-border p-6 text-center text-sm text-muted-foreground">
          No connectors match. Clear the search or filters.
        </p>
      ) : null}

      {integrations.isLoading ? (
        <div className="space-y-4">
          {[1, 2, 3].map((i) => (
            <div key={i} className="h-28 animate-pulse rounded-lg border border-border bg-card" />
          ))}
        </div>
      ) : null}

      {Object.entries(grouped).map(([group, providers]) => (
        <section key={group} className="mb-9">
          <SectionHeading eyebrow={GROUP_LABELS[group] ?? group} title={GROUP_LABELS[group] ?? group} />
          <div className={view === "grid" ? "grid items-start gap-4 sm:grid-cols-2" : "flex flex-col gap-3"}>
            {providers.map((provider) =>
              provider.provider_id === "omi" ? (
                <OmiProviderCard
                  key={provider.provider_id}
                  provider={provider}
                  status={omiStatus.data}
                  view={view}
                  health={healthFor(provider)}
                  checking={checkingOne === provider.provider_id || (health.isFetching && provider.connected)}
                  onCheck={() => void checkOne(provider.provider_id)}
                  onOpen={() => openConnect(provider)}
                  onDisconnect={() => disconnect.mutate(provider.provider_id)}
                  isDisconnecting={disconnect.isPending && disconnect.variables === provider.provider_id}
                />
              ) : (
                <ProviderCard
                  key={provider.provider_id}
                  provider={provider}
                  health={healthFor(provider)}
                  view={view}
                  checking={checkingOne === provider.provider_id || (health.isFetching && provider.connected)}
                  onCheck={() => void checkOne(provider.provider_id)}
                  onConnect={() => openConnect(provider)}
                  onDisconnect={() => disconnect.mutate(provider.provider_id)}
                  isConnecting={oauthPending === provider.provider_id}
                  isDisconnecting={disconnect.isPending && disconnect.variables === provider.provider_id}
                />
              ),
            )}
          </div>
        </section>
      ))}

      <section className="mb-2 rounded-lg border border-border/70 bg-muted/30 p-4 sm:p-5">
        <div className="flex items-start gap-3">
          <LockKeyhole className="mt-0.5 size-4 shrink-0 text-primary" />
          <div className="min-w-0 text-xs leading-5 text-muted-foreground">
            <p className="font-medium text-foreground">How connectors reach the transcript</p>
            <p className="mt-1">
              AI providers extend the "Ask an AI model" task — they receive the assembled prompt and the verified,
              non-redacted transcript slice, never a session ID or direct database access. Intron Sahara transcribes
              full recordings on Stop for multilingual sessions (legal court-hearing mode). Storage providers receive the
              already-generated document text, not the raw record. Omi posts transcripts to the webhook after Miniapp
              auth links your uid. All calls run server-side; the browser only shows progress and results.
            </p>
          </div>
        </div>
      </section>

      <Dialog open={dialogProvider !== null} onOpenChange={(open) => !open && setDialogProvider(null)}>
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle className="font-serif">Connect {dialogProvider?.name}</DialogTitle>
            <DialogDescription>{dialogProvider?.what_it_does}</DialogDescription>
          </DialogHeader>
          {dialogProvider?.fields.map((field: IntegrationField) => (
            <div key={field.id} className="grid gap-1.5">
              <label htmlFor={`connector-field-${field.id}`} className="text-sm font-medium">
                {field.label}
              </label>
              <input
                id={`connector-field-${field.id}`}
                aria-describedby={field.help ? `connector-help-${field.id}` : undefined}
                type={field.type}
                placeholder={field.placeholder}
                value={dialogValues[field.id] ?? ""}
                onChange={(e) => setDialogValues((prev) => ({ ...prev, [field.id]: e.target.value }))}
                className="rounded-md border border-border bg-background px-3 py-2 text-sm outline-none focus:border-primary"
                autoComplete="off"
              />
              <p id={`connector-help-${field.id}`} className="text-xs text-muted-foreground">
                {field.help}
              </p>
            </div>
          ))}
          {dialogError ? (
            <p className="rounded-md border border-destructive/30 bg-destructive/5 p-3 text-sm text-destructive">{dialogError}</p>
          ) : null}
          <DialogFooter>
            <Button variant="ghost" onClick={() => setDialogProvider(null)}>
              Cancel
            </Button>
            <Button onClick={submitConnect} disabled={connect.isPending}>
              {connect.isPending ? (
                <>
                  <Loader2 className="mr-2 size-4 animate-spin" /> Verifying…
                </>
              ) : (
                "Connect"
              )}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <OmiSetupDialog
        open={omiDialogOpen}
        status={omiStatus.data}
        manualUid={manualUid}
        onManualUid={setManualUid}
        error={dialogError}
        connecting={connect.isPending}
        onClose={() => setOmiDialogOpen(false)}
        onLinkManual={submitManualOmiUid}
      />
    </div>
  );
}

function copyText(label: string, value: string) {
  void navigator.clipboard.writeText(value);
  toast.success(`${label} copied`);
}

function OmiSetupDialog({
  open,
  status,
  manualUid,
  onManualUid,
  error,
  connecting,
  onClose,
  onLinkManual,
}: {
  open: boolean;
  status?: OmiStatus | undefined;
  manualUid: string;
  onManualUid: (value: string) => void;
  error: string | null;
  connecting: boolean;
  onClose: () => void;
  onLinkManual: () => void;
}) {
  const urls = status
    ? {
        webhookUrl: status.webhook_url,
        authUrl: status.auth_url,
        setupCompletedUrl: status.setup_completed_url,
      }
    : omiMiniappUrls();

  return (
    <Dialog open={open} onOpenChange={(next) => !next && onClose()}>
      <DialogContent className="max-w-lg">
        <DialogHeader>
          <DialogTitle className="font-serif">Connect Omi wearable</DialogTitle>
          <DialogDescription>
            Install a private HakiScribe integration app in Omi. Auth links your uid once — no per-session webhook paste.
          </DialogDescription>
        </DialogHeader>
        <ol className="list-decimal space-y-2 pl-5 text-sm leading-6 text-muted-foreground">
          <li>In Omi: Explore → Create an App → External integration.</li>
          <li>Paste the webhook URL. Prefer Real-time transcript; point Memory creation at the same URL when allowed.</li>
          <li>Set Auth URL and Setup completed URL below.</li>
          <li>Install the app and open Auth — HakiScribe will mark Omi connected.</li>
        </ol>
        <div className="space-y-3">
          <UrlRow label="Webhook URL" value={urls.webhookUrl} />
          <UrlRow label="Auth URL" value={urls.authUrl} openable />
          <UrlRow label="Setup completed URL" value={urls.setupCompletedUrl} />
        </div>
        <div className="rounded-lg border border-border bg-muted/30 p-3">
          <p className="text-xs font-semibold uppercase tracking-[0.12em] text-muted-foreground">Local / dev link</p>
          <p className="mt-1 text-xs text-muted-foreground">Paste an Omi uid to link without the mobile Auth flow.</p>
          <input
            className="mt-2 w-full rounded-md border border-border bg-background px-3 py-2 text-sm outline-none focus:border-primary"
            placeholder="omi-user-…"
            value={manualUid}
            onChange={(e) => onManualUid(e.target.value)}
            autoComplete="off"
          />
          <Button className="mt-2" size="sm" onClick={onLinkManual} disabled={connecting}>
            {connecting ? <Loader2 className="mr-2 size-3.5 animate-spin" /> : <Link2 className="mr-2 size-3.5" />}
            Link uid
          </Button>
        </div>
        <OmiApiKeySection connected={Boolean(status?.api_key_connected)} />
        {error ? (
          <p className="rounded-md border border-destructive/30 bg-destructive/5 p-3 text-sm text-destructive">{error}</p>
        ) : null}
        <DialogFooter>
          <Button variant="ghost" onClick={onClose}>
            Close
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function OmiApiKeySection({ connected }: { connected: boolean }) {
  const queryClient = useQueryClient();
  const [key, setKey] = useState("");
  const save = useMutation({
    mutationFn: async () => {
      await hakiApi.connectIntegration("omi", { api_key: key.trim() });
      return hakiApi.checkIntegration("omi");
    },
    onSuccess: (result) => {
      setKey("");
      void queryClient.invalidateQueries({ queryKey: ["omi-status"] });
      void queryClient.invalidateQueries({ queryKey: ["integrations"] });
      void queryClient.invalidateQueries({ queryKey: ["integrations-health"] });
      if (result.health !== "valid") toast.error(result.health_error || "Omi did not accept that key.");
      else toast.success("Omi developer key saved and verified");
    },
    onError: (error) => toast.error(friendlyErrorMessage(error)),
  });
  return (
    <div className="rounded-lg border border-border bg-muted/30 p-3">
      <p className="text-xs font-semibold uppercase tracking-[0.12em] text-muted-foreground">Omi developer API key</p>
      <p className="mt-1 text-xs text-muted-foreground">
        {connected
          ? "A key is saved. Paste a new one to replace it."
          : "Omi app → Settings → Developer → Create key. Lets HakiScribe import your finished conversations."}
      </p>
      <input
        type="password"
        className="mt-2 w-full rounded-md border border-border bg-background px-3 py-2 text-sm outline-none focus:border-primary"
        placeholder="omi_dev_…"
        value={key}
        onChange={(e) => setKey(e.target.value)}
        autoComplete="off"
        aria-label="Omi developer API key"
      />
      <Button className="mt-2" size="sm" onClick={() => save.mutate()} disabled={!key.trim() || save.isPending}>
        {save.isPending ? <Loader2 className="mr-2 size-3.5 animate-spin" /> : null}
        Save and verify key
      </Button>
    </div>
  );
}

function UrlRow({ label, value, openable }: { label: string; value: string; openable?: boolean }) {
  return (
    <div className="rounded-md border border-border bg-background p-3">
      <p className="text-[11px] font-semibold uppercase tracking-[0.12em] text-muted-foreground">{label}</p>
      <p className="mt-1 break-all font-mono text-[11px] text-foreground">{value}</p>
      <div className="mt-2 flex flex-wrap gap-2">
        <Button type="button" size="sm" variant="outline" onClick={() => copyText(label, value)}>
          <Copy className="mr-1.5 size-3.5" />
          Copy
        </Button>
        {openable ? (
          <Button type="button" size="sm" variant="outline" asChild>
            <a href={value} target="_blank" rel="noreferrer">
              <ExternalLink className="mr-1.5 size-3.5" />
              Open
            </a>
          </Button>
        ) : null}
      </div>
    </div>
  );
}

function OmiProviderCard({
  provider,
  status,
  health,
  checking,
  onCheck,
  onOpen,
  onDisconnect,
  isDisconnecting,
  view,
}: {
  provider: Integration;
  status?: OmiStatus | undefined;
  health: ConnectorHealth;
  checking: boolean;
  onCheck: () => void;
  onOpen: () => void;
  onDisconnect: () => void;
  isDisconnecting: boolean;
  view: ConnectorView;
}) {
  const linked = provider.connected || Boolean(status?.connected ?? status?.linked);
  const masked = status?.masked_uid || provider.masked_creds?.['uid'];
  const [open, setOpen] = useState(false);
  const toggleId = `connector-${provider.provider_id}`;
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const importer = useMutation({
    mutationFn: () => hakiApi.omiImport(10),
    onSuccess: (result) => {
      void queryClient.invalidateQueries({ queryKey: ["sessions"] });
      toast.success(
        result.imported
          ? `Imported ${result.imported} Omi conversation${result.imported === 1 ? "" : "s"}`
          : "No new Omi conversations to import",
      );
      if (result.session_ids[0]) void navigate({ to: "/sessions/$sessionId", params: { sessionId: result.session_ids[0] }, search: { fresh: false } });
    },
    onError: (error) => toast.error(friendlyErrorMessage(error)),
  });

  const badge = (
    <HealthBadge health={linked && health.health === "not_connected" ? "unchecked" : health.health} checking={checking} />
  );
  const shortStatus = linked
    ? status?.app_linked
      ? "Omi app linked — transcripts arrive live."
      : "Developer key only — live transcription needs the Omi app link."
    : "Install the Miniapp once, then speak — sessions appear on the desk.";
  const actions = (
    <>
      <Button size="sm" variant={linked ? "outline" : "default"} onClick={onOpen}>
        <Link2 className="mr-2 size-3.5" />
        {linked ? "Setup" : "Connect"}
      </Button>
      <Button asChild size="sm" variant="ghost">
        <Link to="/omi">Setup guide</Link>
      </Button>
      {linked ? (
        <Button variant="outline" size="sm" onClick={onCheck} disabled={checking}>
          Check again
        </Button>
      ) : null}
      {status?.api_key_connected ? (
        <Button variant="outline" size="sm" onClick={() => importer.mutate()} disabled={importer.isPending}>
          {importer.isPending ? <Loader2 className="mr-2 size-3.5 animate-spin" /> : null}
          Import from Omi
        </Button>
      ) : null}
      {linked ? (
        <Button variant="outline" size="sm" onClick={onDisconnect} disabled={isDisconnecting}>
          {isDisconnecting ? <Loader2 className="mr-2 size-3.5 animate-spin" /> : <Unplug className="mr-2 size-3.5" />}
          Disconnect
        </Button>
      ) : null}
    </>
  );

  return (
    <div className="flex flex-col rounded-lg border border-border bg-card p-4 sm:p-5">
      {view === "list" ? (
        <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between sm:gap-6">
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-2 font-serif text-sm font-semibold sm:text-base">
              <Headphones className="size-4 shrink-0 text-primary" />
              <span className="min-w-0 truncate">{provider.name}</span>
              {badge}
            </div>
            <p className="mt-1 line-clamp-2 text-xs text-muted-foreground sm:line-clamp-1">{provider.what_it_does}</p>
            <p className="mt-1 line-clamp-2 text-[11px] text-muted-foreground sm:line-clamp-1">{shortStatus}</p>
          </div>
          <div className="flex shrink-0 flex-wrap gap-2 sm:justify-end">{actions}</div>
        </div>
      ) : (
        <>
          <div className="flex min-w-0 items-start justify-between gap-3">
            <div className="min-w-0">
              <p className="flex items-center gap-2 font-serif text-base font-semibold">
                <Headphones className="size-4 shrink-0 text-primary" />
                {provider.name}
              </p>
              <p className="mt-1 line-clamp-2 text-xs text-muted-foreground">{provider.what_it_does}</p>
              <p className="mt-2 text-[11px] leading-5 text-muted-foreground">{shortStatus}</p>
            </div>
            {badge}
          </div>
          <div className="mt-auto flex flex-wrap gap-2 pt-4">{actions}</div>
        </>
      )}

      {provider.connected && health.last_checked_at ? (
        <p className="mt-2 text-[11px] text-muted-foreground">
          Last checked{" "}
          {new Date(
            health.last_checked_at.endsWith("Z") ? health.last_checked_at : `${health.last_checked_at}Z`,
          ).toLocaleTimeString("en-KE", { hour: "2-digit", minute: "2-digit" })}
        </p>
      ) : null}

      <Details open={open} id={toggleId}>
        <p className="text-[11px] leading-5 text-muted-foreground">{provider.what_it_does}</p>
        {provider.capabilities.length > 0 ? (
          <div className="flex flex-wrap gap-1.5">
            {provider.capabilities.map((cap) => (
              <span key={cap} className="rounded-md border border-border/70 bg-muted/40 px-2 py-1 text-[11px] text-muted-foreground">
                {cap}
              </span>
            ))}
          </div>
        ) : null}
        {linked && masked ? (
          <p className="text-[11px] text-muted-foreground">
            Linked to Omi uid <span className="font-mono">{masked}</span>.
          </p>
        ) : null}
        {status?.last_activity_at ? (
          <p className="text-[11px] text-muted-foreground">
            Last Omi activity{" "}
            {new Date(status.last_activity_at).toLocaleString("en-KE", {
              day: "numeric",
              month: "short",
              hour: "2-digit",
              minute: "2-digit",
            })}
            .
          </p>
        ) : null}
        <p className="text-[11px] leading-5 text-muted-foreground">
          {status?.api_key_connected
            ? "A developer key is saved, so finished Omi conversations can be imported. The Omi app link is what streams live transcripts."
            : "Add a developer key on the Omi setup screen to import finished conversations; the app link streams live transcripts."}
        </p>
      </Details>

      <ShowMoreToggle open={open} onToggle={() => setOpen((prev) => !prev)} id={toggleId} name={provider.name} />
    </div>
  );
}

const HEALTH_STYLE: Record<ConnectorHealthState, { label: string; className: string }> = {
  valid: { label: "Valid", className: "border-success-foreground/20 bg-success/10 text-success-foreground" },
  expired: { label: "Expired", className: "border-accent/50 bg-accent/15 text-accent-foreground" },
  invalid: { label: "Invalid", className: "border-destructive/30 bg-destructive/10 text-destructive" },
  unreachable: { label: "Unreachable", className: "border-accent/50 bg-accent/15 text-accent-foreground" },
  unchecked: { label: "Connected · not checked", className: "border-border bg-muted/40 text-muted-foreground" },
  not_connected: { label: "Not connected", className: "" },
};

function HealthBadge({ health, checking }: { health: ConnectorHealthState; checking: boolean }) {
  if (checking) {
    return (
      <Badge variant="outline" className="shrink-0 gap-1">
        <Loader2 className="size-3 animate-spin" />
        Checking…
      </Badge>
    );
  }
  if (health === "not_connected") {
    return (
      <Badge variant="secondary" className="shrink-0">
        Not connected
      </Badge>
    );
  }
  const style = HEALTH_STYLE[health];
  const Icon = health === "valid" ? CheckCircle2 : health === "invalid" ? XCircle : AlertTriangle;
  return (
    <Badge variant="outline" className={`shrink-0 gap-1 ${style.className}`}>
      <Icon className="size-3" />
      {style.label}
    </Badge>
  );
}

function ViewToggle({ view, onChange }: { view: ConnectorView; onChange: (view: ConnectorView) => void }) {
  const items: [ConnectorView, string, typeof LayoutGrid][] = [
    ["grid", "Grid view", LayoutGrid],
    ["list", "List view", List],
  ];
  return (
    <div
      role="group"
      aria-label="Connector layout"
      className="flex shrink-0 items-center gap-1 rounded-md border border-border bg-background p-0.5"
    >
      {items.map(([value, label, Icon]) => (
        <Button
          key={value}
          type="button"
          size="icon"
          variant={view === value ? "secondary" : "ghost"}
          aria-pressed={view === value}
          title={label}
          onClick={() => onChange(value)}
          className="size-7"
        >
          <Icon className="size-3.5" />
          <span className="sr-only">{label}</span>
        </Button>
      ))}
    </div>
  );
}

/** Secondary connector information, collapsed to zero height until opened. */
function Details({ open, id, children }: { open: boolean; id: string; children: ReactNode }) {
  return (
    <div
      id={`${id}-details`}
      aria-hidden={!open}
      className={cn(
        "grid transition-[grid-template-rows] duration-200 ease-out motion-reduce:transition-none",
        open ? "grid-rows-[1fr]" : "grid-rows-[0fr]",
      )}
    >
      <div className="min-h-0 overflow-hidden">
        <div className="mt-3 space-y-2.5 border-t border-border/60 pt-3">{children}</div>
      </div>
    </div>
  );
}

function ShowMoreToggle({
  open,
  onToggle,
  id,
  name,
}: {
  open: boolean;
  onToggle: () => void;
  id: string;
  name: string;
}) {
  return (
    <Button
      type="button"
      variant="ghost"
      size="sm"
      id={id}
      aria-expanded={open}
      aria-controls={`${id}-details`}
      aria-label={`${open ? "Show less about" : "Show more about"} ${name}`}
      onClick={onToggle}
      className="-ml-1.5 justify-between gap-2 px-1.5 font-normal text-muted-foreground hover:text-foreground"
    >
      {open ? "Show less" : "Show more"}
      <ChevronDown
        className={cn("transition-transform duration-200 motion-reduce:transition-none", open && "rotate-180")}
      />
    </Button>
  );
}

function ProviderCard({
  provider,
  health,
  checking,
  onCheck,
  onConnect,
  onDisconnect,
  isConnecting,
  isDisconnecting,
  view,
}: {
  provider: Integration;
  health: ConnectorHealth;
  checking: boolean;
  onCheck: () => void;
  onConnect: () => void;
  onDisconnect: () => void;
  isConnecting: boolean;
  isDisconnecting: boolean;
  view: ConnectorView;
}) {
  const isAmbiguous = provider.provider_id === "ambiguous";
  const [open, setOpen] = useState(false);
  const toggleId = `connector-${provider.provider_id}`;
  const signInLabel = provider.oauth
    ? provider.provider_id === "dropbox"
      ? "Sign in with Dropbox"
      : provider.provider_id === "onedrive"
        ? "Sign in with Microsoft"
        : "Sign in with Google"
    : "Connect";
  const needsSetup = Boolean(provider.oauth) && !provider.oauth_configured;

  const badge = <HealthBadge health={provider.connected ? health.health : "not_connected"} checking={checking} />;
  const workspaceTag =
    provider.connected && provider.source === "workspace" ? (
      <span className="text-[10px] uppercase tracking-[0.12em] text-muted-foreground">Workspace key</span>
    ) : null;
  const accountLine =
    provider.connected && provider.account ? (
      <p className="mt-2 flex items-center gap-1.5 text-[11px] text-muted-foreground">
        <ShieldCheck className="size-3 shrink-0 text-primary" />
        <span className="min-w-0 truncate">Signed in as {provider.account}</span>
      </p>
    ) : null;
  const errorLine =
    provider.connected && health.health_error && !checking ? (
      <p className="mt-3 line-clamp-2 rounded-md border border-border bg-muted/30 p-2 text-[11px] leading-5 text-foreground">
        {health.health_error}
      </p>
    ) : null;
  const actions = (
    <>
      {provider.connected && provider.source === "workspace" ? (
        <>
          <Button size="sm" variant="outline" onClick={onCheck} disabled={checking}>
            <RefreshCw className="mr-2 size-3.5" />
            Check again
          </Button>
          <Button size="sm" variant="outline" onClick={onConnect}>
            <Link2 className="mr-2 size-3.5" />
            Replace key
          </Button>
        </>
      ) : provider.connected ? (
        <>
          <Button size="sm" variant="outline" onClick={onCheck} disabled={checking}>
            <RefreshCw className="mr-2 size-3.5" />
            Check again
          </Button>
          {provider.oauth && provider.oauth_configured ? (
            <Button
              size="sm"
              variant={health.health === "expired" ? "default" : "outline"}
              onClick={onConnect}
              disabled={isConnecting}
            >
              {isConnecting ? <Loader2 className="mr-2 size-3.5 animate-spin" /> : <RefreshCw className="mr-2 size-3.5" />}
              {health.health === "expired" ? "Sign in again" : "Reconnect"}
            </Button>
          ) : health.health === "invalid" ? (
            <Button size="sm" onClick={onConnect}>
              <Link2 className="mr-2 size-3.5" />
              Replace key
            </Button>
          ) : null}
          <Button variant="outline" size="sm" onClick={onDisconnect} disabled={isDisconnecting}>
            {isDisconnecting ? <Loader2 className="mr-2 size-3.5 animate-spin" /> : <Unplug className="mr-2 size-3.5" />}
            Disconnect
          </Button>
        </>
      ) : (
        <Button size="sm" onClick={onConnect} disabled={isConnecting}>
          {isConnecting ? <Loader2 className="mr-2 size-3.5 animate-spin" /> : <Link2 className="mr-2 size-3.5" />}
          {signInLabel}
        </Button>
      )}
    </>
  );

  return (
    <div className="flex flex-col rounded-lg border border-border bg-card p-4 sm:p-5">
      {view === "list" ? (
        <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between sm:gap-6">
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-2 font-serif text-sm font-semibold sm:text-base">
              <span className="min-w-0 truncate">{provider.name}</span>
              {badge}
            </div>
            <p className="mt-1 line-clamp-2 text-xs text-muted-foreground sm:line-clamp-1">{provider.what_it_does}</p>
            {workspaceTag ? <p className="mt-1">{workspaceTag}</p> : null}
            {accountLine}
            {errorLine}
          </div>
          <div className="flex shrink-0 flex-wrap gap-2 sm:justify-end">{actions}</div>
        </div>
      ) : (
        <>
          <div className="flex min-w-0 items-start justify-between gap-3">
            <div className="min-w-0">
              <p className="flex items-center gap-2 font-serif text-base font-semibold">{provider.name}</p>
              <p className="mt-1 line-clamp-2 text-xs text-muted-foreground">{provider.what_it_does}</p>
            </div>
            <div className="flex shrink-0 flex-col items-end gap-1">
              {badge}
              {workspaceTag}
            </div>
          </div>
          {accountLine}
          {errorLine}
          <div className="mt-auto flex flex-wrap gap-2 pt-4">{actions}</div>
        </>
      )}

      <Details open={open} id={toggleId}>
        <p className="text-[11px] leading-5 text-muted-foreground">{provider.what_it_does}</p>
        {provider.capabilities.length > 0 ? (
          <div className="flex flex-wrap gap-1.5">
            {provider.capabilities.map((cap) => (
              <span key={cap} className="rounded-md border border-border/70 bg-muted/40 px-2 py-1 text-[11px] text-muted-foreground">
                {cap}
              </span>
            ))}
          </div>
        ) : null}
        {provider.connected && provider.source === "workspace" ? (
          <p className="text-[11px] leading-5 text-muted-foreground">
            {isAmbiguous
              ? "Using the workspace Ambiguous AI key from server config. Generated documents, dates, matters, contacts, and review pings can be mirrored to your workspace."
              : provider.group === "ai"
                ? `Using the workspace ${provider.name} key from server config. Ask routes through this connector.`
                : `Using the workspace ${provider.name} key from server config.`}
          </p>
        ) : null}
        {isAmbiguous ? (
          <p className="text-[11px] leading-5 text-muted-foreground">
            HakiScribe sends only generated, reviewed artifacts to Ambiguous — never the raw transcript. Documents go to
            Docs, dates to Calendar, matters and contacts to CRM, and completion notices to Chat when a channel is
            configured.
          </p>
        ) : null}
        {needsSetup ? (
          <p className="text-[11px] leading-5 text-muted-foreground">
            Sign-in is not switched on for this service yet. Add the app credentials on the server, using the redirect
            address <span className="break-all font-mono">{provider.oauth_setup?.redirect_uri}</span>. You can still
            paste a token manually.
          </p>
        ) : null}
        {provider.connected && provider.connected_at ? (
          <p className="text-[11px] text-muted-foreground">
            Connected{" "}
            {new Date(provider.connected_at).toLocaleDateString("en-KE", {
              day: "numeric",
              month: "short",
              year: "numeric",
            })}
          </p>
        ) : null}
      </Details>

      <ShowMoreToggle open={open} onToggle={() => setOpen((prev) => !prev)} id={toggleId} name={provider.name} />
    </div>
  );
}

function ActiveConnectorsSummary({
  rows,
  loading,
  refreshing,
  onRefresh,
}: {
  rows: { group: string; label: string; names: string[] }[];
  loading: boolean;
  refreshing: boolean;
  onRefresh: () => void;
}) {
  return (
    <section
      aria-labelledby="active-connectors-heading"
      className="mb-7 rounded-xl border border-border bg-secondary/20 p-4 sm:p-5"
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <p className="text-[11px] font-semibold uppercase tracking-[0.18em] text-primary">Active now</p>
          <h3 id="active-connectors-heading" className="mt-1 font-serif text-xl font-semibold">
            Connected tools by section
          </h3>
          <p className="mt-1 text-sm text-muted-foreground">
            What is live for AI compute, research, storage and practice — connect more cards below.
          </p>
        </div>
        <Button type="button" size="sm" variant="outline" onClick={onRefresh} disabled={refreshing}>
          {refreshing ? <Loader2 className="size-3.5 animate-spin" /> : <RefreshCw className="size-3.5" />}
          Refresh
        </Button>
      </div>
      {loading ? (
        <p className="mt-3 text-sm text-muted-foreground">Loading connectors…</p>
      ) : rows.length === 0 ? (
        <p className="mt-3 text-sm text-muted-foreground">
          Nothing connected yet. Open a card below to link AI, research, storage or practice tools.
        </p>
      ) : (
        <dl className="mt-4 grid gap-3 text-sm sm:grid-cols-2 lg:grid-cols-4">
          {rows.map((row) => (
            <div key={row.group}>
              <dt className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">{row.label}</dt>
              <dd className="mt-1 font-medium leading-6">{row.names.join(" · ")}</dd>
            </div>
          ))}
        </dl>
      )}
    </section>
  );
}
