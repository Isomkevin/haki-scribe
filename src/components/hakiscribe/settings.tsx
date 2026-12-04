import { useEffect, useState, type ComponentType, type ReactNode } from "react";
import { Link } from "@tanstack/react-router";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowRight,
  BriefcaseBusiness,
  ChartNoAxesCombined,
  Cpu,
  History,
  Info,
  KeyRound,
  LockKeyhole,
  Plug,
  Server,
  ShieldCheck,
  UserRound,
} from "lucide-react";
import { toast } from "sonner";
import { useAuth } from "@/lib/auth";
import { useDemoMode } from "@/hooks/use-demo-mode";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { cn } from "@/lib/utils";
import {
  apiBaseUrl,
  friendlyErrorMessage,
  hakiApi,
  hasApiConfiguration,
  productionAuthApi,
  productionAuthEnabled,
  productionTenancyApi,
  type AiOperatingMode,
  type DiagnosticsResult,
  type Integration,
  type LlmUsageSummary,
  type UsageMetric,
  type Session,
  type SessionSource,
} from "@/lib/hakiscribe";
import { loadProductionTenancy, saveProductionTenancy } from "@/lib/production-tenancy";
import {
  LANGUAGE_OPTIONS,
  PRACTICE_ROLES,
  defaultWorkspaceSettings,
  loadWorkspaceSettings,
  saveWorkspaceSettings,
  type SettingsSection,
  type WorkspaceProfile,
  type WorkspaceSettings,
} from "@/lib/workspace-settings";
import { filterDemoSessions } from "@/lib/demo-mode";
import { ConnectorsSection } from "./connectors";
import { InstallAppButton } from "./pwa-register";
import { PageShell, SourceIcon, StatusBadge, WorkspaceFooter } from "./shell";
import { TrustLine } from "./brand";
import {
  RECORDING_PRESET_IDS,
  RECORDING_PRESETS,
  ROOM_MODE_IDS,
  ROOM_MODES,
  type RecordingPreset,
  type RoomMode,
} from "@/lib/capture/presets";

const NAV: { id: SettingsSection; label: string; icon: ComponentType<{ className?: string }> }[] = [
  { id: "profile", label: "Profile", icon: UserRound },
  { id: "workspace", label: "Workspace", icon: BriefcaseBusiness },
  { id: "usage", label: "AI usage", icon: ChartNoAxesCombined },
  { id: "security", label: "Security", icon: ShieldCheck },
  { id: "connectors", label: "Connectors", icon: Plug },
  { id: "ai", label: "AI mode", icon: Cpu },
  { id: "backend", label: "Backend", icon: Server },
  { id: "about", label: "About", icon: Info },
];

export function SettingsPage({ section }: { section: SettingsSection }) {
  return (
    <PageShell back>
      <main className="mx-auto max-w-5xl px-4 py-6 sm:px-6 sm:py-10">
        <header className="mb-7 border-b border-border pb-7 sm:mb-8 sm:pb-8">
          <p className="text-[11px] font-semibold uppercase tracking-[0.18em] text-primary">Settings</p>
          <h1 className="mt-2 max-w-3xl font-serif text-3xl font-semibold leading-tight sm:text-4xl">
            Workspace settings
          </h1>
          <p className="mt-3 max-w-2xl text-sm leading-6 text-muted-foreground">
            Profile, security, and the connectors your practice uses. Client sessions stay in the private workspace.
          </p>
          <TrustLine className="mt-4" />
        </header>

        <div className="grid gap-8 lg:grid-cols-[13.5rem_minmax(0,1fr)] lg:items-start lg:gap-10">
          <nav aria-label="Settings sections" className="flex gap-2 overflow-x-auto lg:sticky lg:top-24 lg:block lg:overflow-visible">
            <p className="mb-2 hidden text-[11px] font-semibold uppercase tracking-[0.14em] text-muted-foreground lg:block">
              This workspace
            </p>
            {NAV.map(({ id, label, icon: Icon }) => (
              <Link
                key={id}
                to="/settings"
                search={{ section: id }}
                className={cn(
                  "inline-flex shrink-0 items-center gap-2 rounded-md border px-3 py-2 text-sm font-medium lg:mb-1 lg:flex lg:w-full",
                  section === id
                    ? "border-primary/20 bg-secondary text-secondary-foreground"
                    : "border-transparent text-muted-foreground hover:bg-muted hover:text-foreground",
                )}
              >
                <Icon className="size-4 text-primary" />
                {label}
              </Link>
            ))}
          </nav>

          {section === "profile" && <ProfileSection />}
          {section === "workspace" && <WorkspaceSection />}
          {section === "usage" && <UsageSection />}
          {section === "security" && <SecuritySection />}
          {section === "connectors" && <ConnectorsSection />}
          {section === "ai" && <AiModeSection />}
          {section === "backend" && <BackendSection />}
          {section === "about" && <AboutSection />}
        </div>
      </main>
      <WorkspaceFooter />
    </PageShell>
  );
}

