# Kilnworks changes to Databricks Labs DQX

Kilnworks is built on Databricks Labs DQX. The `dqx/` folder is a copy of DQX with changes. The Databricks License (`dqx/LICENSE`) applies to all files in `dqx/`, also to the changed and added files. This document lists the changes. The NOTICE file points to it.

Base: DQX Studio release `studio-v0.1.0` (commit 2c3820b9).

1. The DQX licence (`dqx/LICENSE`) and notice (`dqx/NOTICE`) do not change.
2. The DQX library (`dqx/src/`) has no Kilnworks changes.
3. Most changed code files have a notice at the top. Some files have a `Kilnworks:` comment at the change. JSON files cannot hold a comment. This list records all changes.

## New files in dqx/

All paths are below `dqx/app/`. `<pkg>` is `src/databricks_labs_dqx_app`.

| File | Purpose |
|---|---|
| `<pkg>/backend/kilnworks/__init__.py`, `landing.py` | Landing settings API, runs API, access checks, SQL alert for each table, landing schedules |
| `<pkg>/ui/components/kilnworks/LandingTab.tsx` | Landing tab, Run now, landing runs |
| `<pkg>/ui/components/kilnworks/LandingSchedules.tsx` | Landing schedules on the Schedules page |
| `<pkg>/ui/components/kilnworks/AccessReadinessCard.tsx` | Agency access panel (access check of the agency service principal) |
| `<pkg>/ui/components/marketplace/NewBadge.tsx` | The "New" marker of the Marketplace |
| `<pkg>/ui/lib/kilnworks/landing.ts`, `landing.test.ts` | UI helpers and their tests |
| `<pkg>/ui/public/kilnworks-logo.svg`, `kilnworks-logo.png` | Browser tab icon and fallback logo |
| `tests/test_kilnworks_landing.py`, `tests/test_kilnworks_model_services.py` | Backend tests |
| `target.kilnworks.yml` | Deploy target. The deploy script copies it from `dqx-overrides/`. Git does not keep it. |
| `target.kilnworks-roles.yml` | The Lakebase role of the app. The deploy script writes it. Git does not keep it. |

## Changed DQX files

All paths are below `dqx/app/`.

| File | Change |
|---|---|
| `databricks.yml` | Uses an existing SQL warehouse (variable `existing_warehouse_id`). Adds the variable `catalog_owner`. `dqx-overrides/databricks-yml.patch` records this change. |
| `pyproject.toml`, `<pkg>/_metadata.py` | Product name "Kilnworks" |
| `<pkg>/ui/index.html` | Page title "Kilnworks" and the Kilnworks browser tab icon |
| `<pkg>/ui/components/layout/Logo.tsx` | "built on Databricks Labs DQX" under the product name. The fallback logo is the Kilnworks logo. |
| `<pkg>/ui/lib/branding/header.ts`, `header.test.ts` | Product name "Kilnworks" |
| `<pkg>/ui/lib/i18n/locales/*.json` (en, es, fr, it, pt-BR) | "Kilnworks" in place of "DQX Studio" in the user texts. The link to the DQX Studio user guide stays. Time zone title and hint (schedules use it too). The texts of the Marketplace "New" markers. |
| `<pkg>/backend/routes/v1/__init__.py` | Registers the Kilnworks landing routes |
| `<pkg>/backend/routes/v1/config.py` | The model service list takes a schema, and includes custom model services |
| `<pkg>/backend/services/model_services.py` | New option `include_unlabelled`: also list model services that have no `supported_api_types` field. The default DQX behaviour does not change. |
| `<pkg>/backend/services/scheduler_service.py` | The scheduler loop also runs the landing schedules (`<pkg>/backend/kilnworks/landing.py`) |
| `<pkg>/ui/routes/_sidebar/settings.tsx` | AI model picker: catalog, schema, model service |
| `<pkg>/ui/routes/_sidebar/monitored-tables.$bindingId.tsx` | Landing tab on the table page |
| `<pkg>/ui/routes/_sidebar/schedules.index.tsx` | Landing schedules section |
| `<pkg>/ui/routes/_sidebar/schedules.new.tsx`, `<pkg>/ui/components/common/ScheduleEditor.tsx` | New schedules take the Settings time zone, not UTC |
| `<pkg>/ui/lib/api.ts` | Generated API client (orval), with the Kilnworks routes |
| `<pkg>/backend/marketplace/packs/*.yaml` | Singapore rules, with the region tags `apac` and `singapore` and the field `added_on` |
| `<pkg>/backend/marketplace/packs/README.md` | The region tags of the Singapore rules |
| `<pkg>/backend/marketplace/models.py`, `loader.py` | The field `added_on` of a Marketplace rule |
| `<pkg>/ui/components/marketplace/MarketplacePage.tsx`, `PackGroup.tsx`, `MarketplaceRuleRow.tsx` | "New" markers for rules that were added in the last 90 days |
| `<pkg>/ui/lib/marketplace-selection.ts`, `marketplace-selection.test.ts` | The "New" rule check and its tests |
| `tests/test_bundle_dqx_version.py`, `test_bundle_permissions.py`, `test_bundle_resource_tags.py` | Tests updated for the existing SQL warehouse |
| `tests/test_model_services_route.py`, `tests/test_marketplace_packs.py`, `<pkg>/ui/components/SetupGate.test.tsx` | Tests updated for the model service list, the Singapore rules and the product name |

## Kilnworks files outside dqx/

These files are not DQX files. The LICENSE of Kilnworks applies to them.

| Path | Purpose |
|---|---|
| `dqx-overrides/` | Deploy target `target.kilnworks.yml` and the record of the `databricks.yml` change |
| `pipeline/` | Landing code bundle |
| `scripts/` | Deploy, onboard, AI access, Lakebase owner and check scripts |
| `demo-data/` | Synthetic demo data |
| `branding/` | Kilnworks logo |
| `tests/` | Kilnworks tests |
