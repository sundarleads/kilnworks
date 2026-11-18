# Kilnworks

Governed data quality for agency data on Databricks, with no code.

Agencies land raw data in bronze tables, but bad rows must not reach the tables that people use. Kilnworks lets a data steward write and test data quality rules, and lets a data owner approve them. A landing job then puts the good rows in silver and the bad rows in quarantine, with the reason, and sends an alert. Kilnworks is built on Databricks Labs DQX and DQX Studio.

## What it does

| Feature | What it gives |
|---|---|
| Rules and approval | DQX Studio rule authoring, profiling, review and approval |
| Landing tab | Silver table, quarantine table, new rows mode and alert emails for each table |
| Landing pipeline | One serverless job for each agency catalog. Good rows go to silver, bad rows go to quarantine. |
| Agency access check | Run now and schedules stay off until the agency service principal has the access that it needs |
| Landing schedules | One schedule for each table, in the time zone from Settings |
| Alerts | One SQL alert for each table. An email after a run with quarantined rows or a failure. |
| AI model choice | Any model service from any catalog and schema (default `system.ai`) |
| Singapore rules | Singapore rules in the Marketplace packs, with "New" markers |

## What you need

- A Databricks workspace with Unity Catalog, Databricks Apps (user authorisation on), Lakebase, serverless jobs and one SQL warehouse
- Workspace admin rights for the deploying user
- Databricks CLI 0.270 or later, Node.js 18 or later and yarn 1.x on the build computer
- uv, Python 3.12, make and git on the build computer
- PyPI access for the landing job (it installs `databricks-labs-dqx` 0.16.0)
- Optional: the Databricks account ID (`KILNWORKS_ACCOUNT_ID`), so that the scripts give the role "Service Principal: User"

## Quick start

1. Make a CLI profile: `databricks auth login --host <workspace URL> -p <profile>`.
2. Deploy: `bash scripts/kilnworks-deploy.sh <profile>`.
3. Optional, for a demo: `bash demo-data/load.sh <profile>`.
4. Onboard each agency catalog: `bash scripts/kilnworks-onboard-agency.sh <agency_catalog> <profile>`.
5. Open the app URL. Add a table, approve its rules and set its Landing tab.

The first run of each script stops one time for a manual role grant. The full steps, and a known issue with the DQX source check of the deploy script, are in [docs/setup.md](docs/setup.md).

## Folder map

| Path | Content |
|---|---|
| `README.md` | This file |
| `LICENSE`, `NOTICE` | The licence and the third-party parts |
| `CHANGELOG.md` | The versions and their changes |
| `dqx/` | Databricks Labs DQX with the Kilnworks changes (Databricks License). Do not change it without an entry in `docs/dqx-changes.md`. |
| `dqx-overrides/` | The Kilnworks deploy target for DQX Studio, and a record of the `databricks.yml` change |
| `pipeline/` | The landing code bundle: the landing job code and the job template for each agency |
| `scripts/` | Deploy, onboard, AI access, Lakebase owner and check scripts |
| `demo-data/` | Synthetic demo data for a fictional agency, with planted errors and two increments |
| `branding/` | The Kilnworks logo (SVG and PNG) |
| `docs/` | The guide, the setup steps, the tests and the list of changes to DQX |
| `spec/` | The design specification of version 1 |
| `tests/` | Unit, scenario, Lakebase, Marketplace rule and notebook tests |
| `pyproject.toml` | Lint, test and security scan settings for the code outside `dqx/` |

## Docs

- [Guide](docs/guide.md): what Kilnworks does, how it works, security and limits
- [Setup](docs/setup.md): deploy, onboard and demo data
- [Testing](docs/testing.md): the tests and the checks
- [Changes to DQX](docs/dqx-changes.md): the list of changes in the `dqx/` folder
- [Specification](spec/kilnworks-v1.md): the design of version 1

## Licence

Copyright (c) 2026 Yougasundar Panneer Selvam. All rights reserved. No use without written permission. See LICENSE and NOTICE.

Kilnworks is built on Databricks Labs DQX. The `dqx/` folder is DQX with changes, under the Databricks License (`dqx/LICENSE` and `dqx/NOTICE`).
