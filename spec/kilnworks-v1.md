# Kilnworks specification, version 1

Governed data quality for agency data. Writing standard: ASD-STE100, British spelling.
This file shows the current design only.

## 1. Purpose

An agency lands raw data in a bronze table. Kilnworks checks the data with rules that a data owner approved. Rows that pass go to a silver table. Rows that fail go to a quarantine table, with the reason. Kilnworks then tells the team.

Kilnworks is built on Databricks Labs DQX and DQX Studio (release `studio-v0.1.0`). DQX Studio gives rule authoring, profiling, approval and results. Kilnworks adds the landing configuration, the landing pipeline, the alerts, the model service choice and Singapore rules in the Marketplace packs.

## 2. Users

| User | Need |
|---|---|
| Rule author (data steward) | Profile tables, write rules, apply rules, submit for review |
| Rule approver (data owner) | Approve or reject rules and tables |
| Agency data team | Clean data in silver, bad data in quarantine with reasons, an alert after each run |
| Platform team | Install with one command, onboard an agency with one command |

## 3. Scope

In scope:
- DQX Studio features: rules registry, profiling, apply rules, review and approve, results, schedules.
- Landing tab on each table page (section 6).
- Landing pipeline: new rows only, silver and quarantine (section 7).
- Landing schedules on the Schedules page, one for each table (section 7.1).
- One time zone setting for the screens and all schedules (section 7.2).
- Alerts after each landing run (section 8).
- AI model choice from any catalog and schema (section 9).
- Deploy script and agency onboard script (section 10).
- Singapore rules in the DQX Studio Marketplace packs, with the region tags `apac` and `singapore`. Rules that were added in the last 90 days have a "New" marker.

Not in scope:
- Ingestion from source systems into bronze.
- Repair of quarantined rows.

## 4. Rules

| ID | Rule |
|---|---|
| R1 | Only approved rules run in the landing pipeline. |
| R2 | A row with an error goes to quarantine only. A row with only warnings goes to silver, and a copy goes to quarantine with the warnings. |
| R3 | Severity sets the level: Low and Medium give a warning, High and Critical give an error. An admin can change this map in Studio settings. |
| R4 | A user sees, profiles and tests only the tables that the user can read in Unity Catalog. |
| R5 | Each agency catalog has its own landing job and service principal (`kilnworks-runner-<catalog>`). That service principal has access to its own catalog only, at schema level: read bronze; read, write and create tables in silver and quarantine. It has no Lakebase access. |
| R5a | A user can save the Landing tab, click Run now, or set a landing schedule only when the user can read the source and write the targets. Kilnworks checks this with the user's own login. |
| R5b | Run now and landing schedules stay off until the access check of the agency service principal passed for the current table names. The API and the scheduler block it too, not only the buttons. |
| R5c | No person owns a Kilnworks table. In Lakebase, the app service principal or the group role `kilnworks_studio_owner` (no login) owns the Studio objects. The app is a member of that group role, so it can change all Studio tables. `kilnworks_owner_sp` owns the runs table. |
| R6 | No person owns the Kilnworks catalog. The owner is a service principal. The deploying user gets MANAGE. |
| R7 | Each changed DQX code file has a notice at the top that tells what changed. `docs/dqx-changes.md` lists all changes. The DQX licence and NOTICE files stay. |
| R8 | No API key goes into a file, a log or the bundle state. |

## 5. Architecture

| Part | What it is |
|---|---|
| Studio app `kilnworks-studio` | DQX Studio with Kilnworks changes. Databricks App. |
| Lakebase project `kilnworks-db` | Studio state: rules, approvals, roles, settings. Kilnworks landing settings, schedules and access check results (`studio.kw_landing_settings`). |
| Catalog `kilnworks` | Studio results (schema `studio`): runs, metrics, profiles. Kilnworks landing runs in their own schema (`landing.kw_landing_runs`). The DQX bundle sets the grants of schema `studio` at each deploy, so Kilnworks does not put objects there that other identities must reach. |
| Job `kilnworks-studio-task-runner` | Studio profiling and check runs. |
| Jobs `kilnworks-landing-<catalog>` | One landing job for each agency catalog (section 7). Made by the onboard script. |
| Service principals | App (made by the bundle). `kilnworks_runner_sp` (Studio task runner: profiling and checks, read bronze only). `kilnworks-runner-<catalog>` (one for each agency: landing). `kilnworks_owner_sp` (owner of the catalog and the runs table). |
| SQL warehouse | The existing workspace warehouse. Kilnworks does not create one. |

