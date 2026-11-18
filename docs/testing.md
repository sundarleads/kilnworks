# Kilnworks testing

This document tells what the tests check and how to run them.

1. To run all checks, run `bash scripts/check.sh`.
2. To also run the full DQX Studio backend suite, run `bash scripts/check.sh full`.

The script stops at the first failure. Git does not keep the folder `tests/results/`.

## 1. Automatic tests

| Area | File | What the tests check |
|---|---|---|
| Pipeline helpers | `tests/unit/test_landing_core.py` | Job parameters (settings and rules from the app), bad names refused, access check result text. |
| Landing API | `dqx/app/tests/test_kilnworks_landing.py` | Default silver and quarantine names. Name, column and email checks. SQL alert text and shape (last run only, schedule paused, one email for each bad run). Alert create, update, remove, and a new alert when the update fails. Alert check just after a run ends: only ended runs, the result is recorded, a missing run does not stop the others. Run now passes `only_table`, and stops when the job is missing. Schedule time zones: 06:00 SGT is 22:00 UTC. A schedule without a time zone takes the Settings time zone. Bad cron and bad time zone are refused. The scheduler starts only due schedules, records "Not started" with the reason, and one bad schedule does not stop the others. Settings table: a new table has all columns and needs no ALTER; only missing columns are added; an owner problem gives a clear message. Agency jobs: names, job parameters, too many rules refused, missing job names the onboard command. User access check: read, write and create tests with the user's login (SELECT LIMIT 0 and EXPLAIN only), 403 and 409 answers. Access check of the agency service principal: pass and fail results, error text parsed into lines. Scheduler: a schedule without a passed check does not start. |
| AI model picker | `dqx/app/tests/test_kilnworks_model_services.py` | Default schema `system.ai`. Own schema with the signed-in admin first, then the app. Empty list on errors. Bad schema text is refused. |
| UI helpers | `dqx/app/src/databricks_labs_dqx_app/ui/lib/kilnworks/landing.test.ts` | New-rows column types, email list split, three-part table names, readiness text of the Agency access panel. |
| Landing job start | `tests/unit/test_landing_job_bootstrap.py` | The job starts without `__file__` (serverless), with the script path or the deploy folder. |
| Lakebase owner script | `tests/unit/test_lakebase_owner.py` | Only the deploying user's objects move, the schema first. Objects of the app stay with the app. The SQL uses fixed keywords and quoted names (a name with quotes and `;` stays one name). |
| Lakebase owner script on PostgreSQL | `tests/lakebase/test_lakebase_owner_pg.py` (needs `KILNWORKS_PG_TEST_DSN`, PostgreSQL 16 or later) | The failure case: the app makes its objects, its role is deleted and made again, and the app cannot change its tables. After the script runs, the app can ALTER, CREATE, GRANT and DROP SCHEMA. A second run of the script changes nothing. It stops when the app role is missing, and it reports objects of another person. |
| Permission scenarios | `tests/scenarios/test_permission_scenarios.py` with `tests/scenarios/uc_emulator.py` | The deploy and onboard scripts run against an emulator that checks permissions as Unity Catalog does (owners, grants, inheritance, MANAGE, the DQX bundle that resets the Studio schema grants). 14 scenarios: new workspace end to end, a second deploy when `kilnworks_owner_sp` owns the landing schema, a runs table in schema `studio` that moves to schema `landing`, deploy and onboard again, second admin with and without MANAGE, agency catalog of another owner, missing catalog, onboard before deploy, wrong warehouse, AI schema of the user and of another owner, missing role on the agency service principal. Each checks the exit code, the message and the final access of each identity. |
| Scripts (dry run) | `scripts/kilnworks-onboard-agency.sh`, `scripts/kilnworks-deploy.sh` with a stub of the Databricks CLI | All steps run in order; deploy stops when the plan recreates a Lakebase role, and when the Lakebase owner step fails; missing access gives exit 3 with MISSING lines; the "Service Principal: User" check runs just after the service principal is made: a missing role gives exit 2 with the clicks before the build or the grants, the rule-set API gives the role when `KILNWORKS_ACCOUNT_ID` is set (other grants stay, the etag is sent), and other errors give exit 1; a bad catalog name is refused. |
| Singapore Marketplace rules | `tests/marketplace/test_sg_rules_spark.py` (needs Java) | Each Singapore rule runs with good and bad values on a local Spark session, with ANSI mode on and off. The checksum rules (NRIC/FIN, UEN, vehicle plate) are compared with Python references. The quoted list rules of the other regions run too. |
| Shell scripts | shellcheck (warning level) | `scripts/*.sh`, `scripts/lib/*.sh`, `demo-data/load.sh` |
| Changed DQX tests | `test_bundle_*.py`, `test_model_services_route.py`, `test_marketplace_packs.py`, `SetupGate.test.tsx`, `header.test.ts`, `marketplace-selection.test.ts` | Updated for the Kilnworks changes: existing warehouse, product name, model list arguments, Singapore rules, "New" markers. |
| DQX Studio suite | `dqx/app/tests/`, `bun test` | All DQX Studio tests still pass with the Kilnworks changes. |

## 2. Static checks

| Check | Tool | Scope |
|---|---|---|
| Lint | ruff | Kilnworks Python code (rules E, F, W, I, B, S, UP, N, C4, SIM, RUF outside `dqx/`; DQX rules inside `dqx/app`) |
| Format | ruff format, prettier (width 120) | New and changed files |
| Types | basedpyright (`--level error`), TypeScript `tsc -b` | Changed backend files, whole UI |
| Security | bandit 1.8.6, all severities | Kilnworks Python code. Each `nosec` has a reason in the line above it. |

## 3. Workspace tests (manual, after deploy)

1. Do the acceptance tests T1 to T16 in [spec/kilnworks-v1.md](../spec/kilnworks-v1.md), section 13.
2. Optional: import `tests/integration/gate3_load_rules_test.py` as a notebook and run it on serverless compute. It checks that the approved Studio rules load from Lakebase and split a bronze table into silver and quarantine.
