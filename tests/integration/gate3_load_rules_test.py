# Databricks notebook source
# MAGIC %md
# MAGIC # Kilnworks Gate 3 test: load approved Studio rules, write silver and quarantine
# MAGIC Built on Databricks Labs DQX. Made by Yougasundar Panneer Selvam. Synthetic data only (Community Grants Office, fictional).
# MAGIC
# MAGIC | Test | Question |
# MAGIC |---|---|
# MAGIC | A | Does the standard DQX loader (`LakebaseChecksStorageConfig`) read `dq_rules_core` from the Studio Lakebase project? |
# MAGIC | B | Does a small Kilnworks loader (new Lakebase API, `ws.postgres`) read it? |
# MAGIC | C | Do the loaded rules split the bronze table into silver and quarantine? |
# MAGIC
# MAGIC Run on serverless compute. Run the cells in order.

# COMMAND ----------

# MAGIC %pip install -q databricks-labs-dqx==0.16.0 "psycopg[binary]>=3.1" psycopg2-binary
# MAGIC %restart_python

# COMMAND ----------

# Settings. They match dqx-overrides/target.kilnworks.yml.
LAKEBASE_PROJECT = "kilnworks-db"
LAKEBASE_ENDPOINT = "projects/kilnworks-db/branches/dqx/endpoints/primary"
LAKEBASE_DATABASE = "databricks_postgres"
STUDIO_SCHEMA = "studio"
SOURCE_TABLE = "community_grants.bronze.applicants"
SILVER_TABLE = "community_grants.silver.applicants"
QUARANTINE_TABLE = "community_grants.quarantine.applicants"

from databricks.labs.dqx.engine import DQEngine
from databricks.sdk import WorkspaceClient

ws = WorkspaceClient()
engine = DQEngine(ws)
print("User:", ws.current_user.me().user_name)

# COMMAND ----------

# MAGIC %md
# MAGIC ## Test A: standard DQX loader
# MAGIC Expected risk: the loader uses the older Lakebase instance API (`ws.database`). Studio made a Lakebase project (`ws.postgres`).

# COMMAND ----------

from databricks.labs.dqx.config import LakebaseChecksStorageConfig

try:
    checks_a = engine.load_checks(
        config=LakebaseChecksStorageConfig(
            location=f"{LAKEBASE_DATABASE}.{STUDIO_SCHEMA}.dq_rules_core",
            instance_name=LAKEBASE_PROJECT,
            run_config_name=SOURCE_TABLE,
        )
    )
    print(f"TEST A PASSED: {len(checks_a)} checks loaded")
    for c in checks_a:
        print(" ", c.get("name"), c.get("criticality"), c["check"]["function"])
except Exception as e:
    checks_a = None
    print("TEST A FAILED:", type(e).__name__, str(e)[:500])

# COMMAND ----------

# MAGIC %md
# MAGIC ## Test B: Kilnworks loader (new Lakebase API)
# MAGIC Same method as Studio itself (`pg_executor.py`): get the endpoint host, make an OAuth token, read the view.

# COMMAND ----------

import json

import psycopg


def load_approved_checks(table_fqn: str) -> list[dict]:
    """Read the approved Studio rules for one table from dq_rules_core."""
    endpoint = ws.postgres.get_endpoint(name=LAKEBASE_ENDPOINT)
    host = endpoint.status.hosts.host
    token = ws.postgres.generate_database_credential(endpoint=LAKEBASE_ENDPOINT).token
    user = ws.current_user.me().user_name
    sql = (
        f'SELECT name, criticality, "check", filter, user_metadata '
        f"FROM {STUDIO_SCHEMA}.dq_rules_core WHERE run_config_name = %s ORDER BY name"
    )
    with psycopg.connect(
        host=host, port=5432, dbname=LAKEBASE_DATABASE, user=user, password=token, sslmode="require"
    ) as conn:
        rows = conn.execute(sql, (table_fqn,)).fetchall()
    checks = []
    for name, criticality, check, row_filter, user_metadata in rows:
        item = {
            "name": name,
            "criticality": criticality,
            "check": check if isinstance(check, dict) else json.loads(check),
        }
        if row_filter:
            item["filter"] = row_filter
        if user_metadata:
            item["user_metadata"] = user_metadata if isinstance(user_metadata, dict) else json.loads(user_metadata)
        checks.append(item)
    return checks


try:
    checks_b = load_approved_checks(SOURCE_TABLE)
    print(f"TEST B: {len(checks_b)} checks loaded")
    for c in checks_b:
        print(" ", c["name"], c["criticality"], c["check"]["function"], c["check"].get("arguments"))
    status = engine.validate_checks(checks_b)
    print("Valid DQX checks:", not status.has_errors, status.errors if status.has_errors else "")
except Exception as e:
    checks_b = None
    print("TEST B FAILED:", type(e).__name__, str(e)[:500])

# COMMAND ----------

# MAGIC %md
# MAGIC ## Test C: split bronze into silver and quarantine
# MAGIC - Error rows go to quarantine only.
# MAGIC - Warning rows go to silver, and also to quarantine (with the warning).

# COMMAND ----------

checks = checks_a or checks_b
assert checks, "No rules loaded. Stop here and send the output of Test A and Test B."

bronze = spark.table(SOURCE_TABLE)
silver_df, quarantine_df = engine.apply_checks_by_metadata_and_split(bronze, checks)

silver_df.write.mode("overwrite").option("overwriteSchema", "true").saveAsTable(SILVER_TABLE)
quarantine_df.write.mode("overwrite").option("overwriteSchema", "true").saveAsTable(QUARANTINE_TABLE)

print("Bronze rows:    ", bronze.count())
print("Silver rows:    ", spark.table(SILVER_TABLE).count())
print("Quarantine rows:", spark.table(QUARANTINE_TABLE).count())

# COMMAND ----------

display(
    spark.sql(f"""
  SELECT applicant_id, nric, residency_status, requested_amount,
         transform(_errors, e -> e.message)   AS error_reasons,
         transform(_warnings, w -> w.message) AS warning_reasons
  FROM {QUARANTINE_TABLE}
  ORDER BY applicant_id
""")
)