function UsageSection() {
  const usage = useQuery({ queryKey: ["llm-usage"], queryFn: hakiApi.usage, enabled: hasApiConfiguration, retry: false });
  const data: LlmUsageSummary | undefined = usage.data;
  const number = new Intl.NumberFormat();
  const summary = data?.summary ?? data;
  const taskRows = sortUsage(data?.breakdowns?.task ?? data?.by_task ?? {});
  const modelRows = sortUsage(data?.breakdowns?.model ?? {});
  const providerRows = sortUsage(data?.breakdowns?.provider ?? {});
  const timeline = data?.timeline ?? [];
  const inputShare = summary?.total_tokens ? Math.round((summary.prompt_tokens / summary.total_tokens) * 100) : 0;
  return (
    <section>
      <SectionIntro eyebrow="AI usage" title="Token use and model routing" copy="A unified view of imported OpenRouter history and new HakiScribe requests. Future usage metrics extend the same summary, breakdown, timeline, and data-quality structure." />
      {usage.isLoading ? <p className="text-sm text-muted-foreground">Loading usage…</p> : null}
      {usage.isError ? <p className="text-sm text-muted-foreground">Usage data is unavailable until the backend is reachable.</p> : null}
      {data && summary ? <>
        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-5">
          <UsageCard label="Requests" value={number.format(summary.requests)} detail="Model calls recorded" />
          <UsageCard label="Total tokens" value={number.format(summary.total_tokens)} detail="Input + output" />
          <UsageCard label="Input tokens" value={number.format(summary.prompt_tokens)} detail={`${inputShare}% of total`} />
          <UsageCard label="Output tokens" value={number.format(summary.completion_tokens)} detail={`${100 - inputShare}% of total`} />
          <UsageCard label="Recorded cost" value={summary.cost_usd ? `$${summary.cost_usd.toFixed(2)}` : "Not reported"} detail="Provider-reported cost" />
        </div>

        <div className="mt-6 grid gap-5 lg:grid-cols-[1.45fr_1fr]">
          <UsagePanel title="Token composition" subtitle="Where model context is being consumed">
            <div className="flex items-end justify-between gap-4"><div><p className="text-3xl font-semibold">{inputShare}%</p><p className="mt-1 text-sm text-muted-foreground">input context</p></div><p className="text-right text-sm text-muted-foreground">{number.format(summary.completion_tokens)} output tokens</p></div>
            <div className="mt-5 h-3 overflow-hidden rounded-full bg-muted"><div className="h-full rounded-full bg-primary" style={{ width: `${inputShare}%` }} /></div>
            <div className="mt-3 flex justify-between text-xs text-muted-foreground"><span>Input {number.format(summary.prompt_tokens)}</span><span>Output {number.format(summary.completion_tokens)}</span></div>
          </UsagePanel>
          <UsagePanel title="Data quality" subtitle={data.window}>
            <UsageLine label="Imported history" value={number.format(data.data_quality?.historical_requests ?? data.historical_requests)} />
            <UsageLine label="Live this process" value={number.format(data.data_quality?.live_requests ?? 0)} />
            <UsageLine label="Estimated requests" value={number.format(data.data_quality?.estimated_requests ?? data.estimated_requests)} />
            <p className="mt-4 text-xs leading-5 text-muted-foreground">Exact token counts and cost appear when the provider returns usage. Imported CSV totals are retained as a separate baseline.</p>
          </UsagePanel>
        </div>

        <div className="mt-5 grid gap-5 lg:grid-cols-[1.45fr_1fr]">
          <UsageBreakdown title="Usage by task" subtitle="Which product workflow consumed model capacity" rows={taskRows} formatter={number} />
          <UsageBreakdown title="Model routing" subtitle="Actual returned model where available" rows={modelRows} formatter={number} compact />
        </div>

        <div className="mt-5 grid gap-5 lg:grid-cols-[1.45fr_1fr]">
          <UsagePanel title="Usage over time" subtitle="Daily totals; expands automatically as more days are recorded">
            {timeline.length ? <div className="mt-5 flex h-36 items-end gap-3">{timeline.map((item) => <TimelineBar key={item.date} item={item} max={Math.max(...timeline.map((row) => row.total_tokens), 1)} formatter={number} />)}</div> : <EmptyUsage />}
          </UsagePanel>
          <UsageBreakdown title="Provider mix" subtitle="Inference provider reported by the usage source" rows={providerRows} formatter={number} compact />
        </div>

        <div className="mt-5 rounded-xl border border-border bg-muted/30 px-4 py-3 text-xs leading-5 text-muted-foreground">
          Imported historical usage remains visible after restart. New live events are retained for the current backend process; persist the ledger before relying on it for firm billing or monthly controls.
        </div>
      </> : null}
    </section>
  );
}

function sortUsage(rows: Record<string, UsageMetric>) {
  return Object.entries(rows).sort(([, left], [, right]) => right.total_tokens - left.total_tokens);
}

function UsagePanel({ title, subtitle, children }: { title: string; subtitle: string; children: ReactNode }) {
  return <div className="rounded-xl border border-border bg-card p-4 sm:p-5"><p className="text-sm font-semibold">{title}</p><p className="mt-1 text-xs leading-5 text-muted-foreground">{subtitle}</p>{children}</div>;
}

function UsageBreakdown({ title, subtitle, rows, formatter, compact = false }: { title: string; subtitle: string; rows: [string, UsageMetric][]; formatter: Intl.NumberFormat; compact?: boolean }) {
  const max = Math.max(...rows.map(([, item]) => item.total_tokens), 1);
  return <UsagePanel title={title} subtitle={subtitle}>
    {rows.length ? <div className="mt-4 space-y-4">{rows.slice(0, compact ? 4 : 6).map(([name, item]) => <div key={name}>
      <div className="flex items-start justify-between gap-3 text-sm"><span className="min-w-0 truncate capitalize text-foreground">{name.replaceAll("_", " ")}</span><span className="shrink-0 text-muted-foreground">{formatter.format(item.total_tokens)} tokens</span></div>
      <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-muted"><div className="h-full rounded-full bg-primary/80" style={{ width: `${Math.max((item.total_tokens / max) * 100, 3)}%` }} /></div>
      <p className="mt-1 text-xs text-muted-foreground">{formatter.format(item.requests)} requests{item.cost_usd ? ` · $${item.cost_usd.toFixed(2)}` : ""}</p>
    </div>)}</div> : <EmptyUsage />}
  </UsagePanel>;
}

function TimelineBar({ item, max, formatter }: { item: { date: string } & UsageMetric; max: number; formatter: Intl.NumberFormat }) {
  const height = Math.max((item.total_tokens / max) * 100, 8);
  return <div className="group flex min-w-0 flex-1 flex-col justify-end"><p className="mb-2 text-center text-xs text-muted-foreground opacity-0 transition-opacity group-hover:opacity-100">{formatter.format(item.total_tokens)}</p><div className="rounded-t-md bg-primary/85" style={{ height: `${height}%` }} title={`${item.date}: ${formatter.format(item.total_tokens)} tokens`} /><p className="mt-2 truncate text-center text-[10px] text-muted-foreground">{item.date.slice(5)}</p></div>;
}

function UsageLine({ label, value }: { label: string; value: string }) { return <div className="mt-3 flex justify-between gap-4 text-sm"><span className="text-muted-foreground">{label}</span><span className="font-medium">{value}</span></div>; }
function EmptyUsage() { return <p className="mt-4 text-sm text-muted-foreground">No usage has been recorded for this view yet.</p>; }

function UsageCard({ label, value, detail }: { label: string; value: string; detail: string }) {
  return <div className="rounded-xl border border-border bg-card p-4"><p className="text-xs font-medium text-muted-foreground">{label}</p><p className="mt-1 text-2xl font-semibold tracking-tight">{value}</p><p className="mt-1 text-xs text-muted-foreground">{detail}</p></div>;
}

function useStoredSettings() {
  const [settings, setSettings] = useState<WorkspaceSettings>(defaultWorkspaceSettings);
  const [loaded, setLoaded] = useState(false);

  useEffect(() => {
    setSettings(loadWorkspaceSettings());
    setLoaded(true);
  }, []);

  function commit(next: WorkspaceSettings) {
    setSettings(next);
    saveWorkspaceSettings(next);
  }

  return { settings, loaded, commit };
}

function fieldClassName() {
  return "mt-2 h-11 bg-background";
}

