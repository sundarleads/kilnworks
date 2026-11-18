# Kilnworks guide

## Purpose

Kilnworks gives governed data quality for agency data on Databricks.

An agency lands raw data in a bronze table. Kilnworks checks the data with rules that a data owner approved. Rows that pass go to a silver table. Rows that fail go to a quarantine table, with the reason. Kilnworks then sends an alert to the team.

Kilnworks is built on Databricks Labs DQX and DQX Studio (release `studio-v0.1.0`). DQX Studio gives rule authoring, profiling, approval and results. Kilnworks adds:

- the Landing tab and the landing pipeline (bronze to silver and quarantine)
- landing schedules and one time zone setting for all schedules
- alerts after each landing run
- the AI model service choice from any catalog and schema
- Singapore rules in the Marketplace packs, with "New" markers
- one deploy script and one agency onboard script

## Who uses it

| User | Tasks |
|---|---|
| Rule author (data steward) | Profiles tables, writes rules, applies rules, submits them for review, sets the Landing tab |
| Rule approver (data owner) | Approves or rejects rules and tables |
| Agency data team | Uses clean data in silver and bad data in quarantine, and gets an alert after each run |
| Platform team | Installs Kilnworks with one command and onboards each agency with one command |

## How it works

1. The platform team runs `scripts/kilnworks-deploy.sh`. The script makes the catalog, the service principals and the grants, and deploys the Studio app and the landing code.
2. The platform team runs `scripts/kilnworks-onboard-agency.sh` for each agency catalog. The script makes the agency service principal and the agency landing job.
3. The rule author adds a bronze table, profiles it, writes rules and submits them. The approver approves the rules.
4. The rule author opens the Landing tab of the table. The author sets the silver table, the quarantine table, the new rows mode and the alert emails.
5. Kilnworks checks the access of the user with the login of the user. Then it starts an access check of the agency service principal. The Agency access panel shows the result.
6. The rule author clicks **Run now**, or sets a landing schedule.
7. Kilnworks reads the approved checks from Lakebase and starts the agency landing job with the checks and the settings as job parameters.
8. The job reads the bronze rows (all rows, or only the new rows by column). It applies the checks with the DQX engine.
9. The job writes good rows to silver and bad rows to quarantine. It writes one row to the runs table.
10. When the run ends, Kilnworks records the result and checks the SQL alert of the table. The alert sends an email when the run put rows in quarantine or failed.

| Rule level | Result |
|---|---|
| Error | The row goes to quarantine only. |
| Warning only | The row goes to silver. A copy goes to quarantine with the warnings. |

Severity sets the level: Low and Medium give a warning, High and Critical give an error. An admin can change this map in the Studio settings.

## What it creates

| Object | Name |
|---|---|
| Databricks App | `kilnworks-studio` |
| Lakebase project | `kilnworks-db`. Studio state, landing settings, schedules and access check results (`studio.kw_landing_settings`). |
| Catalog | `kilnworks`. Schema `studio` (Studio results) and schema `landing` (runs table `kw_landing_runs`). |
| Job | `kilnworks-studio-task-runner` (Studio profiling and check runs) |
| Jobs | `kilnworks-landing-<catalog>`, one for each agency catalog |
| Service principals | The app service principal, `kilnworks_runner_sp` (Studio task runner), `kilnworks-runner-<catalog>` (one for each agency), `kilnworks_owner_sp` (owner of the catalog and the runs table) |
| Lakebase group role | `kilnworks_studio_owner`. It owns the Studio objects. The app is a member. |
| Agency schemas | `<catalog>.bronze`, `<catalog>.silver`, `<catalog>.quarantine` (the onboard script makes them when they are missing) |
| Silver and quarantine tables | Made by the landing job at the first run. Quarantine has the bronze columns plus `_errors`, `_warnings`, `_kw_run_id` and `_kw_loaded_at`. |
| SQL alert | `Kilnworks landing: <table>`, one for each table with alert emails |
| Workspace folders | `/Workspace/Shared/kilnworks/studio` and `/Workspace/Shared/kilnworks/pipeline` |

## Databricks features it uses

| Feature | Use |
|---|---|
| Databricks Apps | The Studio app, with user authorisation |
| Lakebase | The Studio state and the landing settings |
| Unity Catalog | Catalogs, schemas, grants, service principal ownership |
| Lakeflow Jobs on serverless compute | The Studio task runner and the agency landing jobs |
| Databricks Labs DQX | The DQX engine (`apply_checks_by_metadata_and_split`) in the landing job |
| SQL warehouse | The app, the dashboard and the SQL alerts. Kilnworks uses an existing warehouse. |
| Databricks SQL alerts | One alert for each table |
| Declarative Automation Bundles | The Studio bundle and the landing code bundle |
| Model serving | The AI features of Studio. Default `system.ai`, or model services in another schema. |

## Security

1. A user sees, profiles and tests only the tables that the user can read in Unity Catalog.
2. Only approved rules run in the landing pipeline.
3. Each agency catalog has its own landing job and service principal. That service principal can read bronze, and read, write and create tables in silver and quarantine, in its own catalog only. It has no Lakebase access.
4. A user can save the Landing tab, click Run now or set a landing schedule only with the correct access. The user must be able to read the source and write the targets. Kilnworks checks this with the login of the user.
5. Run now and landing schedules stay off until the access check of the agency service principal passed. The API and the scheduler also block them.
6. No person owns the Kilnworks catalog or a Kilnworks table. A service principal owns the catalog. The deploying user gets MANAGE.
7. No API key goes into a file, a log or the bundle state.

## Limits

| Item | Limit |
|---|---|
| Rules for one table | 9,000 characters (job parameter) |
| Runs for one agency | One run at a time. Other runs wait in the queue. |
| Landing schedules | One for each table. The schedules run inside the app. When the app stops, the schedules stop. On Free Edition the app stops after 24 hours. |
| Alerts | A run that a user starts from the Jobs page, not from Kilnworks, does not check the alert. |
| Scope | Kilnworks does not ingest data from source systems into bronze. It does not repair quarantined rows. |
| Landing job packages | The job installs `databricks-labs-dqx` 0.16.0 from PyPI. |
| Deploy source check | Step 1 of the deploy script needs `dqx/` as a Git repository on branch `kilnworks`. Refer to [setup.md](setup.md), section 4. |

The full design is in [spec/kilnworks-v1.md](../spec/kilnworks-v1.md).
