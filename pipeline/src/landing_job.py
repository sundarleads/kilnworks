"""Kilnworks landing job for one agency (Yougasundar Panneer Selvam, 18 Oct 2026). Built on Databricks Labs DQX.

Each agency has its own job, kilnworks-landing-<catalog>. It runs as the agency service
principal kilnworks-runner-<catalog>, which has access to that agency catalog only.
Kilnworks starts the job for one table and gives it the landing settings and the
approved checks as job parameters. So the job needs no access to Lakebase.

Mode "check": test the access of the agency service principal. No data changes.
Mode "land":
1. Read the bronze rows (all rows, or only new rows by column).
2. Apply the approved checks with the DQX engine.
3. Write good rows to silver and bad rows to quarantine (with _errors and _warnings).
4. Write one row to <catalog>.<schema>.kw_landing_runs.

Spec: kilnworks/spec/kilnworks-v1.md, section 7.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import sys
import uuid
from datetime import UTC, datetime

from databricks.labs.dqx.engine import DQEngine
from databricks.sdk import WorkspaceClient
from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F

# Folder of landing_core.py. Deploy step 10 copies the code there (see kilnworks-deploy.sh).
DEFAULT_CODE_DIR = "/Workspace/Shared/kilnworks/pipeline/files/src"


def code_dirs() -> list[str]:
    """Folders that can hold landing_core.py, first match first.

    A serverless spark_python_task does not define __file__ (found in the workspace test,
    18 Oct 2026: "NameError: name '__file__' is not defined"). So the job also tries the
    script path in sys.argv[0] and the fixed deploy folder.
    """
    dirs: list[str] = []
    with contextlib.suppress(NameError):
        dirs.append(os.path.dirname(os.path.abspath(__file__)))
    arg0 = sys.argv[0] if sys.argv else ""
    if arg0.endswith(".py"):
        dirs.append(os.path.dirname(os.path.abspath(arg0)))
    dirs.append(DEFAULT_CODE_DIR)
    return [d for i, d in enumerate(dirs) if d and d not in dirs[:i]]


for _dir in reversed(code_dirs()):
    if os.path.isfile(os.path.join(_dir, "landing_core.py")) and _dir not in sys.path:
        sys.path.insert(0, _dir)

# landing_core is found only after the sys.path change above, so this import comes last.
from landing_core import (  # noqa: E402
    MODES,
    SCHEMA_RE,
    STATUS_FAILED,
    STATUS_SKIPPED,
    STATUS_SUCCEEDED,
    LandingConfig,
    check_message,
    parse_request,
    run_record,
)

RUNS_TABLE = "kw_landing_runs"


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Kilnworks landing job")
    p.add_argument("--studio-catalog", required=True)
    # Schema of the runs table: <catalog>.landing (the name of the option is kept for older jobs).
    p.add_argument("--studio-schema", required=True)
    p.add_argument("--mode", default="land")
    p.add_argument("--only-table", default="")
    p.add_argument("--config-json", default="{}")
    p.add_argument("--checks-json", default="[]")
    args = p.parse_args()
    for value in (args.studio_catalog, args.studio_schema):
        if not SCHEMA_RE.fullmatch(value):
            raise ValueError(f"Not a valid name: {value}")
    if args.mode not in MODES:
        raise ValueError(f"Unknown mode: {args.mode}")
    return args


def quote(fqn: str) -> str:
    """Quote a checked catalog.schema.table name (parse_config permits no backticks)."""
    return ".".join(f"`{part}`" for part in fqn.split("."))


# --------------------------------------------------------------------------- access check


def _try(results: list[dict], name: str, action) -> None:
    try:
        action()
        results.append({"name": name, "ok": True, "detail": ""})
    except Exception as e:  # record each failure, then test the next item
        results.append({"name": name, "ok": False, "detail": f"{type(e).__name__}: {str(e)[:300]}"})


def access_check(spark: SparkSession, cfg: LandingConfig, runs_table: str, run_id: str) -> list[dict]:
    """Test, as this job identity, each access that landing needs. No data changes.

    Writes are tested with INSERT of zero rows. A missing target table is tested with
    CREATE TABLE and DROP TABLE of a temporary table in the same schema.
    """
    results: list[dict] = []
    _try(results, f"Read {cfg.source_table}", lambda: spark.table(cfg.source_table).limit(0).collect())
    for label, target in (("silver", cfg.silver_table), ("quarantine", cfg.quarantine_table)):
        if spark.catalog.tableExists(target):
            _try(
                results,
                f"Write {label} table {target}",
                # Bandit B608 reviewed: names are checked by parse_config (no quotes), then quoted.
                lambda t=target: spark.sql(f"INSERT INTO {quote(t)} SELECT * FROM {quote(t)} WHERE 1 = 0"),  # noqa: S608  # nosec B608
            )
        else:
            schema = ".".join(target.split(".")[:2])
            probe = f"{schema}._kilnworks_access_check_{run_id}"

            def create_and_drop(p: str = probe) -> None:
                spark.sql(f"CREATE TABLE {quote(p)} (probe INT)")
                spark.sql(f"DROP TABLE {quote(p)}")

            _try(results, f"Create {label} table in {schema}", create_and_drop)
    _try(
        results,
        f"Write runs table {runs_table}",
        # Bandit B608 reviewed: runs table name is checked by parse_args (SCHEMA_RE), then quoted.
        lambda: spark.sql(f"INSERT INTO {quote(runs_table)} SELECT * FROM {quote(runs_table)} WHERE 1 = 0"),  # noqa: S608  # nosec B608
    )
    return results


# --------------------------------------------------------------------------- landing


def last_value(spark: SparkSession, runs_table: str, cfg: LandingConfig) -> str | None:
    """Return the last processed value of the column from the last successful run."""
    rows = (
        spark.table(runs_table)
        .where(
            (F.col("source_table") == cfg.source_table)
            & (F.col("status") == STATUS_SUCCEEDED)
            & (F.col("watermark_column") == cfg.watermark_column)
            & F.col("last_value").isNotNull()
        )
        .orderBy(F.col("end_time").desc())
        .select("last_value")
        .limit(1)
        .collect()
    )
    return rows[0]["last_value"] if rows else None


def read_bronze(spark: SparkSession, cfg: LandingConfig, previous: str | None) -> DataFrame:
    df = spark.table(cfg.source_table)
    if cfg.incremental and previous is not None:
        column_type = df.schema[cfg.watermark_column].dataType
        df = df.where(F.col(cfg.watermark_column) > F.lit(previous).cast(column_type))
    return df


def write(df: DataFrame, table: str, append: bool) -> None:
    writer = df.write.format("delta").option("mergeSchema", "true")
    if append:
        writer.mode("append").saveAsTable(table)
    else:
        writer.mode("overwrite").option("overwriteSchema", "true").saveAsTable(table)


def land_table(
    spark: SparkSession, engine: DQEngine, cfg: LandingConfig, checks: list[dict], run_id: str, runs_table: str
) -> dict:
    if not checks:
        return run_record(run_id=run_id, cfg=cfg, status=STATUS_SKIPPED, message="No approved rules")
    status = engine.validate_checks(checks)
    if status.has_errors:
        raise ValueError(f"Approved checks are not valid: {status.errors}")

    previous = last_value(spark, runs_table, cfg) if cfg.incremental else None
    bronze = read_bronze(spark, cfg, previous)
    rows_read = bronze.count()
    new_last = previous
    if cfg.incremental and rows_read > 0:
        top = bronze.agg(F.max(cfg.watermark_column).alias("v")).collect()[0]["v"]
        new_last = None if top is None else str(top)
    if cfg.incremental and rows_read == 0:
        return run_record(run_id=run_id, cfg=cfg, status=STATUS_SUCCEEDED, message="No new rows", last_value=previous)

    silver_df, quarantine_df = engine.apply_checks_by_metadata_and_split(bronze, checks)
    quarantine_df = quarantine_df.withColumn("_kw_run_id", F.lit(run_id)).withColumn(
        "_kw_loaded_at", F.current_timestamp()
    )
    write(silver_df, cfg.silver_table, append=cfg.incremental)
    write(quarantine_df, cfg.quarantine_table, append=cfg.incremental)

    if cfg.incremental:
        landed_quarantine = spark.table(cfg.quarantine_table).where(F.col("_kw_run_id") == run_id)
        silver_rows = silver_df.count()
    else:
        landed_quarantine = spark.table(cfg.quarantine_table)
        silver_rows = spark.table(cfg.silver_table).count()
    has_errors = F.coalesce(F.size("_errors"), F.lit(0)) > 0
    counts = {
        "rows_read": rows_read,
        "silver_rows": silver_rows,
        "quarantine_rows": landed_quarantine.count(),
        "error_rows": landed_quarantine.where(has_errors).count(),
        "warning_rows": landed_quarantine.where(~has_errors).count(),
    }
    return run_record(
        run_id=run_id,
        cfg=cfg,
        status=STATUS_SUCCEEDED,
        last_value=new_last,
        counts=counts,
        message=f"{len(checks)} approved checks",
    )


def append_run(spark: SparkSession, runs_table: str, record: dict) -> None:
    schema = spark.table(runs_table).schema
    row_values = tuple(record.get(field.name) for field in schema.fields)
    spark.createDataFrame([row_values], schema=schema).write.mode("append").saveAsTable(runs_table)


def main() -> None:
    args = parse_args()
    cfg, checks = parse_request(args.only_table, args.config_json, args.checks_json)
    spark = SparkSession.builder.getOrCreate()
    runs_table = f"{args.studio_catalog}.{args.studio_schema}.{RUNS_TABLE}"
    run_id = os.environ.get("DATABRICKS_JOB_RUN_ID") or uuid.uuid4().hex[:16]

    if args.mode == "check":
        results = access_check(spark, cfg, runs_table, uuid.uuid4().hex[:12])
        for r in results:
            print(("OK   " if r["ok"] else "MISS ") + r["name"] + (f" ({r['detail']})" if r["detail"] else ""))
        if not all(r["ok"] for r in results):
            raise RuntimeError(check_message(results))
        print("Kilnworks access check passed.")
        return

    engine = DQEngine(WorkspaceClient())
    start = datetime.now(UTC)
    try:
        record = land_table(spark, engine, cfg, checks, run_id, runs_table)
    except Exception as e:  # record the failure, then fail the run
        record = run_record(run_id=run_id, cfg=cfg, status=STATUS_FAILED, message=f"{type(e).__name__}: {e}")
    record["start_time"] = start
    record["end_time"] = datetime.now(UTC)
    append_run(spark, runs_table, record)
    print(
        f"{record['status']} {cfg.source_table}: read={record['rows_read']} silver={record['silver_rows']} "
        f"quarantine={record['quarantine_rows']} {record['message']}"
    )
    if record["status"] == STATUS_FAILED:
        raise RuntimeError(f"Kilnworks landing failed for {cfg.source_table}: {record['message']}")


if __name__ == "__main__":
    main()
