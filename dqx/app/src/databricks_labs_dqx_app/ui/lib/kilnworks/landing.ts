// Kilnworks (Yougasundar Panneer Selvam, 18 Oct 2026). Built on Databricks Labs DQX.
// Pure helpers for the Landing tab. The backend checks the same rules again.

import { getDisplayTimezone, parseServerDate } from "../format-utils";

/** Column types that can find new rows: dates, times and numbers. */
export const WATERMARK_TYPES = [
  "DATE",
  "TIMESTAMP",
  "TIMESTAMP_NTZ",
  "BYTE",
  "SHORT",
  "INT",
  "LONG",
  "BIGINT",
  "DECIMAL",
  "DOUBLE",
  "FLOAT",
] as const;

/** Names of the columns that can find new rows, in table order. */
export function watermarkColumns(columns: ReadonlyArray<{ name: string; type_name: string }>): string[] {
  return columns.filter((c) => WATERMARK_TYPES.some((t) => c.type_name.toUpperCase().startsWith(t))).map((c) => c.name);
}

/** Split the alert email text (commas, semicolons or spaces) into a list without blanks or repeats. */
export function parseEmails(text: string): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const part of text.split(/[,;\s]+/)) {
    const email = part.trim();
    if (!email || seen.has(email.toLowerCase())) continue;
    seen.add(email.toLowerCase());
    out.push(email);
  }
  return out;
}

/** Return true when the name has three parts: catalog.schema.table. */
export function isTableName(value: string): boolean {
  return /^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$/.test(value.trim());
}

export type ReadinessTone = "ok" | "bad" | "wait";

/** One line that says if landing can run, from the access check state. */
export function readinessSummary(
  saved: boolean,
  enabled: boolean,
  checkStatus: string | null,
  items: ReadonlyArray<{ ok: boolean }>,
): { text: string; tone: ReadinessTone } {
  if (!saved || !enabled)
    return { text: "Save the landing settings with Landing enabled to start the check.", tone: "wait" };
  if (checkStatus === "Running") return { text: "Access check runs now. This takes 1 to 3 minutes.", tone: "wait" };
  if (checkStatus === "Passed" && items.length > 0 && items.every((i) => i.ok))
    return { text: "Ready. The agency service principal has all the access.", tone: "ok" };
  if (checkStatus === "Failed")
    return { text: "Not ready. Give the missing access, then click Check again.", tone: "bad" };
  return { text: "Not checked yet. Click Check again.", tone: "wait" };
}

/**
 * Time of a landing run or a change, in the Settings time zone, with seconds.
 * The server sends UTC without a zone (Spark CAST AS STRING), for example
 * "2026-10-18 15:14:51.029212"; in Asia/Singapore that is "18 Oct 2026, 23:14:51 GMT+8".
 */
export function formatRunTime(value: string | null | undefined, timeZone: string = getDisplayTimezone()): string {
  const date = parseServerDate(value);
  if (!date) return value ?? "";
  return new Intl.DateTimeFormat("en-GB", {
    day: "numeric",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hourCycle: "h23",
    timeZone,
    timeZoneName: "short",
  }).format(date);
}

/** Title of the "last value" column: it names the new-rows column when there is one. */
export function lastValueTitle(loadMode: string | null | undefined, column: string | null | undefined): string {
  return loadMode === "incremental" && column ? `Last ${column} value` : "Last value";
}