function ProfileSection() {
  const { settings, loaded, commit } = useStoredSettings();
  const { session: authSession } = useAuth();
  const [draft, setDraft] = useState<WorkspaceProfile>(settings.profile);

  useEffect(() => {
    if (loaded) setDraft(settings.profile);
  }, [loaded, settings.profile]);

  function save() {
    commit({ ...settings, profile: draft });
    toast.success("Profile saved on this device.");
  }

  return (
    <section>
      <SectionIntro
        eyebrow="Profile"
        title="How this practice is identified on this device"
        copy="Local display details for this browser, plus linked views of connectors, masked keys, and recent private sessions."
      />
      {authSession?.user && (
        <div className="mb-6 rounded-lg border border-border bg-card px-4 py-3 sm:px-5">
          <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-muted-foreground">Signed in</p>
          <p className="mt-1 font-medium text-foreground">
            {authSession.user.name || authSession.user.email}
          </p>
          {authSession.user.email && authSession.user.name ? (
            <p className="mt-0.5 text-sm text-muted-foreground">{authSession.user.email}</p>
          ) : null}
        </div>
      )}
      <div className="grid gap-5 sm:grid-cols-2">
        <Field label="Full name" htmlFor="display-name">
          <Input
            id="display-name"
            className={fieldClassName()}
            value={draft.displayName}
            onChange={(event) => setDraft((current) => ({ ...current, displayName: event.target.value }))}
            placeholder="e.g. Amina Otieno"
          />
        </Field>
        <Field label="Practice or chambers" htmlFor="practice-name">
          <Input
            id="practice-name"
            className={fieldClassName()}
            value={draft.practiceName}
            onChange={(event) => setDraft((current) => ({ ...current, practiceName: event.target.value }))}
            placeholder="e.g. Otieno & Company Advocates"
          />
        </Field>
        <Field label="Email" htmlFor="profile-email">
          <Input
            id="profile-email"
            type="email"
            className={fieldClassName()}
            value={draft.email}
            onChange={(event) => setDraft((current) => ({ ...current, email: event.target.value }))}
            placeholder="chambers@example.co.ke"
          />
        </Field>
        <Field label="Role" htmlFor="profile-role">
          <select
            id="profile-role"
            value={draft.role}
            onChange={(event) => setDraft((current) => ({ ...current, role: event.target.value }))}
            className="mt-2 h-11 w-full rounded-md border border-input bg-background px-3 text-sm outline-none focus:ring-1 focus:ring-ring"
          >
            {PRACTICE_ROLES.map((role) => (
              <option key={role.id} value={role.id}>
                {role.label}
              </option>
            ))}
          </select>
        </Field>
      </div>
      <Button className="mt-6" onClick={save}>
        Save profile
      </Button>

      <ProfileLinkedOverview />
    </section>
  );
}

const RECENT_SESSION_LIMIT = 5;

