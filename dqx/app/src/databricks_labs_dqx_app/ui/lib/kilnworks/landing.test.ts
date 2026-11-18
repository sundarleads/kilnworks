// Kilnworks (Yougasundar Panneer Selvam, 18 Oct 2026). Unit tests for lib/kilnworks/landing.ts.
import { describe, expect, test } from "bun:test";
import { formatRunTime, isTableName, lastValueTitle, parseEmails, readinessSummary, watermarkColumns } from "./landing";

describe("watermarkColumns", () => {
  test("keeps dates, times and numbers in table order", () => {
    const columns = [
      { name: "applicant_id", type_name: "STRING" },
      { name: "applied_date", type_name: "DATE" },
      { name: "requested_amount", type_name: "DECIMAL(10,2)" },
      { name: "ingested_at", type_name: "timestamp" },
      { name: "active", type_name: "BOOLEAN" },
    ];
    expect(watermarkColumns(columns)).toEqual(["applied_date", "requested_amount", "ingested_at"]);
  });
  test("empty list", () => expect(watermarkColumns([])).toEqual([]));
});

describe("parseEmails", () => {
  test("splits on commas, semicolons and spaces", () =>
    expect(parseEmails("a@example.com, b@example.com;c@example.com  d@example.com")).toEqual([
      "a@example.com",
      "b@example.com",
      "c@example.com",
      "d@example.com",
    ]));
  test("removes blanks and repeats (case does not matter)", () =>
    expect(parseEmails(" ,A@example.com,, a@example.com ")).toEqual(["A@example.com"]));
  test("empty text", () => expect(parseEmails("   ")).toEqual([]));
});

describe("isTableName", () => {
  test("three parts", () => expect(isTableName(" community_grants.silver.applicants ")).toBe(true));
  test("two parts", () => expect(isTableName("silver.applicants")).toBe(false));
  test("quotes are not permitted", () => expect(isTableName("a.b.c'; drop")).toBe(false));
});

describe("readinessSummary", () => {
  const ok = [{ ok: true }, { ok: true }];
  test("not saved", () => expect(readinessSummary(false, false, null, []).tone).toBe("wait"));
  test("running", () => expect(readinessSummary(true, true, "Running", []).text).toContain("runs now"));
  test("passed", () => expect(readinessSummary(true, true, "Passed", ok).tone).toBe("ok"));
  test("passed but one item failed", () =>
    expect(readinessSummary(true, true, "Passed", [{ ok: true }, { ok: false }]).tone).not.toBe("ok"));
  test("failed", () => expect(readinessSummary(true, true, "Failed", [{ ok: false }]).tone).toBe("bad"));
  test("never checked", () => expect(readinessSummary(true, true, null, []).text).toContain("Not checked"));
});

describe("formatRunTime", () => {
  test("UTC from the server shows in the Settings time zone", () => {
    const text = formatRunTime("2026-10-18 15:14:51.029212", "Asia/Singapore");
    expect(text).toContain("18 Oct 2026");
    expect(text).toContain("23:14:51");
  });
  test("UTC time zone", () => expect(formatRunTime("2026-10-18T15:14:51Z", "UTC")).toContain("15:14:51"));
  test("bad value stays as it is", () => expect(formatRunTime("not a time", "UTC")).toBe("not a time"));
  test("empty value", () => expect(formatRunTime(null, "UTC")).toBe(""));
});

describe("lastValueTitle", () => {
  test("names the new-rows column", () =>
    expect(lastValueTitle("incremental", "ingested_at")).toBe("Last ingested_at value"));
  test("full load", () => expect(lastValueTitle("full", null)).toBe("Last value"));
});
