#!/usr/bin/env bash
# Kilnworks quality gate: tests, lint, format, types and security scan.
# Usage: bash scripts/check.sh            (Kilnworks tests and checks, about 3 minutes)
#        bash scripts/check.sh full       (also the full DQX Studio backend test suite, about 6 minutes)
# Each step must pass. The script stops at the first failure.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
APP="$ROOT/dqx/app"
BACKEND="src/databricks_labs_dqx_app/backend"
BANDIT="bandit[toml]==1.8.6"

step() { echo; echo "== $1"; }

step "1. Unit tests: pipeline/src and scripts/lakebase_owner.py"
cd "$ROOT"
uv run --no-project --with pytest --with "psycopg[binary]" python -m pytest -q

step "1a. Permission scenarios of the deploy and onboard scripts (Unity Catalog emulator)"
uv run --no-project --with pytest python -m pytest -q tests/scenarios

step "1b. Lakebase owner script on a real PostgreSQL 16+ server (optional)"
if [ -n "${KILNWORKS_PG_TEST_DSN:-}" ]; then
  uv run --no-project --with pytest --with "psycopg[binary]" python -m pytest -q tests/lakebase
else
  echo "Skipped: set KILNWORKS_PG_TEST_DSN to a test server (see tests/lakebase/test_lakebase_owner_pg.py)."
fi

step "1c. Marketplace rules on a local Spark session: Singapore rules and quoted lists, ANSI on and off (needs Java)"
if command -v java >/dev/null 2>&1; then
  PYTHONPATH="$ROOT/dqx/src" uv run --no-project --python 3.12 --with pytest --with "pyspark==3.5.5" \
    --with "python-stdnum==2.2" --with databricks-sdk --with databricks-labs-blueprint --with pyyaml \
    --with pydantic --with sqlalchemy --with pandas --with pyarrow python -m pytest -q -p no:cacheprovider tests/marketplace
else
  echo "Skipped: Java is not installed (Spark needs it)."
fi

step "2. Lint and format: pipeline/ and tests/unit/ (ruff, settings in pyproject.toml)"
uvx ruff check --exclude dqx .
uvx ruff format --check --exclude dqx .

step "3. Security scan: Kilnworks Python code (bandit, all severities)"
uvx --from "$BANDIT" bandit -q -r "$APP/$BACKEND/kilnworks" "$ROOT/pipeline/src" "$ROOT/scripts/lakebase_owner.py" \
  2> >(grep -v "nosec encountered" >&2)  # hide the notes for reviewed lines; findings still print
uvx --from "$BANDIT" bandit -q -r -s B101 "$ROOT/tests/unit" "$ROOT/tests/lakebase" "$ROOT/tests/marketplace" "$APP/tests/test_kilnworks_landing.py" \
  "$APP/tests/test_kilnworks_model_services.py"

step "3b. Shell scripts (shellcheck, warning level)"
uvx --from shellcheck-py shellcheck -x -S warning "$ROOT"/scripts/*.sh "$ROOT"/scripts/lib/*.sh "$ROOT/demo-data/load.sh"

cd "$APP"
step "4. Lint, format and types: Kilnworks backend code (ruff, basedpyright)"
uv run --frozen --group dev ruff check "$BACKEND/kilnworks" tests/test_kilnworks_*.py
uv run --frozen --group dev ruff format --check "$BACKEND/kilnworks" "$BACKEND/routes/v1/config.py" \
  "$BACKEND/services/scheduler_service.py" tests/test_kilnworks_*.py
uv run --frozen --group dev basedpyright --level error "$BACKEND/kilnworks" "$BACKEND/routes/v1/config.py" \
  "$BACKEND/routes/v1/__init__.py" "$BACKEND/services/scheduler_service.py"

step "5. Backend tests: Kilnworks and the changed DQX Studio areas"
uv run --frozen --group test pytest -q tests/test_kilnworks_landing.py tests/test_kilnworks_model_services.py \
  tests/test_model_services_route.py tests/test_lint_policy.py tests/test_i18n_locale_parity.py \
  tests/test_bundle_dqx_version.py tests/test_bundle_permissions.py tests/test_bundle_resource_tags.py \
  tests/test_scheduler*.py tests/test_marketplace_packs.py tests/test_marketplace_loader.py tests/test_marketplace_route.py

step "6. UI: build, TypeScript check and unit tests"
uv run --frozen python scripts/build_app.py >/dev/null
node_modules/.bin/tsc -b
bun test src/databricks_labs_dqx_app/ui

if [ "${1:-}" = "full" ]; then
  step "7. Full DQX Studio backend test suite"
  uv run --frozen --group test pytest -q --ignore=tests/integration --ignore=tests/ai_eval tests
fi

echo
echo "All Kilnworks checks passed."