Bundle folder: `/Workspace/Shared/kilnworks/studio` and `/Workspace/Shared/kilnworks/pipeline`.

## 6. Landing tab

A new tab "Landing" on the table page of Studio, next to "Results".

| Field | Rule |
|---|---|
| Landing enabled | On or off. When off, the pipeline skips the table. |
| Silver table | Full name `catalog.schema.table`. Default: same catalog, schema `silver`, same table name. Any schema and name is permitted. |
| Quarantine table | Full name `catalog.schema.table`. Default: same catalog, schema `quarantine`, same table name. |
| New rows | "All rows each run" or "New rows by column". For "New rows by column", the user picks a date, timestamp or number column. |
| Alert emails | One or more email addresses, separated by commas. |

Rules:
- Rule authors and admins can change the tab. Approvers and viewers can see it.
- Studio checks that the names have three parts, and that the silver and quarantine tables are different.
- Studio records who changed the tab and when.
- Silver and quarantine must be in the same agency catalog as the source.
- With Landing enabled, Save checks the user's own access (R5a), then starts the access check of the agency service principal.
- Studio stores the tab in Lakebase table `studio.kw_landing_settings`, key: source table name.

### 6.1 Agency access panel

The Landing tab shows the access of the agency service principal, one line for each access, with OK or not OK and the reason:
1. Read the source table.
2. Write the silver table, or create it in its schema when it does not exist.
3. Write the quarantine table, or create it in its schema when it does not exist.
4. Write the Kilnworks runs table.

- Kilnworks tests this access with the agency job in check mode. The test runs as the agency service principal and changes no data (INSERT of zero rows). When a target does not exist, the test uses CREATE and DROP of a temporary table.
- Save starts a check when no passed check exists for the current table names. **Check again** starts a new check.
- A change of the silver or quarantine table name clears the result.
- Run now and New landing schedule stay grey until the check passed (R5b).

## 7. Landing pipeline

One job for each agency catalog: `kilnworks-landing-<catalog>`. Serverless. It runs as `kilnworks-runner-<catalog>`. The job has no schedule of its own. Kilnworks starts it for one table:
- at the time of the landing schedule of the table (section 7.1),
- when a rule author or an admin clicks **Run now** in the Landing tab, or
- in check mode, for the access check (section 6.1).

Kilnworks reads the approved checks (Lakebase view `studio.dq_rules_core`) and the landing settings, and gives them to the job as job parameters (`only_table`, `config_json`, `checks_json`, `mode`). So the agency service principal needs no Lakebase access. The limit is 9,000 characters of rules for one table. One run at a time for each agency. Other runs wait in the queue.

Steps of a landing run:
1. If the table has no approved checks, record "No approved rules" and stop.
2. Read the bronze rows. For "New rows by column", read only rows where the column is greater than the last value that a successful run processed.
3. Apply the checks with the DQX engine (`apply_checks_by_metadata_and_split`).
4. Append the good rows to the silver table. Silver has the same columns as bronze.
5. Append the bad rows to the quarantine table. Quarantine has the same columns as bronze, plus `_errors`, `_warnings`, `_kw_run_id` and `_kw_loaded_at`.
6. Write one row to `kilnworks.landing.kw_landing_runs`: run ID, table, rows read, silver rows, quarantine rows, error rows, warning rows, last processed value, status, start and end time.
7. For "All rows each run", replace the silver and quarantine tables instead of append.

The job creates a missing silver or quarantine table at the first run. The job does not profile the data. Profiling has its own schedules.

### 7.1 Landing schedules

