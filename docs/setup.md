# Kilnworks setup

This document tells you how to deploy Kilnworks, onboard an agency and load the demo data.

## 1. Tools on the build computer

| Tool | Version | Install (macOS) |
|---|---|---|
| Databricks CLI | 0.270 or later | `brew install databricks/tap/databricks` |
| Node.js | 18 or later | `brew install node` |
| yarn | 1.x | `npm install -g yarn` |
| uv | latest | `brew install uv` |
| Python | 3.12 (uv installs it) | `uv python install 3.12` |
| make, git | system | Xcode command line tools |
| bun | latest (for the UI tests only) | `brew install oven-sh/bun/bun` |

## 2. Workspace needs

- User authorisation for apps is on.
- Lakebase is available.
- One SQL warehouse exists.
- Serverless compute for jobs is available. The landing job installs `databricks-labs-dqx` 0.16.0 from PyPI.
- The deploying user is a workspace admin.
- Optional: the Databricks account ID (account console > your user menu, top right). Set it as `KILNWORKS_ACCOUNT_ID`. Then the scripts give you the role "Service Principal: User", and there is no manual step.

## 3. Order on a new workspace

| Order | Command | Service principals that it makes | Role "Service Principal: User" that you need |
|---|---|---|---|
| 1 | `bash scripts/kilnworks-deploy.sh <profile>` | `kilnworks_owner_sp` (owner of the catalog), `kilnworks_runner_sp` (Studio task runner), and the app service principal (made by the app) | On `kilnworks_runner_sp`. The first time, the script stops at step 4 and shows the clicks. |
| 2 | `bash demo-data/load.sh <profile>` (demo only) | None | None |
| 3 | `bash scripts/kilnworks-onboard-agency.sh <agency_catalog> <profile>`, one time for each agency | `kilnworks-runner-<agency_catalog>` | On that service principal. The first time, the script stops at step 3 and shows the clicks. |

The deploy script does not make the agency service principal. Only the onboard script makes it, because each agency has its own.

To give the role by hand:

1. Open Settings > Identity and access > Service principals > (name) > Permissions.
2. Click Grant access. Select your user and the role "Service Principal: User". Click Save.
3. Run the same command again. The steps that are done only check and continue.

SQL warehouse: without an option, the scripts select one (a serverless warehouse first, then the smallest). To use a specific warehouse, add `--warehouse-id <id>` to both scripts, with the same ID. The ID is in SQL Warehouses > (warehouse) > Overview. At the end, the deploy script shows the onboard command with the warehouse ID.

## 4. Deploy

Before you deploy, read the note on the DQX source check below.

1. Make a CLI profile: `databricks auth login --host <workspace URL> -p <profile>`.
2. From the `kilnworks` folder, run `bash scripts/kilnworks-deploy.sh <profile>`.
3. Open the app URL that the script shows.
4. Complete the setup page as the catalog owner or as the deploying user.

The deploying user must own the Lakebase project `kilnworks-db` (the user who did the first deploy). Step 7 of the script uses the login of this user to give the Studio tables to the group role `kilnworks_studio_owner`.

With `KILNWORKS_ACCOUNT_ID` set, the scripts give the role themselves. Example: `KILNWORKS_ACCOUNT_ID=<account id> bash scripts/kilnworks-deploy.sh <profile>`.

**Note on the DQX source check.** Step 1 of `scripts/kilnworks-deploy.sh` checks that `dqx/` is a Git repository on branch `kilnworks`, based on the DQX tag `studio-v0.1.0`. In this repository, `dqx/` is a plain folder. Then step 1 stops the deploy. Change this check before you deploy from this repository.

## 5. Onboard an agency

1. Run `bash scripts/kilnworks-onboard-agency.sh <agency_catalog> <profile>`.
2. The first time for each agency, the script stops at step 3. Give yourself the role "Service Principal: User" on `kilnworks-runner-<agency_catalog>` (section 3). Then run the script again. With `KILNWORKS_ACCOUNT_ID` set, the script does not stop.
3. Make sure that the script ends with "Agency ... is onboarded" and that all lines are OK.
4. Load data into `<agency_catalog>.bronze`.
5. In Kilnworks, add the table, profile it, apply rules and submit them for review. Approve the rules as an approver.
6. Open the Landing tab of the table. Set the silver table, the quarantine table, the new rows column and the alert emails. Click Save.
7. Wait until the **Agency access** panel shows all lines OK (1 to 3 minutes). Then Run now and landing schedules are available.

The deploying user must own the agency catalog or have MANAGE on it.

## 6. AI model services

- Default: Kilnworks uses the model services in `system.ai`. Databricks gives access to all account users. You do nothing.
- Your own model services: give their schema to the deploy, for example `bash scripts/kilnworks-deploy.sh <profile> --ai-schema ai_platform.models`. Give `--ai-schema` again for more schemas. Step 11 gives the app service principal and all account users USE CATALOG, USE SCHEMA and EXECUTE. The schema grant applies to all model services in the schema, also to model services that you add later.
- To add a schema later without a full deploy, run `bash scripts/kilnworks-ai-access.sh <catalog.schema> --profile <profile>`.
- You must own the schema or have MANAGE on it. Users can then also call these models outside Kilnworks. Each call has a cost.
- To select the model, open Settings > AI in the app.
- To turn AI off, use Settings > AI > Enable AI features in the app.

## 7. Demo data

`bash demo-data/load.sh <profile>` makes the catalog `community_grants` with 80 synthetic applicants of a fictional agency. The data has planted errors for the demo.

To show "New rows by column", load the increments one at a time:

- `bash demo-data/load.sh <profile> demo-data/increments/02_new_applicants.sql` (6 new applicants)
- `bash demo-data/load.sh <profile> demo-data/increments/03_more_applicants.sql` (100 more applicants)

## 8. Check the install

- The app shows the Kilnworks name and "built on Databricks Labs DQX".
- Settings > AI shows a catalog list, a schema list and a model service list.
- Settings > General > Time zone shows the time zone of new schedules (for example Asia/Singapore).
- The Schedules page shows the "Landing schedules" section.
- The deploy script ends with all lines OK, including "Lakebase: the app can change all Studio tables".

## 9. Problems and fixes

| Problem | Cause | Fix |
|---|---|---|
| "must be owner of table" in the app log or the Landing tab | A person owns Studio tables in Lakebase. This occurs when the Lakebase role of the app was deleted and made again. Lakebase then gives the objects of the role to the project owner. | Run `bash scripts/kilnworks-deploy.sh <profile>` again as the project owner. Step 7 gives the tables to `kilnworks_studio_owner`. Do not give manual grants. |
| The deploy stops with "the deploy would delete or recreate: ...postgres_roles..." | The bundle plan deletes the Lakebase role of the app. | Do not deploy. Send the output to the Kilnworks team. |
| The deploy stops at step 7 with "ERROR" | The deploying user cannot log in to Lakebase, or is not the project owner. | Run the script as the owner of `kilnworks-db`. |
| Deploy step 7 shows "FAIL: ... belongs to <user>" | Another person owns a Studio object. | That person runs `bash scripts/kilnworks-deploy.sh <profile>` one time. |