function ProfileLinkedOverview() {
  const { enabled: demoDataEnabled } = useDemoMode();
  const integrations = useQuery({
    queryKey: ["integrations"],
    queryFn: hakiApi.listIntegrations,
    enabled: hasApiConfiguration,
    retry: false,
  });
  const sessions = useQuery({
    queryKey: ["sessions", { includeDemo: demoDataEnabled }],
    queryFn: () => hakiApi.listSessions({ includeDemo: demoDataEnabled }),
    enabled: hasApiConfiguration,
    retry: false,
  });

  const connected = (integrations.data ?? []).filter((item) => item.connected);
  const recent = filterDemoSessions(sessions.data ?? [], demoDataEnabled)
    .slice()
    .sort((a, b) => new Date(b.updated_at || b.created_at).getTime() - new Date(a.updated_at || a.created_at).getTime())
    .slice(0, RECENT_SESSION_LIMIT);

  return (
    <div className="mt-10 space-y-8 border-t border-border pt-8">
      <div>
        <div className="mb-4 flex flex-wrap items-end justify-between gap-3">
          <div>
            <p className="text-[11px] font-semibold uppercase tracking-[0.18em] text-primary">Connected tools</p>
            <h3 className="mt-1 font-serif text-xl font-semibold">Integrations and keys</h3>
            <p className="mt-1 max-w-xl text-sm leading-6 text-muted-foreground">
              Linked connectors and masked credentials. Manage connect or disconnect from Connectors.
            </p>
          </div>
          <Button asChild variant="outline" size="sm">
            <Link to="/settings" search={{ section: "connectors" }}>
              Manage connectors
              <ArrowRight className="size-3.5" />
            </Link>
          </Button>
        </div>

        {!hasApiConfiguration && (
          <EmptyLinkedState message="Add VITE_API_BASE_URL to load connectors and keys from the workspace service." />
        )}
        {hasApiConfiguration && integrations.isLoading && (
          <div className="space-y-2">
            {[1, 2].map((i) => (
              <div key={i} className="h-16 animate-pulse rounded-lg border border-border bg-card" />
            ))}
          </div>
        )}
        {hasApiConfiguration && integrations.isError && (
          <EmptyLinkedState
            message={friendlyErrorMessage(integrations.error, "Could not load connectors.")}
            action={
              <Button type="button" variant="outline" size="sm" onClick={() => void integrations.refetch()}>
                Try again
              </Button>
            }
          />
        )}
        {hasApiConfiguration && integrations.data && connected.length === 0 && (
          <EmptyLinkedState
            message="No connectors linked yet."
            action={
              <Button asChild variant="outline" size="sm">
                <Link to="/settings" search={{ section: "connectors" }}>
                  <Plug className="size-3.5" />
                  Open connectors
                </Link>
              </Button>
            }
          />
        )}
        {connected.length > 0 && (
          <ul className="space-y-2">
            {connected.map((provider) => (
              <ConnectedIntegrationRow key={provider.provider_id} provider={provider} />
            ))}
          </ul>
        )}
      </div>

      <div>
        <div className="mb-4 flex flex-wrap items-end justify-between gap-3">
          <div>
            <p className="text-[11px] font-semibold uppercase tracking-[0.18em] text-primary">Session history</p>
            <h3 className="mt-1 font-serif text-xl font-semibold">Recent private sessions</h3>
            <p className="mt-1 max-w-xl text-sm leading-6 text-muted-foreground">
              Open a session workspace, or browse the full library.
            </p>
          </div>
          <Button asChild variant="outline" size="sm">
            <Link to="/new">
              Full library
              <ArrowRight className="size-3.5" />
            </Link>
          </Button>
        </div>

        {!hasApiConfiguration && (
          <EmptyLinkedState message="Add VITE_API_BASE_URL to load session history from the workspace service." />
        )}
        {hasApiConfiguration && sessions.isLoading && (
          <div className="space-y-2">
            {[1, 2, 3].map((i) => (
              <div key={i} className="h-14 animate-pulse rounded-lg border border-border bg-card" />
            ))}
          </div>
        )}
        {hasApiConfiguration && sessions.isError && (
          <EmptyLinkedState
            message={friendlyErrorMessage(sessions.error, "Could not load sessions.")}
            action={
              <Button type="button" variant="outline" size="sm" onClick={() => void sessions.refetch()}>
                Try again
              </Button>
            }
          />
        )}
        {hasApiConfiguration && sessions.data && recent.length === 0 && (
          <EmptyLinkedState
            message="No sessions yet."
            action={
              <Button asChild variant="outline" size="sm">
                <Link to="/new">
                  <History className="size-3.5" />
                  Start a session
                </Link>
              </Button>
            }
          />
        )}
        {recent.length > 0 && (
          <ul className="space-y-2">
            {recent.map((session) => (
              <ProfileSessionRow key={session.id} session={session} />
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}

function ConnectedIntegrationRow({ provider }: { provider: Integration }) {
  const credEntries = Object.entries(provider.masked_creds ?? {}).filter(([, value]) => Boolean(value));
  const sourceLabel =
    provider.source === "workspace" ? "Workspace key" : provider.account ? `Signed in as ${provider.account}` : "Connected";

  return (
    <li>
      <Link
        to="/settings"
        search={{ section: "connectors" }}
        className="group flex items-start gap-3 rounded-lg border border-border bg-card px-4 py-3 transition-colors hover:border-primary/30 hover:bg-muted/40"
      >
        <span className="mt-0.5 grid size-9 shrink-0 place-items-center rounded-md bg-secondary text-secondary-foreground">
          <Plug className="size-4 text-primary" />
        </span>
        <span className="min-w-0 flex-1">
          <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <span className="font-medium text-foreground group-hover:text-primary">{provider.name}</span>
            <span className="text-[11px] font-semibold uppercase tracking-[0.12em] text-muted-foreground">
              {provider.group}
            </span>
          </span>
          <span className="mt-0.5 block text-xs text-muted-foreground">{sourceLabel}</span>
          {credEntries.length > 0 ? (
            <span className="mt-2 flex flex-wrap gap-2">
              {credEntries.map(([field, value]) => (
                <span
                  key={field}
                  className="inline-flex items-center gap-1.5 rounded-md border border-border bg-background px-2 py-1 font-mono text-[11px] text-muted-foreground"
                >
                  <KeyRound className="size-3 shrink-0 text-primary" />
                  <span className="capitalize">{field.replaceAll("_", " ")}</span>
                  <span className="text-foreground/80">{value}</span>
                </span>
              ))}
            </span>
          ) : provider.connected ? (
            <span className="mt-2 inline-flex items-center gap-1.5 text-xs text-muted-foreground">
              <KeyRound className="size-3 text-primary" />
              {provider.oauth || provider.auth === "oauth" ? "OAuth linked · no API key stored in browser" : "Key stored server-side"}
            </span>
          ) : null}
          {provider.connected_at ? (
            <span className="mt-1.5 block text-[11px] text-muted-foreground">
              Linked{" "}
              {new Date(provider.connected_at).toLocaleDateString(undefined, {
                day: "numeric",
                month: "short",
                year: "numeric",
              })}
            </span>
          ) : null}
        </span>
        <ArrowRight className="mt-2 size-4 shrink-0 text-muted-foreground opacity-0 transition-opacity group-hover:opacity-100" />
      </Link>
    </li>
  );
}

function ProfileSessionRow({ session }: { session: Session }) {
  return (
    <li>
      <Link
        to="/sessions/$sessionId"
        params={{ sessionId: session.id }}
        search={{ fresh: false }}
        className="group flex items-center gap-3 rounded-lg border border-border bg-card px-4 py-3 transition-colors hover:border-primary/30 hover:bg-muted/40"
      >
        <span className="grid size-9 shrink-0 place-items-center rounded-md bg-secondary text-secondary-foreground">
          <SourceIcon source={session.source} className="size-4" />
        </span>
        <span className="min-w-0 flex-1">
          <span className="block truncate font-medium text-foreground group-hover:text-primary">{session.title}</span>
          <span className="mt-0.5 block text-xs text-muted-foreground">
            {new Date(session.updated_at || session.created_at).toLocaleDateString(undefined, {
              day: "numeric",
              month: "short",
              year: "numeric",
            })}
            {" · "}
            {session.source === "omi" ? "Omi wearable" : "Microphone"}
          </span>
        </span>
        <StatusBadge status={session.status} />
        <ArrowRight className="size-4 shrink-0 text-muted-foreground opacity-0 transition-opacity group-hover:opacity-100" />
      </Link>
    </li>
  );
}

function EmptyLinkedState({ message, action }: { message: string; action?: ReactNode }) {
  return (
    <div className="rounded-lg border border-dashed border-border bg-muted/20 px-4 py-6 text-center">
      <p className="text-sm text-muted-foreground">{message}</p>
      {action ? <div className="mt-3 flex justify-center">{action}</div> : null}
    </div>
  );
}

function WorkspaceSection() {
  const { settings, commit } = useStoredSettings();
  const { enabled: demoEnabled, setEnabled: setDemoEnabled } = useDemoMode();
  const queryClient = useQueryClient();

  function onDemoToggle(next: boolean) {
    setDemoEnabled(next);
    commit({
      ...settings,
      workspace: { ...settings.workspace, useDemoData: next },
    });
    void queryClient.invalidateQueries({ queryKey: ["sessions"] });
    void queryClient.invalidateQueries({ queryKey: ["matters"] });
    void queryClient.invalidateQueries({ queryKey: ["contacts"] });
    toast.success(next ? "Demo data is on for this device." : "Demo data is off — showing only your live work.");
  }

  return (
    <section>
      <SectionIntro
        eyebrow="Workspace"
        title="Defaults for new private sessions"
        copy="Language and capture source apply the next time you open a session from the private workspace."
      />
      <div className="grid gap-5 sm:grid-cols-2">
        <Field label="Default language" htmlFor="default-language">
          <select
            id="default-language"
            value={settings.workspace.defaultLanguage}
            onChange={(event) => {
              commit({
                ...settings,
                workspace: { ...settings.workspace, defaultLanguage: event.target.value },
              });
              toast.success("Default language updated.");
            }}
            className="mt-2 h-11 w-full rounded-md border border-input bg-background px-3 text-sm outline-none focus:ring-1 focus:ring-ring"
          >
            <optgroup label="Code-switch / pairs">
              {LANGUAGE_OPTIONS.filter((o) => o.group === "pairs").map((option) => (
                <option key={option.id} value={option.id}>
                  {option.label}
                </option>
              ))}
            </optgroup>
            <optgroup label="Monolingual">
              {LANGUAGE_OPTIONS.filter((o) => o.group === "mono").map((option) => (
                <option key={option.id} value={option.id}>
                  {option.label}
                </option>
              ))}
            </optgroup>
          </select>
        </Field>
        <Field label="Default capture source" htmlFor="default-source">
          <select
            id="default-source"
            value={settings.workspace.defaultSource}
            onChange={(event) => {
              const defaultSource = event.target.value as SessionSource;
              commit({
                ...settings,
                workspace: { ...settings.workspace, defaultSource },
              });
              toast.success("Default capture source updated.");
            }}
            className="mt-2 h-11 w-full rounded-md border border-input bg-background px-3 text-sm outline-none focus:ring-1 focus:ring-ring"
          >
            <option value="mic">Microphone</option>
            <option value="omi">Omi wearable</option>
          </select>
        </Field>
        <Field label="Usual recording room" htmlFor="default-room">
          <select
            id="default-room"
            value={settings.workspace.captureRoomMode}
            onChange={(event) => {
              const captureRoomMode = event.target.value as RoomMode;
              commit({ ...settings, workspace: { ...settings.workspace, captureRoomMode } });
              toast.success("Default room updated.");
            }}
            className="mt-2 h-11 w-full rounded-md border border-input bg-background px-3 text-sm outline-none focus:ring-1 focus:ring-ring"
          >
            {ROOM_MODE_IDS.map((id) => (
              <option key={id} value={id}>
                {ROOM_MODES[id].label}
              </option>
            ))}
          </select>
        </Field>
        <Field label="Recording quality" htmlFor="default-quality">
          <select
            id="default-quality"
            value={settings.workspace.capturePreset}
            onChange={(event) => {
              const capturePreset = event.target.value as RecordingPreset | "auto";
              commit({ ...settings, workspace: { ...settings.workspace, capturePreset } });
              toast.success("Recording quality updated.");
            }}
            className="mt-2 h-11 w-full rounded-md border border-input bg-background px-3 text-sm outline-none focus:ring-1 focus:ring-ring"
          >
            <option value="auto">Match the room (Courtroom → Court record)</option>
            {RECORDING_PRESET_IDS.map((id) => (
              <option key={id} value={id}>
                {RECORDING_PRESETS[id].label} · ~{RECORDING_PRESETS[id].approxMbPerHour} MB/hour
              </option>
            ))}
          </select>
        </Field>
      </div>

      <div className="mt-8 rounded-xl border border-border bg-card/60 p-4 sm:p-5">
        <div className="flex items-start justify-between gap-4">
          <div className="min-w-0">
            <Label htmlFor="use-demo-data" className="text-sm font-semibold text-foreground">
              Use Demo Data
            </Label>
            <p className="mt-1.5 text-sm leading-6 text-muted-foreground">
              When on, the library can restore seeded sample sessions and show judge-demo shortcuts.
              Turn off for day-to-day practice — seeded demos disappear from lists and dashboards;
              only sessions and matters you create remain visible.
            </p>
          </div>
          <Switch
            id="use-demo-data"
            checked={demoEnabled}
            onCheckedChange={onDemoToggle}
            aria-label="Use Demo Data"
            className="mt-1 shrink-0"
          />
        </div>
      </div>

      <p className="mt-6 text-xs leading-5 text-muted-foreground">
        Timezone for dates on the record is Africa/Nairobi. Session titles, transcripts, and generated work remain in
        the private workspace, not in these settings. This preference is stored on this device.
      </p>
    </section>
  );
}

function SecuritySection() {
  const health = useQuery({
    queryKey: ["health"],
    queryFn: hakiApi.health,
    enabled: hasApiConfiguration,
    retry: false,
  });
  const live = Object.entries(health.data?.integrations ?? {})
    .filter(([, on]) => on)
    .map(([name]) => name);
  const account = useQuery({
    queryKey: ["production-account"],
    queryFn: productionAuthApi.me,
    enabled: hasApiConfiguration && productionAuthEnabled,
    retry: false,
  });
  const factors = useQuery({
    queryKey: ["production-mfa-factors"],
    queryFn: productionAuthApi.listMfaFactors,
    enabled: hasApiConfiguration && productionAuthEnabled && account.isSuccess,
    retry: false,
  });
  const [enrolment, setEnrolment] = useState<{ id: string; qr?: string; secret?: string } | null>(null);
  const [code, setCode] = useState("");
  const [mfaBusy, setMfaBusy] = useState(false);
  const [firmName, setFirmName] = useState("");
  const [workspaceName, setWorkspaceName] = useState("");
  const [tenant, setTenant] = useState(loadProductionTenancy);
  const organisations = useQuery({
    queryKey: ["production-organisations"],
    queryFn: productionTenancyApi.listOrganisations,
    enabled: hasApiConfiguration && productionAuthEnabled && account.isSuccess,
    retry: false,
  });
  const workspaces = useQuery({
    queryKey: ["production-workspaces", tenant?.organisationId],
    queryFn: () => productionTenancyApi.listWorkspaces(tenant?.organisationId || ""),
    enabled: hasApiConfiguration && productionAuthEnabled && Boolean(tenant?.organisationId),
    retry: false,
  });

  function selectTenant(organisationId: string, workspaceId: string) {
    const next = { organisationId, workspaceId };
    setTenant(next);
    saveProductionTenancy(next);
  }

  async function createFirm() {
    if (!firmName.trim()) return;
    try {
      const organisation = await productionTenancyApi.createOrganisation(firmName.trim());
      setFirmName("");
      await organisations.refetch();
      toast.success("Firm created. Set up two-factor authentication, then create its workspace.");
      setTenant({ organisationId: organisation.id, workspaceId: "" });
    } catch (error) {
      toast.error(friendlyErrorMessage(error, "Could not create the firm."));
    }
  }

  async function createWorkspace() {
    if (!tenant?.organisationId || !workspaceName.trim()) return;
    try {
      const workspace = await productionTenancyApi.createWorkspace(tenant.organisationId, workspaceName.trim());
      setWorkspaceName("");
      selectTenant(tenant.organisationId, workspace.id);
      await workspaces.refetch();
      toast.success("Workspace is ready for tenant-backed sessions.");
    } catch (error) {
      toast.error(friendlyErrorMessage(error, "Could not create the workspace. Verify two-factor authentication first."));
    }
  }

  async function beginTotp() {
    setMfaBusy(true);
    try {
      const factor = await productionAuthApi.enrollTotp();
      const qr = factor.totp?.qr_code;
      const secret = factor.totp?.secret;
      setEnrolment({ id: factor.id, ...(qr ? { qr } : {}), ...(secret ? { secret } : {}) });
      toast.message("Scan the authenticator code, then enter its six-digit code.");
    } catch (error) {
      toast.error(friendlyErrorMessage(error, "Could not start two-factor setup."));
    } finally {
      setMfaBusy(false);
    }
  }

  async function verifyTotp() {
    if (!enrolment || !/^\d{6}$/.test(code)) return;
    setMfaBusy(true);
    try {
      const challenge = await productionAuthApi.challengeTotp(enrolment.id);
      await productionAuthApi.verifyTotp(enrolment.id, challenge.id, code);
      setEnrolment(null);
      setCode("");
      await Promise.all([account.refetch(), factors.refetch()]);
      toast.success("Two-factor authentication is now active.");
    } catch (error) {
      toast.error(friendlyErrorMessage(error, "That code could not be verified. Try a fresh code."));
    } finally {
      setMfaBusy(false);
    }
  }

  return (
    <section>
      <SectionIntro
        eyebrow="Security"
        title="Privilege, credentials, and this deployment"
        copy="HakiScribe is a private listening workspace. There is no individual login yet, so treat this URL as confidential to the practice."
      />
      <ul className="space-y-4">
        <SecurityPoint
          title="Privilege before any model"
          body="Relabel speakers and lock privileged or off-record lines before detection. Hidden lines stay on the record for you and are excluded from analysis and generation."
        />
        <SecurityPoint
          title="Credentials stay on the server"
          body="Connector keys are stored server-side and masked in the browser. Connectors receive only the approved artifact or transcript slice they need — never a session ID or direct database access."
        />
        <SecurityPoint
          title="Not used to train foundation models"
          body="Live captions and analysis use your configured keys. Generated work stays local until you choose to send it to a connected tool."
        />
      </ul>
      {productionAuthEnabled ? (
        <div className="mt-6 rounded-lg border border-border bg-card p-4 sm:p-5">
          <p className="text-xs font-semibold uppercase tracking-[0.14em] text-muted-foreground">Account security</p>
          <p className="mt-2 text-sm leading-6 text-muted-foreground">
            {account.data?.aal === "aal2" ? "Two-factor authentication is verified for this session." : "Set up an authenticator app before administering a firm workspace."}
          </p>
          {enrolment ? (
            <div className="mt-4 space-y-3">
              {enrolment.qr ? <img className="size-44 rounded bg-white p-2" alt="Authenticator setup QR code" src={`data:image/svg+xml;utf8,${encodeURIComponent(enrolment.qr)}`} /> : null}
              {enrolment.secret ? <p className="break-all text-xs text-muted-foreground">Manual setup key: {enrolment.secret}</p> : null}
              <Label htmlFor="totp-code">Authenticator code</Label>
              <Input id="totp-code" inputMode="numeric" autoComplete="one-time-code" value={code} onChange={(event) => setCode(event.target.value.replace(/\D/g, "").slice(0, 6))} placeholder="123456" />
              <Button onClick={() => void verifyTotp()} disabled={mfaBusy || code.length !== 6}>Verify and enable</Button>
            </div>
          ) : account.data?.aal !== "aal2" ? (
            <Button className="mt-4" onClick={() => void beginTotp()} disabled={mfaBusy || account.isLoading}>Set up authenticator app</Button>
          ) : null}
          {factors.data?.totp?.length ? <p className="mt-3 text-xs text-muted-foreground">Registered factor: {factors.data.totp[0]?.friendly_name || "Authenticator app"}</p> : null}
        </div>
      ) : null}
      {productionAuthEnabled ? (
        <div className="mt-6 rounded-lg border border-border bg-card p-4 sm:p-5">
          <p className="text-xs font-semibold uppercase tracking-[0.14em] text-muted-foreground">Firm and workspace</p>
          <p className="mt-2 text-sm leading-6 text-muted-foreground">Choose the firm and workspace used for production data. This choice is rechecked by the server on every request.</p>
          {!organisations.data?.length ? (
            <div className="mt-4 flex flex-col gap-2 sm:flex-row">
              <Input value={firmName} onChange={(event) => setFirmName(event.target.value)} placeholder="Firm or organisation name" />
              <Button onClick={() => void createFirm()} disabled={!firmName.trim()}>Create firm</Button>
            </div>
          ) : (
            <div className="mt-4 space-y-3">
              <select className="h-11 w-full rounded-md border border-input bg-background px-3 text-sm" value={tenant?.organisationId || ""} onChange={(event) => setTenant({ organisationId: event.target.value, workspaceId: "" })}>
                <option value="">Select a firm</option>
                {organisations.data.map((item) => <option key={item.organisation_id} value={item.organisation_id}>{item.haki_organisations.name} · {item.role}</option>)}
              </select>
              {tenant?.organisationId ? <>
                {workspaces.data?.length ? <select className="h-11 w-full rounded-md border border-input bg-background px-3 text-sm" value={tenant.workspaceId} onChange={(event) => selectTenant(tenant.organisationId, event.target.value)}>
                  <option value="">Select a workspace</option>
                  {workspaces.data.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
                </select> : null}
                {account.data?.aal === "aal2" ? <div className="flex flex-col gap-2 sm:flex-row"><Input value={workspaceName} onChange={(event) => setWorkspaceName(event.target.value)} placeholder="New workspace name" /><Button onClick={() => void createWorkspace()} disabled={!workspaceName.trim()}>Create workspace</Button></div> : null}
              </> : null}
            </div>
          )}
        </div>
      ) : null}
      <div className="mt-6 rounded-lg border border-border bg-card p-4 sm:p-5">
        <p className="text-xs font-semibold uppercase tracking-[0.14em] text-muted-foreground">Workspace service</p>
        <p className="mt-2 font-serif text-lg font-semibold">
          {hasApiConfiguration ? (health.data?.status === "ok" || health.data?.status ? "Connected" : health.isLoading ? "Checking…" : "Unreachable") : "Not configured"}
        </p>
        <p className="mt-1 break-all text-xs text-muted-foreground">
          {hasApiConfiguration ? apiBaseUrl : "Add VITE_API_BASE_URL to reach the HakiScribe service."}
        </p>
        {health.isError && (
          <div className="mt-3 rounded-md border border-destructive/30 bg-destructive/5 p-3">
            <p className="text-sm font-medium text-destructive">Service check failed</p>
            <p className="mt-1 text-sm leading-5 text-destructive/90">
              {friendlyErrorMessage(
                health.error,
                "The workspace service could not be reached. Confirm it is running and that VITE_API_BASE_URL is correct.",
              )}
            </p>
          </div>
        )}
        {live.length > 0 && (
          <p className="mt-3 text-xs text-muted-foreground">Live integrations: {live.join(" · ")}</p>
        )}
      </div>
    </section>
  );
}

const AI_MODES: { id: AiOperatingMode; label: string; blurb: string }[] = [
  { id: "cloud", label: "Cloud", blurb: "Default. Frontier connectors (Claude, ChatGPT, Gemini, Nebius, …) work as today." },
  { id: "hybrid", label: "Hybrid", blurb: "Explicit per-task mix of cloud and local. Set routes below." },
  { id: "private", label: "Private", blurb: "Self-hosted / VPC endpoints only (NIM, Ollama, custom URLs)." },
  { id: "local_only", label: "Local only", blurb: "Compose local Whisper + Ollama. Blocks public cloud AI." },
];

const ROUTE_TASKS = [
  { id: "asr", label: "Speech (ASR)" },
  { id: "detect", label: "Detect (Action Tray)" },
  { id: "draft", label: "Draft" },
  { id: "ask", label: "Ask" },
  { id: "research", label: "Research" },
] as const;

function AiModeSection() {
  const queryClient = useQueryClient();
  const modeQuery = useQuery({
    queryKey: ["ai-mode"],
    queryFn: () => hakiApi.getAiMode(false),
    enabled: hasApiConfiguration,
    retry: false,
  });
  const [mode, setMode] = useState<AiOperatingMode>("cloud");
  const [routes, setRoutes] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState(false);
  const [probing, setProbing] = useState(false);
  const [deepInference, setDeepInference] = useState<Record<string, unknown> | null>(null);

  useEffect(() => {
    if (!modeQuery.data) return;
    setMode(modeQuery.data.mode);
    setRoutes(modeQuery.data.routes ?? {});
  }, [modeQuery.data]);

  async function save() {
    setSaving(true);
    try {
      await hakiApi.setAiMode({ mode, routes });
      await queryClient.invalidateQueries({ queryKey: ["ai-mode"] });
      await queryClient.invalidateQueries({ queryKey: ["ai-compute"] });
      toast.success(`AI mode set to ${mode}`);
    } catch (error) {
      toast.error(friendlyErrorMessage(error, "Could not update AI mode."));
    } finally {
      setSaving(false);
    }
  }

  async function probeLocal() {
    setProbing(true);
    try {
      const snap = await hakiApi.getAiMode(true);
      setDeepInference((snap.inference as Record<string, unknown>) ?? null);
      toast.success("Local inference probed");
    } catch (error) {
      toast.error(friendlyErrorMessage(error, "Local probe failed."));
    } finally {
      setProbing(false);
    }
  }

  const inference = (deepInference ?? modeQuery.data?.inference) as
    | { local_whisper?: { ok?: boolean; detail?: string }; ollama?: { ok?: boolean; detail?: string } }
    | undefined;

  return (
    <section>
      <SectionIntro
        eyebrow="AI mode"
        title="Cloud, hybrid, private, or local-only"
        copy="Local independence is additive. Cloud keeps Claude, ChatGPT, Gemini, Nebius and other connectors. Hybrid lets you assign each task explicitly — never silently."
      />
      {!hasApiConfiguration ? (
        <p className="text-sm text-muted-foreground">Connect the API backend to manage AI mode.</p>
      ) : modeQuery.isError ? (
        <p className="text-sm text-destructive">{friendlyErrorMessage(modeQuery.error, "AI mode could not load.")}</p>
      ) : (
        <div className="space-y-6">
          <div className="grid gap-3 sm:grid-cols-2">
            {AI_MODES.map((item) => (
              <button
                key={item.id}
                type="button"
                onClick={() => setMode(item.id)}
                className={cn(
                  "rounded-lg border p-4 text-left transition",
                  mode === item.id ? "border-primary/40 bg-secondary" : "border-border bg-card hover:bg-muted/40",
                )}
              >
                <p className="font-medium">{item.label}</p>
                <p className="mt-1 text-xs leading-5 text-muted-foreground">{item.blurb}</p>
              </button>
            ))}
          </div>

          {mode === "hybrid" && (
            <div className="rounded-lg border border-border bg-card p-4">
              <h3 className="font-serif text-lg font-semibold">Hybrid task routes</h3>
              <p className="mt-1 text-xs text-muted-foreground">
                Examples: local_whisper, ollama, nebius, openrouter, anthropic, openai, nvidia_nim. Research: tavily_exa,
                off, local_stub.
              </p>
              <div className="mt-4 grid gap-3 sm:grid-cols-2">
                {ROUTE_TASKS.map((task) => (
                  <div key={task.id} className="space-y-1.5">
                    <Label htmlFor={`route-${task.id}`}>{task.label}</Label>
                    <Input
                      id={`route-${task.id}`}
                      value={routes[task.id] ?? ""}
                      onChange={(e) => setRoutes((prev) => ({ ...prev, [task.id]: e.target.value.trim() }))}
                      placeholder={task.id === "research" ? "tavily_exa" : "provider id"}
                    />
                  </div>
                ))}
              </div>
            </div>
          )}

          <div className="rounded-lg border border-border bg-card p-4 text-sm">
            <p>
              Frontier preserved:{" "}
              <span className="font-medium">{mode === "cloud" || mode === "hybrid" ? "yes" : "mode restricts cloud"}</span>
            </p>
            <p className="mt-2 text-muted-foreground">
              Local Whisper: {inference?.local_whisper?.ok ? "reachable" : "not reachable / optional"} · Ollama:{" "}
              {inference?.ollama?.ok ? "reachable" : "not reachable / optional"}
            </p>
            <p className="mt-2 text-xs text-muted-foreground">
              Connectors under Settings → Connectors stay available. Local Compose is not required for cloud mode.
            </p>
          </div>

          <div className="flex flex-wrap gap-2">
            <Button type="button" onClick={() => void save()} disabled={saving || modeQuery.isLoading}>
              {saving ? "Saving…" : "Save AI mode"}
            </Button>
            <Button type="button" variant="outline" onClick={() => void probeLocal()} disabled={probing}>
              {probing ? "Probing…" : "Probe local inference"}
            </Button>
            <Button type="button" variant="outline" asChild>
              <Link to="/settings" search={{ section: "connectors" }}>
                Open Connectors
              </Link>
            </Button>
          </div>
        </div>
      )}
    </section>
  );
}

function BackendSection() {
  const compute = useQuery({
    queryKey: ["ai-compute"],
    queryFn: hakiApi.aiComputeStatus,
    enabled: hasApiConfiguration,
    retry: false,
  });
  const [diagnostics, setDiagnostics] = useState<DiagnosticsResult | null>(null);
  const [running, setRunning] = useState(false);

  async function runDiagnostics() {
    setRunning(true);
    try {
      const result = await hakiApi.runDiagnostics();
      setDiagnostics(result);
      toast.success(result.ok ? "Diagnostics passed" : "Diagnostics found issues");
    } catch (error) {
      toast.error(friendlyErrorMessage(error, "Diagnostics could not run."));
    } finally {
      setRunning(false);
    }
  }

  const secrets = diagnostics?.secrets ?? compute.data?.secrets ?? {};
  const functions =
    diagnostics?.functions ??
    ([
      {
        id: "action-tray",
        route: "POST /sessions/{id}/detect",
        purpose: "Action Tray proposals",
        tier: "Super",
      },
      {
        id: "generate-work",
        route: "POST /sessions/{id}/generate",
        purpose: "Drafts and selected work",
        tier: "Ultra",
      },
      {
        id: "legal-research",
        route: "POST /sessions/{id}/generate (legal_research)",
        purpose: "Tavily + Nemotron synthesis",
        tier: "Super",
      },
    ] as DiagnosticsResult["functions"]);

  return (
    <section>
      <SectionIntro
        eyebrow="Backend"
        title="Live service status"
        copy="Functions, secrets (set/missing only), Nebius Token Factory tiers, and diagnostics — the same provider_settings the Connectors page uses."
      />
      <div className="mb-6 flex flex-wrap gap-2">
        <Button type="button" onClick={() => void runDiagnostics()} disabled={running || !hasApiConfiguration}>
          {running ? "Running…" : "Run diagnostics"}
        </Button>
        <Button type="button" variant="outline" asChild>
          <Link to="/settings" search={{ section: "connectors" }}>
            Open Connectors
          </Link>
        </Button>
      </div>

      <div className="space-y-6">
        <div className="rounded-lg border border-border bg-card p-4">
          <h3 className="font-serif text-lg font-semibold">Functions</h3>
          <ul className="mt-3 space-y-3">
            {functions.map((fn) => (
              <li key={fn.id} className="rounded-md border border-border/70 px-3 py-2.5 text-sm">
                <p className="font-medium">{fn.id}</p>
                <p className="text-muted-foreground">{fn.purpose}</p>
                <p className="mt-1 font-mono text-[11px] text-muted-foreground">
                  {fn.route} · tier {fn.tier}
                </p>
              </li>
            ))}
          </ul>
        </div>

        <div className="rounded-lg border border-border bg-card p-4">
          <h3 className="font-serif text-lg font-semibold">Secrets</h3>
          <p className="mt-1 text-sm text-muted-foreground">Values are never shown — only whether they are set.</p>
          <dl className="mt-3 grid gap-2 sm:grid-cols-2">
            {Object.entries(secrets).map(([key, status]) => (
              <div key={key} className="flex items-center justify-between rounded-md border border-border/70 px-3 py-2 text-sm">
                <dt className="font-mono text-xs">{key}</dt>
                <dd className={status === "set" ? "text-success-foreground" : "text-muted-foreground"}>
                  {status}
                </dd>
              </div>
            ))}
            {!Object.keys(secrets).length ? (
              <p className="text-sm text-muted-foreground">Run diagnostics to load secret status.</p>
            ) : null}
          </dl>
        </div>

        <div className="rounded-lg border border-border bg-card p-4">
          <h3 className="font-serif text-lg font-semibold">Architecture</h3>
          <ul className="mt-3 list-disc space-y-2 pl-5 text-sm text-muted-foreground">
            {(
              diagnostics?.architecture ?? [
                "Capture/transcription stays on the existing ASR pipeline (not Token Factory chat).",
                "Privileged (redacted) lines are stripped before any Nebius or Tavily call.",
                "Tray = Nemotron Super; Drafting = Ultra; Research = Tavily + Super.",
                "ai_runs stores metadata only — never transcript text.",
              ]
            ).map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
          {compute.data?.nebius ? (
            <p className="mt-3 text-sm">
              Nebius: {compute.data.nebius.connected ? "connected" : "not connected"} · base{" "}
              <span className="break-all font-mono text-xs">{compute.data.nebius.base_url}</span>
            </p>
          ) : null}
        </div>

        {diagnostics ? (
          <div className="rounded-lg border border-border bg-card p-4">
            <h3 className="font-serif text-lg font-semibold">
              Diagnostics {diagnostics.ok ? "(all green)" : "(issues found)"}
            </h3>
            <ul className="mt-3 space-y-2">
              {diagnostics.checks.map((check) => (
                <li
                  key={check.name}
                  className={cn(
                    "rounded-md border px-3 py-2 text-sm",
                    check.ok ? "border-success/40 bg-success/10" : "border-destructive/30 bg-destructive/5",
                  )}
                >
                  <p className="font-medium">
                    {check.ok ? "Pass" : "Fail"} — {check.name}
                  </p>
                  <p className="text-muted-foreground">{check.detail}</p>
                  {!check.ok && check.fix ? (
                    <p className="mt-1 text-xs text-foreground">Fix: {check.fix}</p>
                  ) : null}
                </li>
              ))}
            </ul>
          </div>
        ) : null}
      </div>
    </section>
  );
}

function AboutSection() {
  return (
    <section>
      <SectionIntro
        eyebrow="About"
        title="HakiScribe, a listening instrument of HakiChain"
        copy="A private companion for Kenyan legal rooms: capture what matters, protect privilege, then choose source-traceable work."
      />
      <dl className="grid gap-4 sm:grid-cols-2">
        <AboutItem term="Product" detail="HakiScribe" />
        <AboutItem term="Studio" detail="HakiChain · Nairobi" />
        <AboutItem term="Languages" detail="African pairs + monolingual · Sahara refine" />
        <AboutItem term="Record" detail="Privilege stays in the room" />
      </dl>
      <p className="mt-6 max-w-2xl text-sm leading-6 text-muted-foreground">
        Session setup, transcripts, speaker review, and generated artifacts live in the private workspace. This settings
        page is for workspace configuration only.
      </p>
      <div className="mt-6 rounded-lg border border-border bg-card p-4">
        <p className="text-sm font-medium text-foreground">Install on this device</p>
        <p className="mt-1 text-sm leading-6 text-muted-foreground">
          Add HakiScribe as an app for faster access in chambers. The offline shell never stores privileged records.
        </p>
        <div className="mt-3">
          <InstallAppButton />
        </div>
      </div>
      <div className="mt-6 flex flex-wrap gap-2">
        <Button asChild variant="outline">
          <Link to="/">Product landing</Link>
        </Button>
        <Button asChild>
          <Link to="/new">Open private workspace</Link>
        </Button>
      </div>
    </section>
  );
}

function SectionIntro({ eyebrow, title, copy }: { eyebrow: string; title: string; copy: string }) {
  return (
    <header className="mb-7">
      <p className="text-[11px] font-semibold uppercase tracking-[0.18em] text-primary">{eyebrow}</p>
      <h2 className="mt-2 max-w-3xl font-serif text-2xl font-semibold leading-tight sm:text-3xl">{title}</h2>
      <p className="mt-3 max-w-2xl text-sm leading-6 text-muted-foreground">{copy}</p>
    </header>
  );
}

function Field({ label, htmlFor, children }: { label: string; htmlFor: string; children: ReactNode }) {
  return (
    <div>
      <Label htmlFor={htmlFor} className="text-xs font-semibold uppercase tracking-[0.12em] text-muted-foreground">
        {label}
      </Label>
      {children}
    </div>
  );
}

function SecurityPoint({ title, body }: { title: string; body: string }) {
  return (
    <li className="flex items-start gap-3 rounded-lg border border-border bg-card p-4">
      <LockKeyhole className="mt-0.5 size-4 shrink-0 text-primary" />
      <div className="min-w-0">
        <p className="font-medium text-foreground">{title}</p>
        <p className="mt-1 text-sm leading-6 text-muted-foreground">{body}</p>
      </div>
    </li>
  );
}

function AboutItem({ term, detail }: { term: string; detail: string }) {
  return (
    <div className="rounded-lg border border-border bg-card px-4 py-3">
      <dt className="text-[11px] font-semibold uppercase tracking-[0.14em] text-muted-foreground">{term}</dt>
      <dd className="mt-1 font-serif text-lg font-semibold">{detail}</dd>
    </div>
  );
}