- The Schedules page has a section "Landing schedules", under the Studio schedules.
- Each table has a maximum of one landing schedule. Only a table with "Landing enabled" and a passed access check can get one.
- At the scheduled time, the scheduler checks the access check result again. If it did not pass, the run does not start, and the result says why.
- The schedule uses the Studio schedule picker: hourly, daily, weekly, or a 5-field cron, and a time zone.
- The Studio scheduler in the app starts the job at the scheduled time. It records the start time, the job run ID and the result ("Started" or "Not started" with the reason).
- A user can pause, resume, edit or remove a landing schedule. Removing a schedule does not change the landing settings.
- A missed time (for example, the app was stopped) gives one run when the app starts again.
- Limit: the schedules run inside the app. When the app stops, the schedules stop. On Free Edition the app stops after 24 hours.

### 7.2 Time zone

- Settings > General > **Time zone** (key `display_timezone`) has two uses. It shows times on the screens. It is also the time zone of each new schedule (profiling, checks and landing).
- A user can change the time zone of one schedule. A schedule keeps the time zone that it was saved with.

## 8. Alerts

- When a user saves the Landing tab with alert emails, Studio creates or updates one Databricks SQL alert for the table: `Kilnworks landing: <table>`.
- The alert reads the last landing run of the table in `kw_landing_runs`. It triggers when that run put rows in quarantine, or when the run failed.
- The alert sends an email to the addresses from the Landing tab.
- Kilnworks checks the alert just after each landing run that it started (Run now or a landing schedule):
  1. The scheduler in the app looks at the started run each minute.
  2. When the run ends, Kilnworks records the result ("Succeeded" or "Failed") and starts a one-time job run with an alert task.
  3. The alert task checks the alert at once. The email arrives about 1 to 2 minutes after the run ends.
- The schedule of the alert is paused. So there are no late or repeated emails.
- Limit: a run that a user starts from the Jobs page (not from Kilnworks) does not check the alert.

## 9. AI model choice

In Studio settings, AI tab:
1. The admin picks a catalog.
2. The admin picks a schema in that catalog.
3. The admin picks a model service in that schema. Studio shows only model services with the chat completions API.

Studio uses the chosen model service for all AI features. The list of catalogs and schemas comes from the access of the signed-in admin.

## 10. Deploy and onboard

`scripts/kilnworks-deploy.sh <profile>`:
- Creates the catalog, the Studio service principals and the grants when they are missing, and makes `kilnworks_owner_sp` the catalog owner.
- Builds and deploys the Studio bundle, shares the app with the users group, and starts the app.
- Keeps the app's Lakebase role. The DQX bundle names the role from the app, and when the app changes the bundle can delete and create the role again. Lakebase then gives the role's objects to the project owner (a person). The script writes the real role name into `dqx/app/target.kilnworks-roles.yml`, and it stops before the deploy if the plan deletes or recreates a Lakebase project or role.
- AI model services (step 11): default `system.ai` (no step). With `--ai-schema <catalog.schema>`, gives the app service principal and all account users USE CATALOG, USE SCHEMA and EXECUTE on each extra schema of model services. AI features run as the signed-in user, and the model list in Settings > AI also uses the app.
- Lakebase owner step (`scripts/lakebase_owner.py`): makes the group role `kilnworks_studio_owner`, and makes the deploying user and the app members. It also gives the group role each Studio object that the deploying user owns. The script stops before the app starts if this step fails.
- Creates the runs table `kw_landing_runs`, with `kilnworks_owner_sp` as the owner, and deploys the landing code (`pipeline/`).
- Checks the result and prints OK or MISSING for each item. Each step checks first, so the script can run again.

`scripts/kilnworks-onboard-agency.sh <agency_catalog> <profile>` (once for each agency):
1. Makes sure that the schemas `bronze`, `silver` and `quarantine` exist.
2. Gives Studio (app and Studio task runner) read access on `bronze` only.
3. Creates `kilnworks-runner-<catalog>` and gives it the access of R5, plus read and write on the runs table.
4. Creates or updates the job `kilnworks-landing-<catalog>`, which runs as that service principal. The app service principal gets "Can manage run" on the job.
5. Checks the result (effective privileges and run_as) and prints OK or MISSING.

