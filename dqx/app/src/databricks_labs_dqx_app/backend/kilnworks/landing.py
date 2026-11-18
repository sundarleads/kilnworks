"""Kilnworks landing: settings, access checks, agency jobs, schedules and alerts.

Yougasundar Panneer Selvam, 18 Oct 2026. Built on Databricks Labs DQX.

The Landing tab of a monitored table stores where the landing job writes good rows
(silver) and bad rows (quarantine), how it finds new rows, and who gets the alert.

Identities:
- The signed-in user must be able to read the source and write the targets.
  Kilnworks checks this with the user's own login when the user saves or runs.
- Each agency catalog has its own landing job, ``kilnworks-landing-<catalog>``, which
  runs as the agency service principal ``kilnworks-runner-<catalog>``. It has access to
  that catalog only (scripts/kilnworks-onboard-agency.sh). Kilnworks tests this access with the
  job in check mode. Run now and landing schedules stay off until the check passes.
- The app reads the approved rules and the settings in Lakebase and gives them to the
  job as parameters. So the agency jobs need no Lakebase access.

Storage:
- Lakebase table ``<schema>.kw_landing_settings``: one row for each source table.
- Delta table ``<catalog>.<schema>.kw_landing_runs``: one row for each table and run.

Spec: kilnworks/spec/01_kilnworks_v1.md, sections 6 to 8.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from databricks.sdk import WorkspaceClient
from databricks.sdk.service import jobs as jobs_svc
from databricks.sdk.service import sql as sql_svc
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from databricks_labs_dqx_app.backend import _scheduler_registry as scheduler_registry
from databricks_labs_dqx_app.backend.common.authorization import UserRole, get_user_email
from databricks_labs_dqx_app.backend.dependencies import (
    get_obo_sql_executor,
    get_oltp_executor,
    get_sp_sql_executor,
    get_sp_ws,
    require_role,
)
from databricks_labs_dqx_app.backend.pg_cursor_helpers import run_parameterized_sql, run_trusted_sql
from databricks_labs_dqx_app.backend.pg_executor import PgExecutor
from databricks_labs_dqx_app.backend.runtime import rt
from databricks_labs_dqx_app.backend.services.app_settings_service import AppSettingsService
from databricks_labs_dqx_app.backend.sql_executor import SqlExecutor

logger = logging.getLogger(__name__)

router = APIRouter()

_ALL_ROLES = [UserRole.ADMIN, UserRole.RULE_APPROVER, UserRole.RULE_AUTHOR, UserRole.VIEWER]
_EDIT_ROLES = [UserRole.ADMIN, UserRole.RULE_AUTHOR]

SETTINGS_TABLE = "kw_landing_settings"
RUNS_TABLE = "kw_landing_runs"
# The runs table has its own schema. The DQX bundle sets the grants of the Studio schema at each
# deploy and so removed the agency service principals' access (workspace test, 18 Oct 2026).
# kilnworks-deploy.sh creates <catalog>.landing; the bundle does not manage it.
RUNS_SCHEMA = "landing"
RULES_VIEW = "dq_rules_core"
# Names made by scripts/kilnworks-onboard-agency.sh for each agency catalog.
JOB_PREFIX = "kilnworks-landing-"
RUNNER_PREFIX = "kilnworks-runner-"
# Marker of the access check result in the job error text (pipeline/src/landing_core.py).
ACCESS_CHECK_MARKER = "KILNWORKS_ACCESS_CHECK"
# Job parameters are limited in size. Rules for one table are far below this limit.
MAX_PARAMETER_CHARS = 9000

CHECK_PASSED = "Passed"
CHECK_FAILED = "Failed"
CHECK_RUNNING = "Running"

# Alert: Kilnworks checks the alert just after each landing run that it started (an alert task,
# see check_finished_runs). The alert schedule itself stays paused, so there are no late emails.
ALERT_CRON = "0 0 * * * ?"
ALERT_TIMEZONE = "UTC"
# Life cycle states of a job run that has ended.
_RUN_ENDED_STATES = {"TERMINATED", "SKIPPED", "INTERNAL_ERROR"}

# Settings key of the time zone (Settings > General > Time zone). Studio shows times in it,
# and new schedules use it as their time zone.
TIME_ZONE_SETTING_KEY = "display_timezone"

_PART = r"[A-Za-z0-9_\-]+"
_FQN_RE = re.compile(rf"{_PART}\.{_PART}\.{_PART}")
_COLUMN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_EMAIL_RE = re.compile(r"[^@\s,;'\"]+@[^@\s,;'\"]+\.[^@\s,;'\"]+")

# All columns of the settings table. A new table gets all of them at once. A table from an
# older Kilnworks version gets the missing ones (each column can be added: NULL or DEFAULT).
_PG_COLUMNS: tuple[str, ...] = (
    "enabled BOOLEAN NOT NULL DEFAULT FALSE",
    "silver_table TEXT NOT NULL DEFAULT ''",
    "quarantine_table TEXT NOT NULL DEFAULT ''",
    "load_mode TEXT NOT NULL DEFAULT 'full'",
    "watermark_column TEXT",
    "alert_emails TEXT NOT NULL DEFAULT ''",
    "alert_id TEXT",
    "updated_by TEXT NOT NULL DEFAULT ''",
    "updated_at TIMESTAMPTZ NOT NULL DEFAULT now()",
    "schedule_cron TEXT",
    "schedule_tz TEXT",
    "schedule_paused BOOLEAN NOT NULL DEFAULT FALSE",
    "next_run_at TIMESTAMPTZ",
    "last_run_at TIMESTAMPTZ",
    "last_job_run_id TEXT",
    "last_status TEXT",
    "alert_checked_run_id TEXT",
    "check_key TEXT",
    "check_status TEXT",
    "check_job_run_id TEXT",
    "check_items TEXT",
    "check_at TIMESTAMPTZ",
)

_DELTA_DDL = (
    "CREATE TABLE IF NOT EXISTS {table} ("
    "  run_id STRING, source_table STRING, silver_table STRING, quarantine_table STRING,"
    "  load_mode STRING, watermark_column STRING, last_value STRING,"
    "  rows_read BIGINT, silver_rows BIGINT, quarantine_rows BIGINT, error_rows BIGINT, warning_rows BIGINT,"
    "  status STRING, message STRING, start_time TIMESTAMP, end_time TIMESTAMP"
    ") COMMENT 'Kilnworks landing runs: one row for each table and run.'"
)


# --------------------------------------------------------------------------- models


class LandingConfigIn(BaseModel):
    """Landing settings for one source table."""

    enabled: bool = False
    silver_table: str
    quarantine_table: str
    load_mode: Literal["full", "incremental"] = "full"
    watermark_column: str | None = None
    alert_emails: list[str] = Field(default_factory=list)


class AccessCheckItem(BaseModel):
    """One access that the agency service principal needs, and the result of the test."""

    name: str
    ok: bool
    detail: str = ""


class LandingConfigOut(LandingConfigIn):
    """Landing settings as stored, plus alert and access check state."""

    source_table: str
    saved: bool = False
    alert_id: str | None = None
    alert_message: str | None = None
    updated_by: str | None = None
    updated_at: str | None = None
    agency_job: str = ""
    agency_runner: str = ""
    check_status: str | None = None
    check_items: list[AccessCheckItem] = Field(default_factory=list)
    check_at: str | None = None
    ready: bool = False


class LandingScheduleIn(BaseModel):
    """Landing schedule of one table: a 5-field cron (minute hour day month weekday) and a time zone.

    An empty time zone means the time zone of Settings.
    """

    cron: str = Field(min_length=9, max_length=120)
    timezone: str = Field(default="", max_length=64)
    paused: bool = False


class LandingScheduleOut(BaseModel):
    """One table with saved landing settings, and its landing schedule (if any)."""

    source_table: str
    landing_enabled: bool
    ready: bool = False
    cron: str | None = None
    timezone: str | None = None
    paused: bool = False
    next_run_at: str | None = None
    last_run_at: str | None = None
    last_job_run_id: str | None = None
    last_status: str | None = None


class LandingRunStartOut(BaseModel):
    """A job run that the app started."""

    job_run_id: int
    run_page_url: str


class LandingRunOut(BaseModel):
    """One landing run for one table."""

    run_id: str
    status: str
    rows_read: int | None = None
    silver_rows: int | None = None
    quarantine_rows: int | None = None
    error_rows: int | None = None
    warning_rows: int | None = None
    last_value: str | None = None
    message: str | None = None
    start_time: str | None = None
    end_time: str | None = None


# --------------------------------------------------------------------------- names and validation


def agency_catalog(source_table: str) -> str:
    return source_table.split(".")[0]


def agency_job_name(source_table: str) -> str:
    return JOB_PREFIX + agency_catalog(source_table)


def agency_runner_name(source_table: str) -> str:
    return RUNNER_PREFIX + agency_catalog(source_table)


def check_key(source_table: str, silver_table: str, quarantine_table: str) -> str:
    """Key of the settings that an access check tested. A change of a table name needs a new check."""
    return f"{source_table}|{silver_table}|{quarantine_table}".lower()


def default_config(source_table: str) -> LandingConfigOut:
    """Return the default landing settings: same catalog, schemas silver and quarantine, same table name."""
    catalog, _schema, table = source_table.split(".")
    return LandingConfigOut(
        source_table=source_table,
        silver_table=f"{catalog}.silver.{table}",
        quarantine_table=f"{catalog}.quarantine.{table}",
        agency_job=agency_job_name(source_table),
        agency_runner=agency_runner_name(source_table),
    )


def validate_source(source_table: str) -> str:
    value = source_table.strip()
    if not _FQN_RE.fullmatch(value):
        raise HTTPException(status_code=400, detail="Source table must be catalog.schema.table.")
    return value


def validate_config(source_table: str, body: LandingConfigIn) -> LandingConfigIn:
    """Check the names, the mode and the emails. Return a cleaned copy."""
    silver = body.silver_table.strip()
    quarantine = body.quarantine_table.strip()
    for label, value in (("Silver table", silver), ("Quarantine table", quarantine)):
        if not _FQN_RE.fullmatch(value):
            raise HTTPException(status_code=400, detail=f"{label} must be catalog.schema.table.")
    if silver.lower() == quarantine.lower():
        raise HTTPException(status_code=400, detail="Silver table and quarantine table must be different.")
    if source_table.lower() in (silver.lower(), quarantine.lower()):
        raise HTTPException(status_code=400, detail="Silver and quarantine tables must not be the source table.")
    catalog = agency_catalog(source_table).lower()
    if agency_catalog(silver).lower() != catalog or agency_catalog(quarantine).lower() != catalog:
        raise HTTPException(
            status_code=400,
            detail=f"Silver and quarantine tables must be in the agency catalog {agency_catalog(source_table)}.",
        )
    column = (body.watermark_column or "").strip() or None
    if body.load_mode == "incremental":
        if column is None or not _COLUMN_RE.fullmatch(column):
            raise HTTPException(status_code=400, detail="New rows by column needs a valid column name.")
    else:
        column = None
    emails: list[str] = []
    for raw in body.alert_emails:
        email = raw.strip()
        if not email:
            continue
        if not _EMAIL_RE.fullmatch(email):
            raise HTTPException(status_code=400, detail=f"Email address is not valid: {email}")
        if email.lower() not in (e.lower() for e in emails):
            emails.append(email)
    return LandingConfigIn(
        enabled=body.enabled,
        silver_table=silver,
        quarantine_table=quarantine,
        load_mode=body.load_mode,
        watermark_column=column,
        alert_emails=emails,
    )


def is_ready(cfg: LandingConfigOut) -> bool:
    """Landing can run: enabled, and the access check passed for the current table names."""
    return (
        cfg.saved
        and cfg.enabled
        and cfg.check_status == CHECK_PASSED
        and bool(cfg.check_items)
        and all(i.ok for i in cfg.check_items)
    )


def parse_check_error(error_text: str) -> list[AccessCheckItem]:
    """Read the access check result from the error text of a failed check run."""
    position = error_text.find(ACCESS_CHECK_MARKER)
    if position >= 0:
        payload = error_text[position + len(ACCESS_CHECK_MARKER) :].strip()
        try:
            items = json.loads(payload.split("\n", 1)[0])
            return [AccessCheckItem(**i) for i in items if isinstance(i, dict)]
        except (ValueError, TypeError):
            pass
    return [AccessCheckItem(name="Access check run", ok=False, detail=error_text[:500] or "The check run failed.")]


def passed_items(source_table: str, silver_table: str, quarantine_table: str, runs_table: str) -> list[AccessCheckItem]:
    """Items of a passed access check (the job prints them; the app records the same list)."""
    return [
        AccessCheckItem(name=f"Read {source_table}", ok=True),
        AccessCheckItem(name=f"Write or create silver table {silver_table}", ok=True),
        AccessCheckItem(name=f"Write or create quarantine table {quarantine_table}", ok=True),
        AccessCheckItem(name=f"Write runs table {runs_table}", ok=True),
    ]


# --------------------------------------------------------------------------- Lakebase storage


_SELECT_COLUMNS = (
    "source_table, enabled, silver_table, quarantine_table, load_mode, watermark_column, alert_emails, alert_id, "
    "updated_by, updated_at, check_key, check_status, check_items, check_at"
)


class LandingStore:
    """Read and write ``kw_landing_settings`` in Lakebase, and read the approved rules."""

    _ready = False

    def __init__(self, pg: PgExecutor) -> None:
        self._pg = pg
        self._table = pg.fqn(SETTINGS_TABLE)

    # ---- set-up

    def ensure(self) -> None:
        """Create the settings table with all columns, or add the columns that are missing."""
        if LandingStore._ready:
            return
        columns = ", ".join(("source_table TEXT PRIMARY KEY", *_PG_COLUMNS))
        self._pg.execute(f"CREATE TABLE IF NOT EXISTS {self._table} ({columns})")
        missing = self._missing_columns()
        for column in _PG_COLUMNS:
            if column.split()[0] not in missing:
                continue
            try:
                self._pg.execute(f"ALTER TABLE {self._table} ADD COLUMN IF NOT EXISTS {column}")
            except Exception as e:
                raise RuntimeError(
                    f"Kilnworks cannot add column {column.split()[0]} to {self._table}: {e}. "
                    f"The table owner is {self._owner()}. The app must own the table, or be a member of "
                    f"the owner role kilnworks_studio_owner. To fix it, run scripts/kilnworks-deploy.sh again."
                ) from e
        LandingStore._ready = True

    def _missing_columns(self) -> set[str]:
        wanted = {c.split()[0] for c in _PG_COLUMNS}
        with self._pg.connection() as conn:
            with conn.cursor() as cur:
                run_parameterized_sql(
                    cur,
                    "SELECT column_name FROM information_schema.columns WHERE table_schema = %s AND table_name = %s",
                    (self._pg.schema, SETTINGS_TABLE),
                )
                present = {str(r[0]) for r in cur.fetchall()}
        return wanted - present

    def _owner(self) -> str:
        with self._pg.connection() as conn:
            with conn.cursor() as cur:
                run_parameterized_sql(
                    cur,
                    "SELECT tableowner FROM pg_tables WHERE schemaname = %s AND tablename = %s",
                    (self._pg.schema, SETTINGS_TABLE),
                )
                row = cur.fetchone()
        return str(row[0]) if row else "unknown"

    # ---- settings

    def get(self, source_table: str) -> LandingConfigOut | None:
        self.ensure()
        with self._pg.connection() as conn:
            with conn.cursor() as cur:
                run_parameterized_sql(
                    cur,
                    # Bandit B608 reviewed: columns are fixed; table name from the executor; values bound.
                    f"SELECT {_SELECT_COLUMNS} FROM {self._table} WHERE source_table = %s",  # nosec B608
                    (source_table,),
                )
                row = cur.fetchone()
        return None if row is None else _row_to_config(row)

    def upsert(self, source_table: str, cfg: LandingConfigIn, alert_id: str | None, user: str) -> None:
        """Save the settings. A change of a table name clears the access check."""
        self.ensure()
        key = check_key(source_table, cfg.silver_table, cfg.quarantine_table)
        with self._pg.connection() as conn:
            with conn.cursor() as cur:
                run_parameterized_sql(
                    cur,
                    # Bandit B608 reviewed: table name from the executor; values bound by psycopg.
                    f"INSERT INTO {self._table} (source_table, enabled, silver_table, quarantine_table, "  # nosec B608
                    "load_mode, watermark_column, alert_emails, alert_id, updated_by, updated_at) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, now()) "
                    "ON CONFLICT (source_table) DO UPDATE SET enabled = EXCLUDED.enabled, "
                    "silver_table = EXCLUDED.silver_table, quarantine_table = EXCLUDED.quarantine_table, "
                    "load_mode = EXCLUDED.load_mode, watermark_column = EXCLUDED.watermark_column, "
                    "alert_emails = EXCLUDED.alert_emails, alert_id = EXCLUDED.alert_id, "
                    "updated_by = EXCLUDED.updated_by, updated_at = EXCLUDED.updated_at",
                    (
                        source_table,
                        cfg.enabled,
                        cfg.silver_table,
                        cfg.quarantine_table,
                        cfg.load_mode,
                        cfg.watermark_column,
                        ",".join(cfg.alert_emails),
                        alert_id,
                        user,
                    ),
                )
                run_parameterized_sql(
                    cur,
                    # Bandit B608 reviewed: table name from the executor; values bound by psycopg.
                    f"UPDATE {self._table} SET check_status = NULL, check_items = NULL, check_key = NULL "  # nosec B608
                    "WHERE source_table = %s AND check_key IS DISTINCT FROM %s",
                    (source_table, key),
                )
            conn.commit()

    # ---- access check

    def set_check_started(self, source_table: str, key: str, job_run_id: str, now: datetime) -> None:
        self._update(
            "check_key = %s, check_status = %s, check_job_run_id = %s, check_items = NULL, check_at = %s",
            (key, CHECK_RUNNING, job_run_id, now),
            source_table,
        )

    def set_check_result(
        self, source_table: str, key: str, status: str, items: list[AccessCheckItem], now: datetime
    ) -> None:
        self._update(
            "check_key = %s, check_status = %s, check_items = %s, check_at = %s",
            (key, status, json.dumps([i.model_dump() for i in items]), now),
            source_table,
        )

    def running_checks(self) -> list[tuple[str, str, str, str, str]]:
        """Return (source_table, check_job_run_id, check_key, silver, quarantine) of checks that run now."""
        self.ensure()
        with self._pg.connection() as conn:
            with conn.cursor() as cur:
                run_parameterized_sql(
                    cur,
                    # Bandit B608 reviewed: table name from the executor; values bound by psycopg.
                    "SELECT source_table, check_job_run_id, check_key, silver_table, quarantine_table "  # nosec B608
                    f"FROM {self._table} WHERE check_status = %s AND check_job_run_id IS NOT NULL",
                    (CHECK_RUNNING,),
                )
                return [(r[0], r[1], r[2], r[3], r[4]) for r in cur.fetchall()]

    # ---- schedules and runs

    def list_schedules(self) -> list[LandingScheduleOut]:
        self.ensure()
        with self._pg.connection() as conn:
            with conn.cursor() as cur:
                run_trusted_sql(
                    cur,
                    # Bandit B608 reviewed: columns are fixed; table name from the executor; no user values.
                    f"SELECT {_SELECT_COLUMNS}, schedule_cron, schedule_tz, schedule_paused, next_run_at, "  # nosec B608
                    f"last_run_at, last_job_run_id, last_status FROM {self._table} ORDER BY source_table",
                )
                rows = cur.fetchall()
        out: list[LandingScheduleOut] = []
        for r in rows:
            cfg = _row_to_config(r[:14])
            out.append(
                LandingScheduleOut(
                    source_table=cfg.source_table,
                    landing_enabled=cfg.enabled,
                    ready=cfg.ready,
                    cron=r[14] or None,
                    timezone=r[15] or None,
                    paused=bool(r[16]),
                    next_run_at=_ts_text(r[17]),
                    last_run_at=_ts_text(r[18]),
                    last_job_run_id=r[19] or None,
                    last_status=r[20] or None,
                )
            )
        return out

    def set_schedule(
        self, source_table: str, cron: str | None, tz: str | None, paused: bool, next_run: datetime | None
    ) -> None:
        self.ensure()
        self._update(
            "schedule_cron = %s, schedule_tz = %s, schedule_paused = %s, next_run_at = %s",
            (cron, tz, paused, next_run),
            source_table,
        )

    def set_next_run(self, source_table: str, next_run: datetime) -> None:
        self._update("next_run_at = %s", (next_run,), source_table)

    def mark_fired(
        self, source_table: str, now: datetime, next_run: datetime, job_run_id: str | None, status: str
    ) -> None:
        self._update(
            "last_run_at = %s, next_run_at = %s, last_job_run_id = %s, last_status = %s",
            (now, next_run, job_run_id, status[:500]),
            source_table,
        )

    def record_start(self, source_table: str, now: datetime, job_run_id: str, status: str) -> None:
        """Record a landing run that Run now started. The scheduler then watches it for the alert."""
        self._update(
            "last_run_at = %s, last_job_run_id = %s, last_status = %s",
            (now, job_run_id, status[:500]),
            source_table,
        )

    def unchecked_runs(self) -> list[tuple[str, str, str | None]]:
        """Return (source_table, last_job_run_id, alert_id) of started runs that are not checked yet."""
        self.ensure()
        with self._pg.connection() as conn:
            with conn.cursor() as cur:
                run_trusted_sql(
                    cur,
                    # Bandit B608 reviewed: table name from the executor; no user values.
                    f"SELECT source_table, last_job_run_id, alert_id FROM {self._table} "  # nosec B608
                    "WHERE last_job_run_id IS NOT NULL "
                    "AND alert_checked_run_id IS DISTINCT FROM last_job_run_id",
                )
                return [(r[0], r[1], r[2]) for r in cur.fetchall()]

    def mark_checked(self, source_table: str, job_run_id: str, status: str) -> None:
        self._update("alert_checked_run_id = %s, last_status = %s", (job_run_id, status[:500]), source_table)

    def active_schedules(self) -> list[tuple[str, str, str | None, datetime | None]]:
        """Return (source_table, cron, timezone, next_run_at) of active landing schedules."""
        self.ensure()
        with self._pg.connection() as conn:
            with conn.cursor() as cur:
                run_trusted_sql(
                    cur,
                    # Bandit B608 reviewed: table name from the executor; no user values.
                    f"SELECT source_table, schedule_cron, schedule_tz, next_run_at FROM {self._table} "  # nosec B608
                    "WHERE enabled AND schedule_cron IS NOT NULL AND NOT schedule_paused",
                )
                return [(r[0], r[1], r[2], r[3]) for r in cur.fetchall()]

    # ---- rules and settings of Studio

    def approved_checks(self, source_table: str) -> list[dict[str, Any]]:
        """Return the approved DQX checks of a table from the Studio view dq_rules_core."""
        view = self._pg.fqn(RULES_VIEW)
        with self._pg.connection() as conn:
            with conn.cursor() as cur:
                run_parameterized_sql(
                    cur,
                    # Bandit B608 reviewed: view name from the executor; values bound by psycopg.
                    'SELECT name, criticality, "check", filter, user_metadata '  # nosec B608
                    f"FROM {view} WHERE run_config_name = %s ORDER BY name",
                    (source_table,),
                )
                rows = cur.fetchall()
        return [_to_check(*row) for row in rows]

    def settings_time_zone(self) -> str:
        """Return the time zone of Settings, or UTC when none is set."""
        try:
            value = AppSettingsService(sql=self._pg).get_setting(TIME_ZONE_SETTING_KEY)
        except Exception:  # fall back to UTC
            logger.warning("Kilnworks: could not read the Settings time zone", exc_info=True)
            return "UTC"
        return (value or "").strip() or "UTC"

    def _update(self, assignments: str, values: tuple[Any, ...], source_table: str) -> None:
        # *assignments* is a fixed string from this class; values are bound by psycopg.
        with self._pg.connection() as conn:
            with conn.cursor() as cur:
                run_parameterized_sql(
                    cur,
                    # Bandit B608 reviewed: table name and assignments are fixed in this class; values bound.
                    f"UPDATE {self._table} SET {assignments} WHERE source_table = %s",  # nosec B608
                    (*values, source_table),
                )
            conn.commit()


def _row_to_config(row: Any) -> LandingConfigOut:
    source = str(row[0])
    items: list[AccessCheckItem] = []
    if row[12]:
        try:
            items = [AccessCheckItem(**i) for i in json.loads(row[12]) if isinstance(i, dict)]
        except (ValueError, TypeError):
            items = []
    cfg = LandingConfigOut(
        source_table=source,
        enabled=bool(row[1]),
        silver_table=row[2],
        quarantine_table=row[3],
        load_mode=row[4] if row[4] in ("full", "incremental") else "full",
        watermark_column=row[5],
        alert_emails=[e for e in (row[6] or "").split(",") if e],
        alert_id=row[7],
        updated_by=row[8],
        updated_at=_ts_text(row[9]),
        saved=True,
        agency_job=agency_job_name(source),
        agency_runner=agency_runner_name(source),
        check_status=row[11] if row[10] == check_key(source, row[2], row[3]) else None,
        check_items=items if row[10] == check_key(source, row[2], row[3]) else [],
        check_at=_ts_text(row[13]),
    )
    cfg.ready = is_ready(cfg)
    return cfg


def _to_check(name: Any, criticality: Any, check: Any, row_filter: Any, user_metadata: Any) -> dict[str, Any]:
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


# --------------------------------------------------------------------------- agency jobs


def find_agency_job(ws: WorkspaceClient, source_table: str) -> int | None:
    """Return the ID of the landing job of the agency, or None when it is missing or not visible."""
    name = agency_job_name(source_table)
    for job in ws.jobs.list(name=name):
        if job.job_id is not None:
            return int(job.job_id)
    return None


def job_parameters(mode: str, cfg: LandingConfigIn, source_table: str, checks: list[dict[str, Any]]) -> dict[str, str]:
    """Make the job parameters: the settings and the approved checks of one table."""
    config_json = json.dumps(
        {
            "silver_table": cfg.silver_table,
            "quarantine_table": cfg.quarantine_table,
            "load_mode": cfg.load_mode,
            "watermark_column": cfg.watermark_column,
        },
        separators=(",", ":"),
    )
    checks_json = json.dumps(checks, separators=(",", ":"))
    if len(config_json) + len(checks_json) > MAX_PARAMETER_CHARS:
        raise ValueError(
            f"The approved rules of {source_table} are too large for one job run "
            f"({len(checks_json)} characters, limit {MAX_PARAMETER_CHARS})."
        )
    return {"mode": mode, "only_table": source_table, "config_json": config_json, "checks_json": checks_json}


def start_agency_job(ws: WorkspaceClient, source_table: str, params: dict[str, str]) -> tuple[int, int]:
    """Start the agency landing job. Return (job_id, run_id)."""
    job_id = find_agency_job(ws, source_table)
    if job_id is None:
        raise LookupError(
            f"Job {agency_job_name(source_table)} is not found, or Kilnworks cannot start it. "
            f"Run: bash scripts/kilnworks-onboard-agency.sh {agency_catalog(source_table)} <profile>"
        )
    started = ws.jobs.run_now(job_id=job_id, job_parameters=params)
    return job_id, int(started.run_id or 0)


def start_access_check(
    ws: WorkspaceClient, store: LandingStore, source_table: str, cfg: LandingConfigIn, now: datetime
) -> str:
    """Start the agency job in check mode. Return a short message for the user."""
    key = check_key(source_table, cfg.silver_table, cfg.quarantine_table)
    try:
        _job_id, run_id = start_agency_job(ws, source_table, job_parameters("check", cfg, source_table, []))
    except LookupError as e:
        item = AccessCheckItem(name=f"Agency job {agency_job_name(source_table)}", ok=False, detail=str(e))
        store.set_check_result(source_table, key, CHECK_FAILED, [item], now)
        return str(e)
    store.set_check_started(source_table, key, str(run_id), now)
    scheduler_registry.notify_scheduler()  # short ticks until the check ends
    return "Access check started. It takes 1 to 3 minutes."


def _run_ended(run: Any) -> tuple[bool, str]:
    """Return (ended, result) of a job run."""
    state = run.state
    life_cycle = state.life_cycle_state.value if state and state.life_cycle_state else ""
    if life_cycle not in _RUN_ENDED_STATES:
        return False, ""
    return True, (state.result_state.value if state and state.result_state else life_cycle)


def _run_error_text(ws: WorkspaceClient, run: Any) -> str:
    """Return the error text of the first task of a run."""
    tasks = getattr(run, "tasks", None) or []
    if not tasks or tasks[0].run_id is None:
        return ""
    output = ws.jobs.get_run_output(int(tasks[0].run_id))
    return str(output.error or output.error_trace or "")


# --------------------------------------------------------------------------- user access check


_PERMISSION_SQLSTATES = {"42501"}
_NOT_FOUND_SQLSTATES = {"42P01"}
_PERMISSION_WORDS = ("PERMISSION_DENIED", "INSUFFICIENT_PERMISSIONS", "does not have", "not authorized")
_NOT_FOUND_WORDS = ("TABLE_OR_VIEW_NOT_FOUND", "cannot be found")


def _quote(fqn: str) -> str:
    """Quote a checked catalog.schema.table name for Databricks SQL."""
    return ".".join(f"`{part}`" for part in fqn.split("."))


def _is_permission_error(e: Exception) -> bool:
    state = getattr(e, "sqlstate", None)
    return state in _PERMISSION_SQLSTATES or any(w.lower() in str(e).lower() for w in _PERMISSION_WORDS)


def _is_not_found_error(e: Exception) -> bool:
    state = getattr(e, "sqlstate", None)
    return state in _NOT_FOUND_SQLSTATES or any(w.lower() in str(e).lower() for w in _NOT_FOUND_WORDS)


def check_user_access(user_sql: SqlExecutor, source_table: str, targets: list[str]) -> list[str]:
    """Check, as the signed-in user, that the user can read the source and write each target.

    Return the problems. An empty list means that the user has the access.
    The checks change no data: a SELECT with LIMIT 0, and EXPLAIN for the writes
    (Unity Catalog checks the privileges when it plans the statement).
    """
    problems: list[str] = []
    # Names are checked by _FQN_RE (letters, digits, "_" and "-" only), then quoted.
    source = _quote(source_table)
    try:
        user_sql.query(f"SELECT * FROM {source} LIMIT 0")  # nosec B608
    except Exception as e:
        if _is_permission_error(e) or _is_not_found_error(e):
            problems.append(f"You cannot read {source_table}.")
        else:
            problems.append(f"Kilnworks could not check read access on {source_table}: {e}")
        return problems
    for target in targets:
        quoted = _quote(target)
        try:
            user_sql.query(f"EXPLAIN INSERT INTO {quoted} SELECT * FROM {quoted} LIMIT 0")  # nosec B608
            continue
        except Exception as e:
            if _is_permission_error(e):
                problems.append(f"You cannot write to {target} (MODIFY is necessary).")
                continue
            if not _is_not_found_error(e):
                problems.append(f"Kilnworks could not check write access on {target}: {e}")
                continue
        # The table does not exist yet: the user must be able to create it in the schema.
        try:
            user_sql.query(f"EXPLAIN CREATE TABLE {quoted} AS SELECT * FROM {source} LIMIT 0")  # nosec B608
        except Exception as e:
            if _is_permission_error(e) or _is_not_found_error(e):
                problems.append(f"You cannot create {target} (USE SCHEMA and CREATE TABLE are necessary).")
            else:
                problems.append(f"Kilnworks could not check create access on {target}: {e}")
    return problems


def require_user_access(user_sql: SqlExecutor, source_table: str, cfg: LandingConfigIn) -> None:
    """Stop the request with 403 when the signed-in user does not have the data access."""
    problems = check_user_access(user_sql, source_table, [cfg.silver_table, cfg.quarantine_table])
    if problems:
        raise HTTPException(status_code=403, detail="Your access is not enough for this landing: " + " ".join(problems))


# --------------------------------------------------------------------------- Delta runs table and alerts


def ensure_runs_table(sql: SqlExecutor) -> str:
    """Create the Delta runs table when it is missing (kilnworks-deploy.sh normally creates it). Return its name."""
    table = runs_table_fqn(sql)
    sql.execute(_DELTA_DDL.format(table=table))
    return table


def runs_table_fqn(sql: SqlExecutor) -> str:
    """Quoted name of the runs table: <Studio catalog>.landing.kw_landing_runs."""
    return f"{sql.q(sql.catalog)}.{sql.q(RUNS_SCHEMA)}.{sql.q(RUNS_TABLE)}"


def runs_table_name() -> str:
    resources = rt.require_resources()
    return f"{resources.volume.catalog}.{RUNS_SCHEMA}.{RUNS_TABLE}"


def alert_query(runs_table: str, source_table: str) -> str:
    """SQL of the table alert: the result of the last landing run of the table."""
    return (
        # Bandit B608 reviewed: source table is checked by _FQN_RE (no quotes); SQL alerts take no bind parameters.
        "SELECT COALESCE(quarantine_rows, 0) + CASE WHEN status = 'Failed' THEN 1 ELSE 0 END AS issue_rows, "  # nosec B608
        "quarantine_rows, error_rows, warning_rows, status, end_time "
        f"FROM {runs_table} "
        f"WHERE source_table = '{source_table}' AND status <> 'Skipped' "
        "ORDER BY end_time DESC LIMIT 1"
    )


def build_alert(runs_table: str, source_table: str, emails: list[str], warehouse_id: str) -> sql_svc.AlertV2:
    return sql_svc.AlertV2(
        display_name=f"Kilnworks landing: {source_table}",
        query_text=alert_query(runs_table, source_table),
        warehouse_id=warehouse_id,
        custom_summary=f"Kilnworks: quarantine rows or a failed run for {source_table}",
        custom_description=(
            f"The Kilnworks landing pipeline put rows of {source_table} in quarantine, or the run failed. "
            "Open the table in Kilnworks to see the reasons."
        ),
        evaluation=sql_svc.AlertV2Evaluation(
            source=sql_svc.AlertV2OperandColumn(name="issue_rows"),
            comparison_operator=sql_svc.ComparisonOperator.GREATER_THAN,
            threshold=sql_svc.AlertV2Operand(value=sql_svc.AlertV2OperandValue(double_value=0)),
            empty_result_state=sql_svc.AlertEvaluationState.OK,
            notification=sql_svc.AlertV2Notification(
                notify_on_ok=False,
                # 1 = send an email at each check where the last run has issues (one check for each run).
                retrigger_seconds=1,
                subscriptions=[sql_svc.AlertV2Subscription(user_email=e) for e in emails],
            ),
        ),
        # The schedule is required by the API. It stays paused: Kilnworks checks the alert after each run.
        schedule=sql_svc.CronSchedule(
            quartz_cron_schedule=ALERT_CRON,
            timezone_id=ALERT_TIMEZONE,
            pause_status=sql_svc.SchedulePauseStatus.PAUSED,
        ),
    )


def sync_alert(
    ws: WorkspaceClient,
    runs_table: str,
    source_table: str,
    cfg: LandingConfigIn,
    alert_id: str | None,
    warehouse_id: str,
) -> tuple[str | None, str | None]:
    """Create, update or remove the SQL alert of one table. Return (alert_id, message)."""
    wanted = cfg.enabled and bool(cfg.alert_emails)
    if not wanted:
        if alert_id:
            try:
                ws.alerts_v2.trash_alert(alert_id)
            except Exception as e:  # the alert may already be gone
                logger.warning("Kilnworks: could not remove alert %s: %s", alert_id, e)
        return None, "No alert (landing is off or no email address)."
    alert = build_alert(runs_table, source_table, cfg.alert_emails, warehouse_id)
    if alert_id:
        try:
            ws.alerts_v2.update_alert(
                alert_id,
                alert,
                update_mask="display_name,query_text,warehouse_id,custom_summary,custom_description,evaluation,schedule",
            )
            return alert_id, "Alert updated."
        except Exception as e:  # fall through and make a new alert
            logger.warning("Kilnworks: could not update alert %s, making a new one: %s", alert_id, e)
    created = ws.alerts_v2.create_alert(alert)
    return created.id, "Alert created."


def check_alert_now(ws: WorkspaceClient, alert_id: str, warehouse_id: str, source_table: str) -> int:
    """Run the SQL alert of a table once, now (a one-time job run with an alert task). Return the run ID.

    The alert sends the email when the last landing run of the table has quarantine rows or failed.
    """
    started = ws.jobs.submit(
        run_name=f"Kilnworks alert: {source_table}",
        tasks=[
            jobs_svc.SubmitTask(
                task_key="kilnworks_alert",
                alert_task=jobs_svc.AlertTask(alert_id=alert_id, warehouse_id=warehouse_id),
            )
        ],
    )
    return int(started.run_id or 0)


# --------------------------------------------------------------------------- routes


def _store() -> LandingStore:
    pg = get_oltp_executor()
    if not isinstance(pg, PgExecutor):
        raise HTTPException(status_code=503, detail="Lakebase is not ready.")
    store = LandingStore(pg)
    try:
        store.ensure()
    except Exception as e:  # show the reason in the UI, not a bare 500
        logger.exception("Kilnworks: landing settings table is not ready")
        raise HTTPException(status_code=503, detail=f"Landing settings table is not ready: {e}") from e
    return store


def _saved_or_400(store: LandingStore, source: str) -> LandingConfigOut:
    saved = store.get(source)
    if saved is None or not saved.enabled:
        raise HTTPException(status_code=400, detail="Save the landing settings with Landing enabled first.")
    return saved


def _ready_or_409(saved: LandingConfigOut) -> None:
    if not saved.ready:
        raise HTTPException(
            status_code=409,
            detail=(
                f"The access check of {agency_runner_name(saved.source_table)} has not passed for these tables. "
                "Open the Landing tab, fix the access, and click Check again."
            ),
        )


@router.get(
    "/config",
    response_model=LandingConfigOut,
    operation_id="getLandingConfig",
    dependencies=[require_role(*_ALL_ROLES)],
)
def get_landing_config(
    source_table: Annotated[str, Query(description="Source table, catalog.schema.table")],
) -> LandingConfigOut:
    """Return the landing settings of a table, or the defaults when none are saved."""
    source = validate_source(source_table)
    saved = _store().get(source)
    return saved or default_config(source)


@router.put(
    "/config",
    response_model=LandingConfigOut,
    operation_id="saveLandingConfig",
    dependencies=[require_role(*_EDIT_ROLES)],
)
def save_landing_config(
    body: LandingConfigIn,
    source_table: Annotated[str, Query(description="Source table, catalog.schema.table")],
    sp_ws: Annotated[WorkspaceClient, Depends(get_sp_ws)],
    sp_sql: Annotated[SqlExecutor, Depends(get_sp_sql_executor)],
    user_sql: Annotated[SqlExecutor, Depends(get_obo_sql_executor)],
    email: Annotated[str, Depends(get_user_email)],
) -> LandingConfigOut:
    """Save the landing settings of a table, update the table alert, and start the access check.

    With Landing enabled, the signed-in user must be able to read the source and write the targets.
    """
    source = validate_source(source_table)
    cfg = validate_config(source, body)
    if cfg.enabled:
        require_user_access(user_sql, source, cfg)
    store = _store()
    previous = store.get(source)
    previous_alert = previous.alert_id if previous else None

    messages: list[str] = []
    alert_id = previous_alert
    try:
        runs_table = ensure_runs_table(sp_sql)
        alert_id, alert_message = sync_alert(
            sp_ws, runs_table, source, cfg, previous_alert, rt.require_resources().warehouse_id
        )
        if alert_message:
            messages.append(alert_message)
    except Exception as e:  # save the settings even when the alert fails
        logger.warning("Kilnworks: alert step failed for %s: %s", source, e, exc_info=True)
        messages.append(f"Settings saved, but the alert step failed: {e}")
    store.upsert(source, cfg, alert_id, email)

    if cfg.enabled:
        current = store.get(source)
        # A new check unless the check passed for these tables, or one runs now.
        if current is not None and current.check_status not in (CHECK_PASSED, CHECK_RUNNING):
            messages.append(start_access_check(sp_ws, store, source, cfg, datetime.now(timezone.utc)))

    saved = store.get(source) or default_config(source)
    saved.alert_message = " ".join(messages) or None
    logger.info("Kilnworks: landing settings saved for %s by %s", source, email)
    return saved


@router.post(
    "/check",
    response_model=LandingConfigOut,
    operation_id="checkLandingAccess",
    dependencies=[require_role(*_EDIT_ROLES)],
)
def check_landing_access(
    source_table: Annotated[str, Query(description="Source table, catalog.schema.table")],
    sp_ws: Annotated[WorkspaceClient, Depends(get_sp_ws)],
    email: Annotated[str, Depends(get_user_email)],
) -> LandingConfigOut:
    """Start the access check of the agency service principal again (job in check mode)."""
    source = validate_source(source_table)
    store = _store()
    saved = _saved_or_400(store, source)
    message = start_access_check(sp_ws, store, source, saved, datetime.now(timezone.utc))
    logger.info("Kilnworks: access check for %s started by %s", source, email)
    current = store.get(source) or saved
    current.alert_message = message
    return current


@router.post(
    "/run",
    response_model=LandingRunStartOut,
    operation_id="runLanding",
    dependencies=[require_role(*_EDIT_ROLES)],
)
def run_landing(
    source_table: Annotated[str, Query(description="Source table, catalog.schema.table")],
    sp_ws: Annotated[WorkspaceClient, Depends(get_sp_ws)],
    user_sql: Annotated[SqlExecutor, Depends(get_obo_sql_executor)],
    email: Annotated[str, Depends(get_user_email)],
) -> LandingRunStartOut:
    """Start the agency landing job now for one table.

    The signed-in user must have the data access, and the agency access check must have passed.
    """
    source = validate_source(source_table)
    store = _store()
    saved = _saved_or_400(store, source)
    _ready_or_409(saved)
    require_user_access(user_sql, source, saved)
    try:
        params = job_parameters("land", saved, source, store.approved_checks(source))
        job_id, run_id = start_agency_job(sp_ws, source, params)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:  # show the Databricks message to the user
        logger.warning("Kilnworks: could not start %s: %s", agency_job_name(source), e)
        raise HTTPException(status_code=502, detail=f"Could not start the landing job: {e}") from e
    store.record_start(source, datetime.now(timezone.utc), str(run_id), "Started (Run now)")
    scheduler_registry.notify_scheduler()  # short ticks until the run ends, then the alert check
    host = (sp_ws.config.host or "").rstrip("/")
    logger.info("Kilnworks: landing run %s started for %s by %s", run_id, source, email)
    return LandingRunStartOut(job_run_id=run_id, run_page_url=f"{host}/jobs/{job_id}/runs/{run_id}")


# --------------------------------------------------------------------------- landing schedules


def next_cron_run(cron: str, after: datetime, tz: str | None) -> datetime:
    """Return the next UTC time of *cron* after *after*, with the cron fields in time zone *tz*.

    Same cron rules as the Studio table schedules (5 fields: minute hour day month weekday).
    """
    from databricks_labs_dqx_app.backend.services.scheduler_service import SchedulerService

    return SchedulerService._compute_next_cron_run(cron, after, tz)  # noqa: SLF001 - reuse the Studio parser


def validate_schedule(body: LandingScheduleIn, default_tz: str, now: datetime) -> tuple[str, str, datetime]:
    """Check the cron and the time zone. Return (cron, time zone, next run in UTC)."""
    cron = " ".join(body.cron.split())
    tz = body.timezone.strip() or default_tz
    try:
        ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError) as e:
        raise HTTPException(status_code=400, detail=f"Unknown time zone: {tz}") from e
    try:
        next_run = next_cron_run(cron, now, tz)
    except Exception as e:  # any parse error is a bad cron
        raise HTTPException(status_code=400, detail=f"Schedule is not valid: {e}") from e
    return cron, tz, next_run


@router.get(
    "/schedules",
    response_model=list[LandingScheduleOut],
    operation_id="listLandingSchedules",
    dependencies=[require_role(*_ALL_ROLES)],
)
def list_landing_schedules() -> list[LandingScheduleOut]:
    """Return each table with saved landing settings, its readiness, and its landing schedule."""
    return _store().list_schedules()


@router.put(
    "/schedule",
    response_model=LandingScheduleOut,
    operation_id="saveLandingSchedule",
    dependencies=[require_role(*_EDIT_ROLES)],
)
def save_landing_schedule(
    body: LandingScheduleIn,
    source_table: Annotated[str, Query(description="Source table, catalog.schema.table")],
    user_sql: Annotated[SqlExecutor, Depends(get_obo_sql_executor)],
    email: Annotated[str, Depends(get_user_email)],
) -> LandingScheduleOut:
    """Set the landing schedule of a table.

    The table must have Landing enabled, the agency access check must have passed, and the
    signed-in user must have the data access.
    """
    source = validate_source(source_table)
    store = _store()
    saved = _saved_or_400(store, source)
    _ready_or_409(saved)
    require_user_access(user_sql, source, saved)
    cron, tz, next_run = validate_schedule(body, store.settings_time_zone(), datetime.now(timezone.utc))
    store.set_schedule(source, cron, tz, body.paused, next_run)
    scheduler_registry.notify_scheduler()
    logger.info("Kilnworks: landing schedule '%s' (%s) saved for %s by %s", cron, tz, source, email)
    return next(s for s in store.list_schedules() if s.source_table == source)


@router.delete(
    "/schedule",
    operation_id="deleteLandingSchedule",
    dependencies=[require_role(*_EDIT_ROLES)],
)
def delete_landing_schedule(
    source_table: Annotated[str, Query(description="Source table, catalog.schema.table")],
    email: Annotated[str, Depends(get_user_email)],
) -> dict[str, str]:
    """Remove the landing schedule of a table. The landing settings stay."""
    source = validate_source(source_table)
    _store().set_schedule(source, None, None, False, None)
    logger.info("Kilnworks: landing schedule removed for %s by %s", source, email)
    return {"status": "deleted", "source_table": source}


# --------------------------------------------------------------------------- scheduler tick


def tick_landing_schedules(ws: WorkspaceClient, now: datetime, store: LandingStore | None = None) -> int:
    """One scheduler tick for Kilnworks. Return the number of items that need the next tick.

    1. Start the landing run of each table whose schedule is due and whose access check passed.
    2. Record the result of access checks that ended.
    3. For each landing run that Kilnworks started and that has ended, check the table alert.

    The Studio scheduler loop calls this each tick (services/scheduler_service.py).
    A missed time (for example, the app was stopped) gives one run, then the schedule continues.
    """
    if store is None:
        pg = get_oltp_executor()
        if not isinstance(pg, PgExecutor):
            return 0
        store = LandingStore(pg)
    schedules = store.active_schedules()
    for source, cron, tz, next_run in schedules:
        try:
            if next_run is None:
                store.set_next_run(source, next_cron_run(cron, now, tz))
                continue
            due = next_run if next_run.tzinfo else next_run.replace(tzinfo=timezone.utc)
            if due > now:
                continue
            following = next_cron_run(cron, now, tz)
            start_scheduled_run(ws, store, source, now, following)
        except Exception:  # one bad schedule must not stop the others
            logger.exception("Kilnworks: landing schedule for %s failed", source)
    running = finish_access_checks(ws, store, now)
    running += check_finished_runs(ws, store)
    return len(schedules) + running


def start_scheduled_run(
    ws: WorkspaceClient, store: LandingStore, source: str, now: datetime, following: datetime
) -> None:
    """Start one scheduled landing run, or record why it did not start."""
    saved = store.get(source)
    if saved is None or not saved.ready:
        store.mark_fired(source, now, following, None, "Not started: the access check has not passed")
        logger.warning("Kilnworks: scheduled landing for %s not started: access check has not passed", source)
        return
    try:
        params = job_parameters("land", saved, source, store.approved_checks(source))
        _job_id, run_id = start_agency_job(ws, source, params)
        store.mark_fired(source, now, following, str(run_id), "Started")
        logger.info("Kilnworks: scheduled landing run %s started for %s", run_id, source)
    except Exception as e:  # record it, then wait for the next time
        store.mark_fired(source, now, following, None, f"Not started: {e}")
        logger.warning("Kilnworks: scheduled landing for %s did not start: %s", source, e)


def finish_access_checks(ws: WorkspaceClient, store: LandingStore, now: datetime) -> int:
    """Record the result of each access check run that has ended. Return the number still running."""
    still_running = 0
    runs_table = runs_table_name_or_default()
    for source, job_run_id, key, silver, quarantine in store.running_checks():
        try:
            run = ws.jobs.get_run(int(job_run_id))
            ended, result = _run_ended(run)
            if not ended:
                still_running += 1
                continue
            if result == "SUCCESS":
                items = passed_items(source, silver, quarantine, runs_table)
                store.set_check_result(source, key, CHECK_PASSED, items, now)
            else:
                items = parse_check_error(_run_error_text(ws, run) or f"The check run ended with {result}.")
                store.set_check_result(source, key, CHECK_FAILED, items, now)
        except Exception as e:  # record it, so the user sees why
            logger.warning("Kilnworks: could not read access check run %s of %s: %s", job_run_id, source, e)
            item = AccessCheckItem(name="Access check run", ok=False, detail=f"Kilnworks could not read the run: {e}")
            store.set_check_result(source, key, CHECK_FAILED, [item], now)
    return still_running


def runs_table_name_or_default() -> str:
    try:
        return runs_table_name()
    except RuntimeError:
        return f"{RUNS_SCHEMA}.{RUNS_TABLE}"


def check_finished_runs(ws: WorkspaceClient, store: LandingStore, warehouse_id: str | None = None) -> int:
    """For each started landing run that has ended: record the result, then check the table alert at once.

    Return the number of runs that are still running (the scheduler keeps a short tick for them).
    """
    still_running = 0
    for source, job_run_id, alert_id in store.unchecked_runs():
        try:
            run = ws.jobs.get_run(int(job_run_id))
            ended, result = _run_ended(run)
            if not ended:
                still_running += 1
                continue
            status = "Succeeded" if result == "SUCCESS" else f"Failed ({result})"
            if alert_id:
                wh = warehouse_id or rt.require_resources().warehouse_id
                check_alert_now(ws, alert_id, wh, source)
                status += ", alert checked"
            store.mark_checked(source, job_run_id, status)
        except Exception as e:  # record it, so one bad run does not block the others
            logger.warning("Kilnworks: could not check landing run %s of %s: %s", job_run_id, source, e)
            store.mark_checked(source, job_run_id, f"Alert not checked: {e}")
    return still_running


@router.get(
    "/runs",
    response_model=list[LandingRunOut],
    operation_id="listLandingRuns",
    dependencies=[require_role(*_ALL_ROLES)],
)
def list_landing_runs(
    source_table: Annotated[str, Query(description="Source table, catalog.schema.table")],
    sp_sql: Annotated[SqlExecutor, Depends(get_sp_sql_executor)],
) -> list[LandingRunOut]:
    """Return the last 10 landing runs of a table (newest first)."""
    source = validate_source(source_table)
    table = runs_table_fqn(sp_sql)
    try:
        rows = sp_sql.query_dicts(
            # Bandit B608 reviewed: source table is checked by _FQN_RE (no quotes); table name from the executor.
            "SELECT run_id, status, rows_read, silver_rows, quarantine_rows, error_rows, warning_rows, "  # nosec B608
            "last_value, message, CAST(start_time AS STRING) AS start_time, CAST(end_time AS STRING) AS end_time "
            f"FROM {table} WHERE source_table = '{source}' ORDER BY start_time DESC LIMIT 10"
        )
    except Exception as e:  # no runs table yet means no runs
        logger.info("Kilnworks: no landing runs for %s: %s", source, e)
        return []
    return [LandingRunOut(**{k: _num(k, v) for k, v in row.items()}) for row in rows]


def _num(key: str, value: Any) -> Any:
    if value is None or key not in {"rows_read", "silver_rows", "quarantine_rows", "error_rows", "warning_rows"}:
        return value
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _ts_text(value: Any) -> str | None:
    if value is None or value == "":
        return None
    return value.isoformat() if isinstance(value, datetime) else str(value)
