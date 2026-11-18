# dqx-overrides

This folder holds the Kilnworks deploy settings for DQX Studio, and a record of one change to a DQX file. Kilnworks is built on Databricks Labs DQX.

`scripts/kilnworks-deploy.sh` copies `target.kilnworks.yml` to `dqx/app/` before each deploy. The deploy does not apply the patch file. The patch file records the change to `dqx/app/databricks.yml`, for upgrades.

| File | What it does |
|---|---|
| `databricks-yml.patch` | 4 changes to `dqx/app/databricks.yml`: use an existing SQL warehouse (Free Edition allows one), and add the variable `catalog_owner` |
| `target.kilnworks.yml` | Kilnworks deploy target: names, bundle folder, broad mode, task runner limits. DQX reads `target.*.yml` files. |

## Version lock

Kilnworks is based on one DQX Studio release only: `studio-v0.1.0` (variable `STUDIO_TAG` in `scripts/kilnworks-deploy.sh`). A new DQX release does not change Kilnworks until you upgrade it.

## Upgrade steps (new DQX Studio release)

1. Read the DQX release notes. DQX Studio 0.1.0 has no in-place upgrade path. Check this again for the new release.
2. Get the new DQX release.
3. Make the changes in `docs/dqx-changes.md` again.
4. Make the 4 changes in `dqx/app/databricks.yml` by hand (refer to the patch file). Save a new patch file.
5. Compare `target.kilnworks.yml` with the new `release` target in `dqx/app/databricks.yml`.
6. Change `STUDIO_TAG` in `scripts/kilnworks-deploy.sh`.
7. Deploy to a test workspace first.
