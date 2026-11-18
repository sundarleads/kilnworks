// Kilnworks (Yougasundar Panneer Selvam, 18 Oct 2026). Built on Databricks Labs DQX.
// Landing tab of a monitored table: where the landing pipeline writes good rows
// (silver) and bad rows (quarantine), how it finds new rows, and who gets the alert.
// Spec: kilnworks/spec/01_kilnworks_v1.md, sections 6, 7 and 8.
import { useEffect, useMemo, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import type { AxiosError } from "axios";
import { toast } from "sonner";
import { Bell, Database, ExternalLink, Loader2, Play, RefreshCw, Save } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import {
  getGetLandingConfigQueryKey,
  getListLandingRunsQueryKey,
  useGetLandingConfig,
  useRunLanding,
  useGetTableColumns,
  useListLandingRuns,
  useSaveLandingConfig,
} from "@/lib/api";
import {
  formatRunTime,
  isTableName,
  lastValueTitle,
  parseEmails,
  watermarkColumns as pickWatermarkColumns,
} from "@/lib/kilnworks/landing";
import { AccessReadinessCard } from "./AccessReadinessCard";

type LoadMode = "full" | "incremental";

interface LandingTabProps {
  tableFqn: string;
  canEdit: boolean;
}

export function LandingTab({ tableFqn, canEdit }: LandingTabProps) {
  const queryClient = useQueryClient();
  const params = { source_table: tableFqn };
  const {
    data: configResp,
    isLoading,
    error: configError,
    refetch,
  } = useGetLandingConfig(params, {
    // While the access check runs, read the result again every 10 seconds.
    query: { retry: 1, refetchInterval: (q) => (q.state.data?.data.check_status === "Running" ? 10_000 : false) },
  });
  const { data: runsResp } = useListLandingRuns(params);
  const saveMutation = useSaveLandingConfig();
  const runMutation = useRunLanding();
  const [lastRunUrl, setLastRunUrl] = useState<string | null>(null);
  const [catalog, schema, table] = tableFqn.split(".");
  const { data: columnsResp } = useGetTableColumns(catalog, schema, table);

  const [enabled, setEnabled] = useState(false);
  const [silver, setSilver] = useState("");
  const [quarantine, setQuarantine] = useState("");
  const [loadMode, setLoadMode] = useState<LoadMode>("full");
  const [watermark, setWatermark] = useState("");
  const [emails, setEmails] = useState("");
  const [hydratedFor, setHydratedFor] = useState<string | null>(null);

  const config = configResp?.data;
  useEffect(() => {
    if (config && hydratedFor !== config.updated_at + tableFqn) {
      setEnabled(config.enabled ?? false);
      setSilver(config.silver_table);
      setQuarantine(config.quarantine_table);
      setLoadMode((config.load_mode as LoadMode) ?? "full");
      setWatermark(config.watermark_column ?? "");
      setEmails((config.alert_emails ?? []).join(", "));
      setHydratedFor(config.updated_at + tableFqn);
    }
  }, [config, hydratedFor, tableFqn]);

  const watermarkColumns = useMemo(() => pickWatermarkColumns(columnsResp?.data ?? []), [columnsResp]);

  const runs = runsResp?.data ?? [];
  const disabled = !canEdit || saveMutation.isPending;

  const handleSave = () => {
    if (!isTableName(silver) || !isTableName(quarantine)) {
      toast.error("Silver and quarantine tables must be catalog.schema.table.");
      return;
    }
    if (loadMode === "incremental" && !watermark) {
      toast.error("Select the column for new rows.");
      return;
    }
    saveMutation.mutate(
      {
        params,
        data: {
          enabled,
          silver_table: silver.trim(),
          quarantine_table: quarantine.trim(),
          load_mode: loadMode,
          watermark_column: loadMode === "incremental" ? watermark : null,
          alert_emails: parseEmails(emails),
        },
      },
      {
        onSuccess: (resp) => {
          queryClient.invalidateQueries({ queryKey: getGetLandingConfigQueryKey(params) });
          toast.success("Landing settings saved.");
          const message = resp.data.alert_message;
          if (message) toast.info(message);
        },
        onError: (err: unknown) => {
          const axErr = err as AxiosError<{ detail?: string }>;
          toast.error(axErr?.response?.data?.detail ?? "Could not save the landing settings.");
        },
      },
    );
  };

  const handleRun = () => {
    runMutation.mutate(
      { params },
      {
        onSuccess: (resp) => {
          setLastRunUrl(resp.data.run_page_url);
          toast.success("Landing run started. Click Refresh in a few minutes to see the counts.");
        },
        onError: (err: unknown) => {
          const axErr = err as AxiosError<{ detail?: string }>;
          toast.error(axErr?.response?.data?.detail ?? "Could not start the landing run.");
        },
      },
    );
  };

  const refreshRuns = () => queryClient.invalidateQueries({ queryKey: getListLandingRunsQueryKey(params) });
  const refreshConfig = () => queryClient.invalidateQueries({ queryKey: getGetLandingConfigQueryKey(params) });

  if (configError) {
    const axErr = configError as AxiosError<{ detail?: string }>;
    const detail = axErr?.response?.data?.detail ?? axErr?.message ?? "Unknown error";
    return (
      <div className="mt-4 space-y-2 rounded-md border border-destructive/40 p-4 text-sm">
        <p className="font-medium">Could not load the landing settings.</p>
        <p className="font-mono text-xs text-muted-foreground">{String(detail)}</p>
        <Button size="sm" variant="outline" onClick={() => void refetch()}>
          Try again
        </Button>
      </div>
    );
  }

  if (isLoading || !config) {
    return <Skeleton className="mt-4 h-64 w-full" />;
  }

  return (
    <div className="space-y-4 pt-4">
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <Database className="h-5 w-5" />
            Landing
          </CardTitle>
          <CardDescription>
            The Kilnworks landing pipeline applies the approved rules of this table. Good rows go to silver. Rows with
            errors go to quarantine with the reason. Rows with warnings go to silver, and a copy goes to quarantine.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="flex items-center justify-between rounded-md border p-3">
            <div className="space-y-0.5 pr-4">
              <Label htmlFor="kw-landing-enabled" className="text-sm">
                Landing enabled
              </Label>
              <p className="text-[11px] text-muted-foreground">When off, the pipeline does not process this table.</p>
            </div>
            <Switch id="kw-landing-enabled" checked={enabled} onCheckedChange={setEnabled} disabled={disabled} />
          </div>

          <div className="grid gap-4 md:grid-cols-2">
            <div className="space-y-1">
              <Label htmlFor="kw-silver" className="text-sm">
                Silver table
              </Label>
              <Input
                id="kw-silver"
                value={silver}
                onChange={(e) => setSilver(e.target.value)}
                placeholder="catalog.schema.table"
                className="font-mono text-xs"
                disabled={disabled}
              />
            </div>
            <div className="space-y-1">
              <Label htmlFor="kw-quarantine" className="text-sm">
                Quarantine table
              </Label>
              <Input
                id="kw-quarantine"
                value={quarantine}
                onChange={(e) => setQuarantine(e.target.value)}
                placeholder="catalog.schema.table"
                className="font-mono text-xs"
                disabled={disabled}
              />
            </div>
          </div>

          <div className="grid gap-4 md:grid-cols-2">
            <div className="space-y-1">
              <Label className="text-sm">New rows</Label>
              <Select value={loadMode} onValueChange={(v) => setLoadMode(v as LoadMode)} disabled={disabled}>
                <SelectTrigger className="h-9 text-xs">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="full" className="text-xs">
                    All rows each run
                  </SelectItem>
                  <SelectItem value="incremental" className="text-xs">
                    New rows by column
                  </SelectItem>
                </SelectContent>
              </Select>
            </div>
            {loadMode === "incremental" && (
              <div className="space-y-1">
                <Label className="text-sm">Column for new rows</Label>
                <Select value={watermark || undefined} onValueChange={setWatermark} disabled={disabled}>
                  <SelectTrigger className="h-9 font-mono text-xs">
                    <SelectValue placeholder="Select a date, time or number column" />
                  </SelectTrigger>
                  <SelectContent>
                    {watermarkColumns.map((name) => (
                      <SelectItem key={name} value={name} className="font-mono text-xs">
                        {name}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
                <p className="text-[11px] text-muted-foreground">
                  Each run reads rows where this column is more than the last value of the previous run.
                </p>
              </div>
            )}
          </div>

          <div className="space-y-1">
            <Label htmlFor="kw-emails" className="flex items-center gap-1.5 text-sm">
              <Bell className="h-3.5 w-3.5" />
              Alert emails
            </Label>
            <Input
              id="kw-emails"
              value={emails}
              onChange={(e) => setEmails(e.target.value)}
              placeholder="team@example.com, owner@example.com"
              className="text-xs"
              disabled={disabled}
            />
            <p className="text-[11px] text-muted-foreground">
              A Databricks SQL alert sends an email when a run puts rows in quarantine or fails.
            </p>
          </div>

          <div className="flex items-center justify-between">
            <p className="text-[11px] text-muted-foreground">
              {config.saved && config.updated_by
                ? `Last changed by ${config.updated_by} at ${formatRunTime(config.updated_at)}`
                : "Not saved yet. The values are the defaults."}
            </p>
            {canEdit && (
              <Button size="sm" onClick={handleSave} disabled={saveMutation.isPending} className="gap-1.5">
                {saveMutation.isPending ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Save className="h-3.5 w-3.5" />
                )}
                Save
              </Button>
            )}
          </div>
        </CardContent>
      </Card>

      {config.saved && (
        <AccessReadinessCard tableFqn={tableFqn} config={config} canEdit={canEdit} onChanged={refreshConfig} />
      )}

      <Card>
        <CardHeader>
          <div className="flex items-start justify-between gap-4">
            <div className="space-y-1.5">
              <CardTitle className="text-base">Landing runs</CardTitle>
              <CardDescription>
                The last 10 runs for this table. To run it at a set time, add a landing schedule on the Schedules page.
                Run now and schedules need a passed access check.
              </CardDescription>
            </div>
            <div className="flex shrink-0 items-center gap-2">
              <Button size="sm" variant="outline" onClick={refreshRuns} className="gap-1.5">
                <RefreshCw className="h-3.5 w-3.5" />
                Refresh
              </Button>
              {canEdit && (
                <Button
                  size="sm"
                  onClick={handleRun}
                  disabled={runMutation.isPending || !config.ready}
                  title={
                    !config.saved || !config.enabled
                      ? "Save with Landing enabled first"
                      : !config.ready
                        ? "The agency access check must pass first"
                        : undefined
                  }
                  className="gap-1.5"
                >
                  {runMutation.isPending ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <Play className="h-3.5 w-3.5" />
                  )}
                  Run now
                </Button>
              )}
            </div>
          </div>
          {lastRunUrl && (
            <a
              href={lastRunUrl}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center gap-1 text-xs text-primary hover:underline"
            >
              Open the started run in Jobs
              <ExternalLink className="h-3 w-3" />
            </a>
          )}
        </CardHeader>
        <CardContent>
          {runs.length === 0 ? (
            <p className="text-xs text-muted-foreground">No runs yet.</p>
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Start</TableHead>
                  <TableHead>Status</TableHead>
                  <TableHead className="text-right">Read</TableHead>
                  <TableHead className="text-right">Silver</TableHead>
                  <TableHead className="text-right">Quarantine</TableHead>
                  <TableHead className="text-right">Errors</TableHead>
                  <TableHead className="text-right">Warnings</TableHead>
                  <TableHead>{lastValueTitle(config?.load_mode, config?.watermark_column)}</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {runs.map((r) => (
                  <TableRow key={r.run_id} title={r.message ?? undefined}>
                    <TableCell className="whitespace-nowrap text-xs">{formatRunTime(r.start_time)}</TableCell>
                    <TableCell className="text-xs">{r.status}</TableCell>
                    <TableCell className="text-right text-xs">{r.rows_read ?? ""}</TableCell>
                    <TableCell className="text-right text-xs">{r.silver_rows ?? ""}</TableCell>
                    <TableCell className="text-right text-xs">{r.quarantine_rows ?? ""}</TableCell>
                    <TableCell className="text-right text-xs">{r.error_rows ?? ""}</TableCell>
                    <TableCell className="text-right text-xs">{r.warning_rows ?? ""}</TableCell>
                    <TableCell className="font-mono text-xs">{r.last_value ?? ""}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
