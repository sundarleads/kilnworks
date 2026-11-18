"""Kilnworks landing pipeline: pure helpers (Yougasundar Panneer Selvam, 18 Oct 2026). Built on Databricks Labs DQX.

These functions have no Spark or Databricks calls, so unit tests can run them on a laptop.
Spec: kilnworks/spec/kilnworks-v1.md, section 7.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

_PART = r"[A-Za-z0-9_\-]+"
FQN_RE = re.compile(rf"{_PART}\.{_PART}\.{_PART}")
COLUMN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
SCHEMA_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

STATUS_SUCCEEDED = "Succeeded"
STATUS_FAILED = "Failed"
STATUS_SKIPPED = "Skipped"

# Marker of the access check result in the job error text. The app reads it (landing.py).
ACCESS_CHECK_MARKER = "KILNWORKS_ACCESS_CHECK"
MODES = ("land", "check")


@dataclass(frozen=True)
class LandingConfig:
    """Landing settings of one table (from the job parameter config_json)."""

    source_table: str
    silver_table: str
    quarantine_table: str
    load_mode: str
    watermark_column: str | None

    @property
    def incremental(self) -> bool:
        return self.load_mode == "incremental"


def parse_config(row: dict[str, Any]) -> LandingConfig:
    """Make a LandingConfig from a database row. Stop on names that are not safe."""
    source = str(row["source_table"])
    silver = str(row["silver_table"])
    quarantine = str(row["quarantine_table"])
    for value in (source, silver, quarantine):
        if not FQN_RE.fullmatch(value):
            raise ValueError(f"Table name is not catalog.schema.table: {value}")
    if len({source.lower(), silver.lower(), quarantine.lower()}) != 3:
        raise ValueError(f"Source, silver and quarantine tables must be different: {source}")
    mode = str(row.get("load_mode") or "full")
    if mode not in ("full", "incremental"):
        raise ValueError(f"Unknown load mode: {mode}")
    column = row.get("watermark_column") or None
    if mode == "incremental":
        if not column or not COLUMN_RE.fullmatch(str(column)):
            raise ValueError(f"New rows by column needs a valid column: {source}")
        column = str(column)
    else:
        column = None
    return LandingConfig(source, silver, quarantine, mode, column)


def to_check(name: Any, criticality: Any, check: Any, row_filter: Any, user_metadata: Any) -> dict[str, Any]:
    """Make one DQX check (metadata form) from a row of the Studio view dq_rules_core."""
    item: dict[str, Any] = {
        "name": name,
        "criticality": criticality or "error",
        "check": check if isinstance(check, dict) else json.loads(check),
    }
    if row_filter:
        item["filter"] = row_filter
    if user_metadata:
        item["user_metadata"] = user_metadata if isinstance(user_metadata, dict) else json.loads(user_metadata)
    return item


def run_record(
    *,
    run_id: str,
    cfg: LandingConfig,
    status: str,
    message: str = "",
    last_value: str | None = None,
    counts: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Make one row for the Delta table kw_landing_runs (without the times)."""
    counts = counts or {}
    return {
        "run_id": run_id,
        "source_table": cfg.source_table,
        "silver_table": cfg.silver_table,
        "quarantine_table": cfg.quarantine_table,
        "load_mode": cfg.load_mode,
        "watermark_column": cfg.watermark_column,
        "last_value": last_value,
        "rows_read": counts.get("rows_read", 0),
        "silver_rows": counts.get("silver_rows", 0),
        "quarantine_rows": counts.get("quarantine_rows", 0),
        "error_rows": counts.get("error_rows", 0),
        "warning_rows": counts.get("warning_rows", 0),
        "status": status,
        "message": message[:2000],
    }


def parse_request(only_table: str, config_json: str, checks_json: str) -> tuple[LandingConfig, list[dict[str, Any]]]:
    """Make the landing settings and the approved checks from the job parameters.

    The app reads both from Lakebase and gives them to the job, so the job needs no Lakebase access.
    """
    if not only_table:
        raise ValueError("Job parameter only_table is empty. Start the job from Kilnworks.")
    try:
        config = json.loads(config_json or "{}")
        checks = json.loads(checks_json or "[]")
    except json.JSONDecodeError as e:
        raise ValueError(f"Job parameters are not valid JSON: {e}") from e
    if not isinstance(config, dict) or not isinstance(checks, list):
        raise ValueError("Job parameters have the wrong shape.")
    cfg = parse_config({**config, "source_table": only_table})
    items = [c for c in checks if isinstance(c, dict)]
    return cfg, items


def check_message(results: list[dict[str, Any]]) -> str:
    """Make the error text of a failed access check. The app reads the JSON after the marker."""
    return f"{ACCESS_CHECK_MARKER} " + json.dumps(results, separators=(",", ":"))
