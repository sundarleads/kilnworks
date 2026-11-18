// Kilnworks (Yougasundar Panneer Selvam, 18 Oct 2026). Built on Databricks Labs DQX.
// Readiness panel of the Landing tab: the access of the agency service principal.
// Kilnworks tests the access with the agency job in check mode (it changes no data).
// Run now and landing schedules stay off until all lines pass.
// Spec: kilnworks/spec/01_kilnworks_v1.md, section 6.1.
import type { AxiosError } from "axios";
import { toast } from "sonner";
import { CheckCircle2, Loader2, RefreshCw, ShieldCheck, XCircle } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { formatDateTime } from "@/lib/format-utils";
import { useCheckLandingAccess, type LandingConfigOut } from "@/lib/api";
import { readinessSummary } from "@/lib/kilnworks/landing";

interface AccessReadinessCardProps {
  tableFqn: string;
  config: LandingConfigOut;
  canEdit: boolean;
  onChanged: () => void;
}

export function AccessReadinessCard({ tableFqn, config, canEdit, onChanged }: AccessReadinessCardProps) {
  const checkMutation = useCheckLandingAccess();
  const running = config.check_status === "Running";
  const items = config.check_items ?? [];
  const summary = readinessSummary(config.saved ?? false, config.enabled ?? false, config.check_status ?? null, items);

  const handleCheck = () => {
    checkMutation.mutate(
      { params: { source_table: tableFqn } },
      {
        onSuccess: (resp) => {
          onChanged();
          if (resp.data.alert_message) toast.info(resp.data.alert_message);
        },
        onError: (err: unknown) => {
          const axErr = err as AxiosError<{ detail?: string }>;
          toast.error(axErr?.response?.data?.detail ?? "Could not start the access check.");
        },
      },
    );
  };

  return (
    <Card>
      <CardHeader>
        <div className="flex items-start justify-between gap-4">
          <div className="space-y-1.5">
            <CardTitle className="flex items-center gap-2 text-base">
              <ShieldCheck className="h-4 w-4" />
              Agency access
            </CardTitle>
            <CardDescription>
              The job <span className="font-mono">{config.agency_job}</span> runs as{" "}
              <span className="font-mono">{config.agency_runner}</span>. It has access to this agency catalog only.
              Kilnworks tests this access before it lets you run or schedule the landing.
            </CardDescription>
          </div>
          {canEdit && config.saved && config.enabled && (
            <Button
              size="sm"
              variant="outline"
              onClick={handleCheck}
              disabled={running || checkMutation.isPending}
              className="shrink-0 gap-1.5"
            >
              {running || checkMutation.isPending ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <RefreshCw className="h-3.5 w-3.5" />
              )}
              Check again
            </Button>
          )}
        </div>
      </CardHeader>
      <CardContent className="space-y-3">
        <p
          className={`text-sm font-medium ${summary.tone === "ok" ? "text-green-600" : summary.tone === "bad" ? "text-destructive" : "text-muted-foreground"}`}
        >
          {summary.text}
        </p>
        {items.length > 0 && (
          <ul className="space-y-1.5">
            {items.map((item) => (
              <li key={item.name} className="flex items-start gap-2 text-xs">
                {item.ok ? (
                  <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0 text-green-600" />
                ) : (
                  <XCircle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-destructive" />
                )}
                <span>
                  <span className="font-mono">{item.name}</span>
                  {item.detail && <span className="block text-muted-foreground">{item.detail}</span>}
                </span>
              </li>
            ))}
          </ul>
        )}
        {config.check_at && (
          <p className="text-[11px] text-muted-foreground">Last check: {formatDateTime(config.check_at)}</p>
        )}
      </CardContent>
    </Card>
  );
}