A job can run as a service principal only when the deploying user has the role "Service Principal: User" on it. The creator of a service principal is its Manager, but does not get the User role. Each script checks the role just after it makes the service principal (`scripts/lib/sp_user_role.sh`): `kilnworks-deploy.sh` for `kilnworks_runner_sp` at step 4, `kilnworks-onboard-agency.sh` for `kilnworks-runner-<catalog>` at step 3. With `KILNWORKS_ACCOUNT_ID` set, the script gives the role with the workspace rule-set API and keeps the other grants. Without it, the script stops (exit 2) and shows the clicks, one time for each service principal.

## 11. Settings

| Setting | File | Default |
|---|---|---|
| Catalog | `scripts/kilnworks-deploy.sh` (`KILNWORKS_CATALOG`) | `kilnworks` |
| Catalog owner | `dqx-overrides/target.kilnworks.yml` (`catalog_owner`) | `kilnworks_owner_sp` |
| App name, Lakebase project, schema prefix | `dqx-overrides/target.kilnworks.yml` | `kilnworks-studio`, `kilnworks-db`, `studio` |
| Task runner limit | `dqx-overrides/target.kilnworks.yml` | 3 runs at the same time, queue on |
| Landing schedules | Schedules page, one for each table | None |
| Time zone of new schedules | Settings > General > Time zone | UTC (set Asia/Singapore) |

The deploy script copies `dqx-overrides/target.kilnworks.yml` to `dqx/app/` before each deploy.

## 12. DQX base and upgrades

- `dqx/` holds a copy of DQX release `studio-v0.1.0` with the Kilnworks changes. `docs/dqx-changes.md` lists the changes.
- The landing job installs the DQX package `databricks-labs-dqx` 0.16.0 (`DQX_VERSION` in `scripts/kilnworks-onboard-agency.sh`).
- To upgrade: get the new DQX release, make the changes in `docs/dqx-changes.md` again, test on a test workspace, and deploy. `dqx-overrides/README.md` gives the steps.

## 13. Acceptance tests

| ID | Test | Expected result |
|---|---|---|
| T1 | Deploy on an empty workspace | App runs. Setup page shows Ready or a confirmed warning. |
| T2 | Profile `community_grants.bronze.applicants` | 80 rows, 10 columns profiled |
| T3 | Approve 4 checks, run the landing pipeline | 76 rows in silver, 4 rows in quarantine with reasons |
| T4 | Run the pipeline again with no new rows ("New rows by column") | 0 rows read, no new rows in silver or quarantine |
| T5 | Quarantine rows more than 0 | Email to the address in the Landing tab |
| T6 | Choose a model service in another schema | AI rule writing uses that model service |
| T7 | A user with no SELECT on a table | The table is not in the table list. A draft run fails. |
| T8 | Time zone Asia/Singapore, new landing schedule daily 06:00 | Next run shows 06:00 SGT. The job starts at 06:00 SGT. |
| T9 | Run now on a table with Landing off | The button is off. The API returns 400. |
| T10 | Landing schedule for a table with Landing off | Not in the table list. The API returns 400. |
| T11 | Run now on a table with planted errors and an alert email | Email about 1 to 2 minutes after the run ends. Last result: "Succeeded, alert checked". |
| T12 | Run now with no new rows | Alert task runs. No email (0 quarantine rows). |
| T13 | Save the Landing tab for an onboarded agency | Agency access panel: 4 lines OK in 1 to 3 minutes. Run now becomes active. |
| T14 | Remove MODIFY on the silver schema from the agency service principal, then Check again | Panel: the silver line is not OK, with the reason. Run now and New landing schedule are grey. The API returns 409. |
| T15 | A user without MODIFY on silver clicks Save with Landing enabled | 403 with "You cannot write to ...". Nothing is saved. |
| T16 | Table of an agency that is not onboarded | Panel: "Agency job ... is not found", with the onboard command. |
