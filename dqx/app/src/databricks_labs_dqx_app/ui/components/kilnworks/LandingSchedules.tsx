// Kilnworks (Yougasundar Panneer Selvam, 18 Oct 2026). Built on Databricks Labs DQX.
// Landing section of the Schedules page: one landing schedule for each table with
// Landing enabled. At the scheduled time the app starts the kilnworks-landing job for
// that table (new rows, checks, silver, quarantine, counts, then the alert).
// Spec: kilnworks/spec/01_kilnworks_v1.md, section 7.
import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { useQueryClient } from "@tanstack/react-query";
import type { AxiosError } from "axios";
import { toast } from "sonner";
import { Database, Loader2, Pause, Pencil, Play, Plus, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { SchedulePicker } from "@/components/common/SchedulePicker";
import { cronHint, simpleToCron } from "@/lib/cron";
import { formatDateTime, getDisplayTimezone } from "@/lib/format-utils";
import {
  getListLandingSchedulesQueryKey,
  useDeleteLandingSchedule,
  useListLandingSchedules,
  useSaveLandingSchedule,
  type LandingScheduleOut,
} from "@/lib/api";

const DEFAULT_CRON = simpleToCron("daily", "06:00");

interface EditState {
  sourceTable: string;
  cron: string;
  timezone: string;
  isNew: boolean;
}

function apiError(err: unknown, fallback: string): string {
  const axErr = err as AxiosError<{ detail?: string }>;
  const detail = axErr?.response?.data?.detail;
  return typeof detail === "string" && detail ? detail : fallback;
}

export function LandingSchedules({ canEdit }: { canEdit: boolean }) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { data, isLoading } = useListLandingSchedules();
  const saveMutation = useSaveLandingSchedule();
  const deleteMutation = useDeleteLandingSchedule();
  const [edit, setEdit] = useState<EditState | null>(null);
  const [cronValid, setCronValid] = useState(true);

  const rows = useMemo(() => data?.data ?? [], [data]);
  const scheduled = rows.filter((r) => r.cron);
  // Only tables with Landing enabled and a passed access check can have a landing schedule.
  const pickable = rows.filter((r) => r.landing_enabled && r.ready && !r.cron).map((r) => r.source_table);

  const refresh = () => queryClient.invalidateQueries({ queryKey: getListLandingSchedulesQueryKey() });

  const save = (sourceTable: string, cron: string, timezone: string, paused: boolean, done?: () => void) => {
    saveMutation.mutate(
      { params: { source_table: sourceTable }, data: { cron, timezone, paused } },
      {
        onSuccess: () => {
          void refresh();
          toast.success(paused ? "Landing schedule paused." : "Landing schedule saved.");
          done?.();
        },
        onError: (err) => toast.error(apiError(err, "Could not save the landing schedule.")),
      },
    );
  };

  const remove = (row: LandingScheduleOut) => {
    deleteMutation.mutate(
      { params: { source_table: row.source_table } },
      {
        onSuccess: () => {
          void refresh();
          toast.success("Landing schedule removed.");
        },
        onError: (err) => toast.error(apiError(err, "Could not remove the landing schedule.")),
      },
    );
  };

  const openNew = () => {
    setCronValid(true);
    setEdit({ sourceTable: pickable[0] ?? "", cron: DEFAULT_CRON, timezone: getDisplayTimezone(), isNew: true });
  };

  const openEdit = (row: LandingScheduleOut) => {
    setCronValid(true);
    setEdit({
      sourceTable: row.source_table,
      cron: row.cron ?? DEFAULT_CRON,
      timezone: row.timezone ?? getDisplayTimezone(),
      isNew: false,
    });
  };

  const busy = saveMutation.isPending || deleteMutation.isPending;

  return (
    <Card>
      <CardHeader>
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="space-y-1.5">
            <CardTitle className="flex items-center gap-2 text-base">
              <Database className="h-4 w-4" />
              Landing schedules
            </CardTitle>
            <CardDescription>
              At the scheduled time, Kilnworks reads the new rows of the table, applies the approved rules, writes
              silver and quarantine, records the counts and sends the alert. Only tables with Landing enabled and a
              passed access check can get a schedule.
            </CardDescription>
          </div>
          {canEdit && (
            <Button onClick={openNew} disabled={pickable.length === 0 || busy} className="gap-2">
              <Plus className="h-4 w-4" />
              New landing schedule
            </Button>
          )}
        </div>
      </CardHeader>
      <CardContent>
        {isLoading ? (
          <Loader2 className="h-4 w-4 animate-spin" />
        ) : scheduled.length === 0 ? (
          <p className="text-xs text-muted-foreground">
            {pickable.length === 0
              ? "No landing schedules. First enable Landing in the Landing tab of a table, and pass the access check."
              : "No landing schedules yet."}
          </p>
        ) : (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Table</TableHead>
                <TableHead>Schedule</TableHead>
                <TableHead>Next run</TableHead>
                <TableHead>Last run</TableHead>
                <TableHead>Last result</TableHead>
                <TableHead className="text-right">Actions</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {scheduled.map((row) => (
                <TableRow key={row.source_table}>
                  <TableCell className="font-mono text-xs">{row.source_table}</TableCell>
                  <TableCell className="text-xs">
                    {cronHint(row.cron ?? "", row.timezone, t)}
                    {row.paused && <span className="ml-2 text-amber-600">(paused)</span>}
                    {!row.landing_enabled && <span className="ml-2 text-amber-600">(landing off)</span>}
                    {row.landing_enabled && !row.ready && (
                      <span className="ml-2 text-amber-600">(access check not passed)</span>
                    )}
                  </TableCell>
                  <TableCell className="text-xs">{row.paused ? "" : formatDateTime(row.next_run_at)}</TableCell>
                  <TableCell className="text-xs">{formatDateTime(row.last_run_at)}</TableCell>
                  <TableCell
                    className="text-xs"
                    title={row.last_job_run_id ? `Job run ${row.last_job_run_id}` : undefined}
                  >
                    {row.last_status ?? ""}
                  </TableCell>
                  <TableCell className="text-right">
                    {canEdit && (
                      <div className="flex justify-end gap-1">
                        <Button
                          size="icon"
                          variant="ghost"
                          aria-label="Edit"
                          title="Edit"
                          disabled={busy || !row.ready}
                          onClick={() => openEdit(row)}
                        >
                          <Pencil className="h-3.5 w-3.5" />
                        </Button>
                        <Button
                          size="icon"
                          variant="ghost"
                          aria-label={row.paused ? "Resume" : "Pause"}
                          title={row.paused ? "Resume" : "Pause"}
                          disabled={busy || !row.landing_enabled || (row.paused && !row.ready)}
                          onClick={() =>
                            save(row.source_table, row.cron ?? DEFAULT_CRON, row.timezone ?? "", !row.paused)
                          }
                        >
                          {row.paused ? <Play className="h-3.5 w-3.5" /> : <Pause className="h-3.5 w-3.5" />}
                        </Button>
                        <Button
                          size="icon"
                          variant="ghost"
                          aria-label="Remove"
                          title="Remove"
                          disabled={busy}
                          onClick={() => remove(row)}
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                        </Button>
                      </div>
                    )}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </CardContent>

      <Dialog open={edit !== null} onOpenChange={(open) => !open && setEdit(null)}>
        <DialogContent className="sm:max-w-xl">
          <DialogHeader>
            <DialogTitle>{edit?.isNew ? "New landing schedule" : "Edit landing schedule"}</DialogTitle>
            <DialogDescription>
              The time is in the time zone that you select. A new schedule uses the time zone of Settings.
            </DialogDescription>
          </DialogHeader>
          {edit && (
            <div className="space-y-4">
              <div className="space-y-1">
                <Label className="text-sm">Table</Label>
                {edit.isNew ? (
                  <Select
                    value={edit.sourceTable || undefined}
                    onValueChange={(v) => setEdit({ ...edit, sourceTable: v })}
                  >
                    <SelectTrigger className="font-mono text-xs">
                      <SelectValue placeholder="Select a table with Landing enabled" />
                    </SelectTrigger>
                    <SelectContent>
                      {pickable.map((name) => (
                        <SelectItem key={name} value={name} className="font-mono text-xs">
                          {name}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                ) : (
                  <p className="font-mono text-xs">{edit.sourceTable}</p>
                )}
              </div>
              <SchedulePicker
                cron={edit.cron}
                timezone={edit.timezone}
                onChange={(cron, timezone) => setEdit((cur) => (cur ? { ...cur, cron, timezone } : cur))}
                onValidityChange={setCronValid}
                canEdit={canEdit}
              />
            </div>
          )}
          <DialogFooter>
            <Button variant="outline" onClick={() => setEdit(null)}>
              Cancel
            </Button>
            <Button
              disabled={!edit?.sourceTable || !cronValid || busy}
              onClick={() => edit && save(edit.sourceTable, edit.cron, edit.timezone, false, () => setEdit(null))}
              className="gap-2"
            >
              {saveMutation.isPending && <Loader2 className="h-4 w-4 animate-spin" />}
              Save
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </Card>
  );
}
