import { Sparkles } from "lucide-react";
import { cn } from "@/lib/utils";

/**
 * Kilnworks: the green "New" marker of the Marketplace.
 *
 * - ``corner``: a small pill that sits on the top-right corner of a filter
 *   chip, with a ping halo so a newly added region (Singapore) pops out.
 * - ``inline``: a badge next to a rule name or a pack title.
 *
 * The halo and the optional pulse run only when the user allows motion.
 */
export function NewBadge({
  label,
  variant = "inline",
  title,
  pulse = false,
  className,
}: {
  label: string;
  variant?: "corner" | "inline";
  title?: string;
  pulse?: boolean;
  className?: string;
}) {
  if (variant === "corner") {
    return (
      <span
        className={cn("pointer-events-none absolute -right-2 -top-2 z-10 flex h-4", className)}
        data-testid="marketplace-new-corner"
      >
        <span
          className="absolute inset-0 rounded-full bg-emerald-500/60 motion-safe:animate-ping"
          aria-hidden
        />
        <span className="relative rounded-full bg-emerald-500 px-1.5 text-[9px] font-semibold uppercase leading-4 tracking-wide text-white shadow-sm">
          {label}
        </span>
      </span>
    );
  }
  return (
    <span
      title={title}
      className={cn(
        "inline-flex shrink-0 items-center gap-1 rounded-full border border-emerald-500/50 bg-emerald-500/10 px-2 py-0.5 text-[10px] font-semibold text-emerald-600",
        pulse && "motion-safe:animate-pulse",
        className,
      )}
      data-testid="marketplace-new-badge"
    >
      <Sparkles className="h-3 w-3" aria-hidden />
      {label}
    </span>
  );
}
