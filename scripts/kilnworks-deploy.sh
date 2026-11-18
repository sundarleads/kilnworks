#!/usr/bin/env bash
# Kilnworks deploy script (built on Databricks Labs DQX).
# Usage: bash scripts/kilnworks-deploy.sh [profile] [--warehouse-id <id>] [--ai-schema <catalog.schema>]...
#   --warehouse-id  the SQL warehouse for Kilnworks. Without it, the script selects one (step 2).
#                   Give the same ID to kilnworks-onboard-agency.sh.
#   --ai-schema     an extra schema of AI model services (catalog.schema). Give it again for more
#                   schemas. Default: system.ai only, which needs no step. To turn AI off, use
#                   Settings > AI > Enable AI features in the app.
#
# Each step checks first and creates only what is missing. You can run it again.
# 1. Checks the Kilnworks source (dqx/: DQX studio-v0.1.0 with the Kilnworks changes) and the build tools.
# 2. Picks the SQL warehouse (Free Edition has one).
# 3. Creates the catalog, if it is not there. A service principal owns it.
# 4. Creates the task-runner service principal, if it is not there, and checks that you have the role
#    "Service Principal: User" on it. The first time, the script stops here and shows the clicks
#    (or gives the role itself when KILNWORKS_ACCOUNT_ID is set).
# 5. Gives USE CATALOG to the task runner and to "account users".
# 6. Builds Kilnworks from source, then validates and deploys the Studio bundle.
# 7. Lakebase: the group role kilnworks_studio_owner owns the Studio tables, and the app is a member.
#    A person must not own them (scripts/lakebase_owner.py).
# 8. Gives the app service principal USE CATALOG and CREATE SCHEMA.
# 9. Shares the app with the users group (Can use).
# 10. Creates the schema <catalog>.landing and the landing runs table in it (owner: the Kilnworks owner
#     service principal; the DQX bundle does not manage this schema, so deploys keep its grants), and
#     deploys the landing code (pipeline/).
# 11. AI model services: with --ai-schema, gives the app service principal and the users access to the
#     model services in each extra schema.
# 12. Starts the app (last, so all that it needs is there). Then it checks the result.
# After this script, run scripts/kilnworks-onboard-agency.sh for each agency catalog.
#
# Settings (environment variables, all optional):
#   KILNWORKS_CATALOG       default: kilnworks
#   KILNWORKS_RUNNER_SP     default: kilnworks_runner_sp
#   KILNWORKS_WAREHOUSE_ID  same as --warehouse-id (the option has priority)
#   KILNWORKS_ACCOUNT_ID    Databricks account ID. When set, the scripts give you the role
#                           "Service Principal: User" themselves (no manual step).
set -euo pipefail

PROFILE="DEFAULT"
WAREHOUSE_ARG="${KILNWORKS_WAREHOUSE_ID:-}"
AI_SCHEMAS=()
usage() { echo "Usage: bash scripts/kilnworks-deploy.sh [profile] [--warehouse-id <id>] [--ai-schema <catalog.schema>]..."; exit 1; }
POSITIONAL=0
while [ $# -gt 0 ]; do
  case "$1" in
    --warehouse-id) [ $# -ge 2 ] || usage; WAREHOUSE_ARG="$2"; shift 2 ;;
    --warehouse-id=*) WAREHOUSE_ARG="${1#*=}"; shift ;;
    --ai-schema) [ $# -ge 2 ] || usage; AI_SCHEMAS+=("$2"); shift 2 ;;
    --ai-schema=*) AI_SCHEMAS+=("${1#*=}"); shift ;;
    -*) echo "Unknown option: $1"; usage ;;
    *) POSITIONAL=$((POSITIONAL + 1)); [ $POSITIONAL -eq 1 ] || usage; PROFILE="$1"; shift ;;
  esac
done
RERUN="bash scripts/kilnworks-deploy.sh $PROFILE${WAREHOUSE_ARG:+ --warehouse-id $WAREHOUSE_ARG}"
for cs in ${AI_SCHEMAS[@]+"${AI_SCHEMAS[@]}"}; do RERUN="$RERUN --ai-schema $cs"; done
CATALOG="${KILNWORKS_CATALOG:-kilnworks}"
RUNNER_SP="${KILNWORKS_RUNNER_SP:-kilnworks_runner_sp}"
STUDIO_TAG="studio-v0.1.0"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DQX="$ROOT/dqx"
APP_DIR="$DQX/app"
TARGET="kilnworks"
APP_NAME="kilnworks-studio"   # app name (app_name in dqx-overrides/target.kilnworks.yml)
APP_KEY="dqx-studio"          # bundle resource key of the app

json() { python3 -c "import json,sys; d=json.load(sys.stdin); $1"; }
# shellcheck source=lib/sp_user_role.sh
source "$ROOT/scripts/lib/sp_user_role.sh"
# shellcheck source=lib/warehouse.sh
source "$ROOT/scripts/lib/warehouse.sh"
# shellcheck source=lib/ai_access.sh
source "$ROOT/scripts/lib/ai_access.sh"
for cs in ${AI_SCHEMAS[@]+"${AI_SCHEMAS[@]}"}; do
  ai_schema_valid "$cs" || { echo "--ai-schema \"$cs\" is not catalog.schema (letters, digits, _ and - only)."; exit 1; }
done

echo "Kilnworks deploy. Profile: $PROFILE"
ME="$(databricks current-user me -p "$PROFILE" -o json | json 'print(d["userName"])')" \
  || { echo "Profile $PROFILE does not work. Run: databricks auth login -p $PROFILE"; exit 1; }
echo "Deploying user: $ME"

echo
echo "Step 1 of 12: Kilnworks source and build tools."
if [ ! -f "$DQX/app/databricks.yml" ]; then
  echo "  STOP: $DQX/app is missing. The dqx folder holds DQX $STUDIO_TAG with the Kilnworks changes."
  exit 1
fi
echo "  dqx/ holds DQX $STUDIO_TAG with the Kilnworks changes."
for tool in uv node yarn; do
  command -v "$tool" >/dev/null || { echo "  STOP: $tool is missing. See docs/setup.md."; exit 1; }
done
cp "$ROOT/dqx-overrides/target.kilnworks.yml" "$APP_DIR/target.kilnworks.yml"
if [ ! -d "$APP_DIR/node_modules" ]; then
  (cd "$DQX" && make app-install)
fi

echo
echo "Step 2 of 12: SQL warehouse."
WAREHOUSE_ID="$(pick_warehouse "$WAREHOUSE_ARG")"
if [ -n "$WAREHOUSE_ARG" ]; then WAREHOUSE_FROM="given with --warehouse-id"; else WAREHOUSE_FROM="selected by the script"; fi
echo "  Warehouse: $WAREHOUSE_ID ($WAREHOUSE_FROM)"

export BUNDLE_VAR_catalog_name="$CATALOG"
export BUNDLE_VAR_existing_warehouse_id="$WAREHOUSE_ID"
# Settings from the bundle (databricks.yml + dqx-overrides/target.kilnworks.yml).
OWNER_SP="$(cd "$APP_DIR" && databricks bundle validate -t "$TARGET" -p "$PROFILE" -o json 2>/dev/null \
  | json 'v=d["variables"]["catalog_owner"]; print(v.get("value", v.get("default")))')"
OWNER_SP="${OWNER_SP:-kilnworks_owner_sp}"
echo "  Catalog owner (catalog_owner): $OWNER_SP"

echo
echo "Step 3 of 12: catalog $CATALOG."
if databricks catalogs get "$CATALOG" -p "$PROFILE" >/dev/null 2>&1; then
  echo "  Catalog $CATALOG is already there."
else
  # SQL, not "databricks catalogs create": in Free Edition the metastore has no storage root,
  # and only SQL (or the UI) uses Default Storage for a new catalog.
  databricks experimental aitools tools query --warehouse "$WAREHOUSE_ID" -p "$PROFILE" \
    "CREATE CATALOG IF NOT EXISTS \`$CATALOG\` COMMENT 'Kilnworks accelerator (built on Databricks Labs DQX)'" >/dev/null \
    || { echo "  Could not create catalog $CATALOG. Create it in Catalog Explorer, then run this script again."; exit 1; }
  echo "  Catalog $CATALOG created."
fi
# The catalog must not belong to one person. A service principal owns it.
# Workspace groups cannot own Unity Catalog objects (tested: PRINCIPAL_DOES_NOT_EXIST).
OWNER_APP_ID="$(databricks service-principals list -p "$PROFILE" -o json --filter "displayName eq '$OWNER_SP'" \
  | json 'print((d[0].get("applicationId","") if d else ""))')"
if [ -z "$OWNER_APP_ID" ]; then
  OWNER_APP_ID="$(databricks service-principals create --display-name "$OWNER_SP" -p "$PROFILE" -o json | json 'print(d["applicationId"])')"
  echo "  Owner service principal $OWNER_SP created. Application ID: $OWNER_APP_ID"
fi
CAT_JSON="$(databricks catalogs get "$CATALOG" -p "$PROFILE" -o json 2>/dev/null)" \
  || { echo "  STOP: you have no access to catalog $CATALOG. Its owner or a user with MANAGE on it must give you"
       echo "  MANAGE and USE CATALOG. Then run this script again."; exit 1; }
OWNER="$(echo "$CAT_JSON" | json 'print(d.get("owner",""))')"
if [ "$OWNER" = "$OWNER_APP_ID" ]; then
  echo "  Owner is $OWNER_SP. Correct."
else
  # First give the deploying user MANAGE, so the user keeps control after the owner change.
  databricks grants update catalog "$CATALOG" -p "$PROFILE" --json "{\"changes\": [
    {\"principal\": \"$ME\", \"add\": [\"MANAGE\", \"USE_CATALOG\"]}]}" >/dev/null
  if ALTER_OUT="$(databricks experimental aitools tools query --warehouse "$WAREHOUSE_ID" -p "$PROFILE" \
       "ALTER CATALOG \`$CATALOG\` OWNER TO \`$OWNER_APP_ID\`" 2>&1)"; then
    echo "  Owner changed from $OWNER to $OWNER_SP. $ME has MANAGE."
  else
    echo "  WARNING: could not make $OWNER_SP the owner. Owner stays: $OWNER."
    echo "  Databricks said: $(echo "$ALTER_OUT" | tail -3)"
    echo "  The deploy continues."
  fi
fi

# The deploying user makes the schema <catalog>.landing at step 10. MANAGE alone does not let a user
# make a schema (workspace test, 18 Oct 2026: "User does not have CREATE SCHEMA on Catalog"). With
# MANAGE, the user can give this to itself. Adding a privilege twice changes nothing.
databricks grants update catalog "$CATALOG" -p "$PROFILE" --json "{\"changes\": [
  {\"principal\": \"$ME\", \"add\": [\"USE_CATALOG\", \"CREATE_SCHEMA\", \"MANAGE\"]}]}" >/dev/null \
  || { echo "  STOP: could not give $ME CREATE SCHEMA on $CATALOG. You need MANAGE on it, or be its owner."; exit 1; }
echo "  $ME: USE CATALOG, CREATE SCHEMA, MANAGE on $CATALOG."

echo
echo "Step 4 of 12: task-runner service principal $RUNNER_SP."
RUNNER_APP_ID="$(databricks service-principals list -p "$PROFILE" -o json --filter "displayName eq '$RUNNER_SP'" \
  | json 'print((d[0].get("applicationId","") if d else ""))')"
if [ -n "$RUNNER_APP_ID" ]; then
  echo "  Service principal is already there. Application ID: $RUNNER_APP_ID"
else
  RUNNER_APP_ID="$(databricks service-principals create --display-name "$RUNNER_SP" -p "$PROFILE" -o json | json 'print(d["applicationId"])')"
  echo "  Service principal created. Application ID: $RUNNER_APP_ID"
fi

# The task runner job needs two entitlements (found in the first run: "does not have access
# to Databricks Workspace"). Adding an entitlement twice changes nothing.
RUNNER_SCIM_ID="$(databricks service-principals list -p "$PROFILE" -o json --filter "displayName eq '$RUNNER_SP'" \
  | json 'print(d[0]["id"])')"
databricks service-principals patch "$RUNNER_SCIM_ID" -p "$PROFILE" --json '{
  "schemas": ["urn:ietf:params:scim:api:messages:2.0:PatchOp"],
  "Operations": [{"op": "add", "path": "entitlements",
                  "value": [{"value": "workspace-access"}, {"value": "databricks-sql-access"}]}]}' >/dev/null
echo "  Entitlements: Workspace access, Databricks SQL access."
# The runner drops its temporary view through the SQL warehouse.
databricks warehouses update-permissions "$WAREHOUSE_ID" -p "$PROFILE" --json "{\"access_control_list\": [
  {\"service_principal_name\": \"$RUNNER_APP_ID\", \"permission_level\": \"CAN_USE\"}]}" >/dev/null
echo "  Can use on warehouse $WAREHOUSE_ID."
# The Studio task-runner job runs as this service principal (bundle run_as). Check the role now,
# before the long build of step 6.
ensure_sp_user_role "$RUNNER_SP" "$RUNNER_APP_ID" "$RERUN"

echo
echo "Step 5 of 12: USE CATALOG for the task runner and for account users."
databricks grants update catalog "$CATALOG" -p "$PROFILE" --json "{\"changes\": [
  {\"principal\": \"$RUNNER_APP_ID\", \"add\": [\"USE_CATALOG\"]},
  {\"principal\": \"account users\", \"add\": [\"USE_CATALOG\"]}]}" >/dev/null
echo "  Done."

export BUNDLE_VAR_dqx_service_principal_application_id="$RUNNER_APP_ID"

echo
echo "Step 6 of 12: build from source, then validate and deploy the Studio bundle (target $TARGET)."
cd "$APP_DIR"
# Keep the app's Lakebase role. The DQX bundle names the role from the app service principal
# (${resources.apps.dqx-studio.service_principal_client_id}). When the app changes, that value is
# unknown at plan time, and the bundle deletes and creates the role again. Lakebase then gives all
# tables of the app to the project owner (a person). So, when the app exists, Kilnworks writes the
# real ID into an extra target file (git ignores target.*.yml).
ROLES_FILE="$APP_DIR/target.kilnworks-roles.yml"
APP_SP_NOW="$(databricks apps get "$APP_NAME" -p "$PROFILE" -o json 2>/dev/null | json 'print(d.get("service_principal_client_id",""))' || true)"
if [ -n "$APP_SP_NOW" ]; then
  cat > "$ROLES_FILE" <<ROLES
# Made by kilnworks/scripts/kilnworks-deploy.sh. Do not edit. Keeps the app Lakebase role (see kilnworks-deploy.sh step 6).
targets:
  $TARGET:
    resources:
      postgres_roles:
        app_sp:
          role_id: "sp-$APP_SP_NOW"
          postgres_role: "$APP_SP_NOW"
ROLES
  echo "  App Lakebase role: sp-$APP_SP_NOW (kept)."
else
  rm -f "$ROLES_FILE"
fi
databricks bundle validate -t "$TARGET" -p "$PROFILE" >/dev/null
# Safety check: stop when the deploy would delete or recreate the Lakebase project or a Lakebase role.
PLAN_RISK="$(databricks bundle plan -t "$TARGET" -p "$PROFILE" -o json 2>/dev/null | python3 -c '
import json, sys
d = json.load(sys.stdin).get("plan", {})
print(" ".join(k for k, v in d.items()
               if (".postgres_roles." in k or ".postgres_projects." in k)
               and v.get("action") in ("recreate", "delete")))' || echo "PLAN_FAILED")"
if [ -n "$PLAN_RISK" ]; then
  echo "  STOP: the deploy would delete or recreate: $PLAN_RISK"
  echo "  This moves the app's Lakebase tables to the project owner. Nothing was deployed."
  echo "  Send this output to the Kilnworks team."
  exit 1
fi
echo "  Plan check: no Lakebase project or role is deleted or recreated."
if ! databricks bundle deploy -t "$TARGET" -p "$PROFILE"; then
  echo
  echo "  Deploy failed. If the error is about run_as or the service principal, give yourself the"
  echo "  User role on $RUNNER_SP: Settings > Identity and access > Service principals > $RUNNER_SP >"
  echo "  Permissions > Add > $ME > Service Principal: User. Then run this script again."
  exit 1
fi

echo
echo "Step 7 of 12: Lakebase owner of the Studio tables (group role kilnworks_studio_owner)."
# A person must not own the Studio tables. The group role kilnworks_studio_owner owns them and the
# app is a member, so the app can change its own tables at each start (DQX migrations).
# The script moves only objects that the deploying user owns. It is safe to run again.
APP_SP="$(databricks apps get "$APP_NAME" -p "$PROFILE" -o json | json 'print(d.get("service_principal_client_id",""))')"
echo "  App service principal: $APP_SP"
read -r LB_ENDPOINT LB_DATABASE LB_SCHEMA <<<"$(databricks bundle validate -t "$TARGET" -p "$PROFILE" -o json | json '
v = d.get("variables", {})
def val(k):
    x = v.get(k, {})
    return str(x.get("value", x.get("default", "")))
print(val("lakebase_endpoint"), val("lakebase_database_name"), val("lakebase_schema_name"))')"
echo "  Lakebase: $LB_ENDPOINT, database $LB_DATABASE, schema $LB_SCHEMA"
LAKEBASE_OWNER=(uv run --quiet --frozen --project "$APP_DIR" python "$ROOT/scripts/lakebase_owner.py"
  --profile "$PROFILE" --endpoint "$LB_ENDPOINT" --database "$LB_DATABASE" --schema "$LB_SCHEMA" --app-role "$APP_SP")
if ! "${LAKEBASE_OWNER[@]}"; then
  echo "  STOP: the Studio tables in Lakebase are not ready for the app. The app was not started."
  echo "  Send this output to the Kilnworks team."
  exit 1
fi

echo
echo "Step 8 of 12: USE CATALOG and CREATE SCHEMA for the app service principal."
databricks grants update catalog "$CATALOG" -p "$PROFILE" --json "{\"changes\": [
  {\"principal\": \"$APP_SP\", \"add\": [\"USE_CATALOG\", \"CREATE_SCHEMA\"]}]}" >/dev/null
echo "  Done."

echo
echo "Step 9 of 12: share the app with the users group (Can use)."
# The bundle also declares this. We add it here again (additive, never removes access),
# because Studio cannot read the app sharing list and asks for it at setup.
databricks apps update-permissions "$APP_NAME" -p "$PROFILE" --json '{"access_control_list": [
  {"group_name": "users", "permission_level": "CAN_USE"}]}' >/dev/null
databricks apps get-permissions "$APP_NAME" -p "$PROFILE" -o json | json '
for a in d.get("access_control_list", []):
    who = a.get("group_name") or a.get("user_name") or a.get("service_principal_name")
    print("  " + who + ": " + ", ".join(p["permission_level"] for p in a.get("all_permissions", [])))'
echo "  In the Studio setup page, click: I have shared the app."

echo
echo "Step 10 of 12: landing schema, runs table and landing code."
# The runs table has its own schema, <catalog>.landing. The DQX bundle sets the grants of the Studio
# schema at each deploy, and so removed the access of the agency service principals (workspace test,
# 18 Oct 2026). The bundle does not manage the landing schema, so its grants stay.
RUNS_SCHEMA="$CATALOG.landing"
RUNS_TABLE="$RUNS_SCHEMA.kw_landing_runs"
OLD_RUNS_TABLE="$CATALOG.studio.kw_landing_runs"
run_sql() { databricks experimental aitools tools query --warehouse "$WAREHOUSE_ID" -p "$PROFILE" "$1" >/dev/null; }
run_sql "CREATE SCHEMA IF NOT EXISTS \`$CATALOG\`.\`landing\`
  COMMENT 'Kilnworks landing runs. Not managed by the DQX bundle, so deploys keep its grants.'"
# The schema owner is kilnworks_owner_sp (set below). MANAGE on the catalog lets the deploying user give
# access, but gives it no access itself (workspace test, 18 Oct 2026: "User does not have CREATE TABLE
# and USE SCHEMA on Schema"). So the user gives itself the access that this step needs.
databricks grants update schema "$RUNS_SCHEMA" -p "$PROFILE" --json "{\"changes\": [
  {\"principal\": \"$ME\", \"add\": [\"USE_SCHEMA\", \"CREATE_TABLE\", \"SELECT\", \"MODIFY\"]}]}" >/dev/null \
  || { echo "  STOP: could not give $ME access to $RUNS_SCHEMA. You need MANAGE on $CATALOG."; exit 1; }
NEW_RUNS_TABLE=0
databricks tables get "$RUNS_TABLE" -p "$PROFILE" >/dev/null 2>&1 || NEW_RUNS_TABLE=1
[ $NEW_RUNS_TABLE -eq 0 ] || run_sql "CREATE TABLE IF NOT EXISTS \`$CATALOG\`.\`landing\`.\`kw_landing_runs\` (
     run_id STRING, source_table STRING, silver_table STRING, quarantine_table STRING,
     load_mode STRING, watermark_column STRING, last_value STRING,
     rows_read BIGINT, silver_rows BIGINT, quarantine_rows BIGINT, error_rows BIGINT, warning_rows BIGINT,
     status STRING, message STRING, start_time TIMESTAMP, end_time TIMESTAMP)
   COMMENT 'Kilnworks landing runs: one row for each table and run.'"
# One time: copy the runs from the old place, so "new rows only" keeps the last value of each table.
if [ $NEW_RUNS_TABLE -eq 1 ] && databricks tables get "$OLD_RUNS_TABLE" -p "$PROFILE" >/dev/null 2>&1; then
  # The old table belongs to kilnworks_owner_sp. With MANAGE, the user can give itself read access.
  databricks grants update table "$OLD_RUNS_TABLE" -p "$PROFILE" --json "{\"changes\": [
    {\"principal\": \"$ME\", \"add\": [\"SELECT\"]}]}" >/dev/null 2>&1 || true
  run_sql "INSERT INTO \`$CATALOG\`.\`landing\`.\`kw_landing_runs\` SELECT * FROM \`$CATALOG\`.\`studio\`.\`kw_landing_runs\`" \
    && echo "  Runs copied from $OLD_RUNS_TABLE (old place, not used now)." \
    || echo "  WARNING: could not copy the runs from $OLD_RUNS_TABLE. New-rows values start again."
fi
SCHEMA_OWNER="$(databricks schemas get "$RUNS_SCHEMA" -p "$PROFILE" -o json | json 'print(d.get("owner",""))')"
if [ "$SCHEMA_OWNER" != "$OWNER_APP_ID" ]; then
  run_sql "ALTER SCHEMA \`$CATALOG\`.\`landing\` OWNER TO \`$OWNER_APP_ID\`" \
    && echo "  $RUNS_SCHEMA: owner is now $OWNER_SP." \
    || echo "  WARNING: could not make $OWNER_SP the owner of $RUNS_SCHEMA."
fi
RUNS_OWNER="$(databricks tables get "$RUNS_TABLE" -p "$PROFILE" -o json | json 'print(d.get("owner",""))')"
if [ "$RUNS_OWNER" != "$OWNER_APP_ID" ]; then
  run_sql "ALTER TABLE \`$CATALOG\`.\`landing\`.\`kw_landing_runs\` OWNER TO \`$OWNER_APP_ID\`" \
    && echo "  $RUNS_TABLE: owner is now $OWNER_SP." \
    || echo "  WARNING: could not make $OWNER_SP the owner of $RUNS_TABLE."
else
  echo "  $RUNS_TABLE is there. Owner: $OWNER_SP."
fi
# The app reads the runs (Landing tab, alerts). The agency service principals get their access in
# kilnworks-onboard-agency.sh.
databricks grants update schema "$RUNS_SCHEMA" -p "$PROFILE" --json "{\"changes\": [
  {\"principal\": \"$APP_SP\", \"add\": [\"USE_SCHEMA\", \"SELECT\", \"MODIFY\", \"CREATE_TABLE\"]}]}" >/dev/null
echo "  App service principal: read and write on $RUNS_SCHEMA."
cd "$ROOT/pipeline"
databricks bundle validate -t "$TARGET" -p "$PROFILE" >/dev/null
databricks bundle deploy -t "$TARGET" -p "$PROFILE"
echo "  Landing code deployed to /Workspace/Shared/kilnworks/pipeline/files/src."

echo
echo "Step 11 of 12: AI model services."
# Counter, not ${#AI_SCHEMAS[@]}: safe with "set -u" on the bash 3.2 of macOS.
AI_COUNT=0
for _ in ${AI_SCHEMAS[@]+"${AI_SCHEMAS[@]}"}; do AI_COUNT=$((AI_COUNT + 1)); done
if [ "$AI_COUNT" -eq 0 ]; then
  echo "  Default: system.ai only. Databricks gives access to all account users. Nothing to do."
  echo "  To add a schema of your own model services, run again with --ai-schema <catalog.schema>."
else
  for cs in ${AI_SCHEMAS[@]+"${AI_SCHEMAS[@]}"}; do
    grant_ai_schema "$cs" "$APP_SP" \
      || { echo "  STOP: you must own $cs or have MANAGE on it. Then run this script again."; exit 1; }
  done
fi

echo
echo "Step 12 of 12: start the app."
# Last, so all that the app needs (landing schema, runs table, AI access) is there when it starts.
# Run it from the Studio bundle folder: step 10 changed to the pipeline bundle, which has no app.
cd "$APP_DIR"
databricks bundle run "$APP_KEY" -t "$TARGET" -p "$PROFILE"

echo
echo "Check the result."
FAILED=0
ok() { echo "  OK       $1"; }
miss() { echo "  MISSING  $1"; FAILED=1; }
STATE="$(databricks apps get "$APP_NAME" -p "$PROFILE" -o json | json 'print(d.get("app_status",{}).get("state",""))')"
if [ "$STATE" = "RUNNING" ]; then ok "app $APP_NAME is running"; else miss "app $APP_NAME is not running (state: $STATE)"; fi
CAT_OWNER="$(databricks catalogs get "$CATALOG" -p "$PROFILE" -o json | json 'print(d.get("owner",""))')"
if [ "$CAT_OWNER" = "$OWNER_APP_ID" ]; then ok "catalog $CATALOG owner is $OWNER_SP"; else miss "catalog $CATALOG owner is $CAT_OWNER, not $OWNER_SP"; fi
RUNS_OWNER="$(databricks tables get "$RUNS_TABLE" -p "$PROFILE" -o json | json 'print(d.get("owner",""))')"
if [ "$RUNS_OWNER" = "$OWNER_APP_ID" ]; then ok "table $RUNS_TABLE owner is $OWNER_SP"; else miss "table $RUNS_TABLE owner is $RUNS_OWNER"; fi
APP_RUNS_PRIVS="$(databricks grants get-effective schema "$RUNS_SCHEMA" --principal "$APP_SP" -p "$PROFILE" -o json | json '
print(" ".join(sorted({p.get("privilege","") for a in d.get("privilege_assignments", []) for p in a.get("privileges", [])})))')"
if [[ " $APP_RUNS_PRIVS " == *" USE_SCHEMA "* && " $APP_RUNS_PRIVS " == *" SELECT "* ]]; then
  ok "app can read the runs in $RUNS_SCHEMA"
else
  miss "app cannot read the runs in $RUNS_SCHEMA"
fi
if "${LAKEBASE_OWNER[@]}" --check >/dev/null 2>&1; then
  ok "Lakebase: the app can change all Studio tables (owner role kilnworks_studio_owner)"
else
  miss "Lakebase: some Studio tables are not ready. Run this script again"
fi
if databricks workspace get-status /Workspace/Shared/kilnworks/pipeline/files/src/landing_job.py -p "$PROFILE" >/dev/null 2>&1; then
  ok "landing code is in the workspace"
else
  miss "landing code is not in the workspace"
fi
for cs in ${AI_SCHEMAS[@]+"${AI_SCHEMAS[@]}"}; do
  [ "$cs" = "system.ai" ] || check_ai_schema "$cs" "$APP_SP" || FAILED=1
done
[ $FAILED -eq 0 ] || echo "  Some checks failed. Fix them, then run this script again."

echo
echo "Kilnworks deploy done. Open the app URL above and complete the setup page, if it shows."
echo "Then run, for each agency catalog: bash scripts/kilnworks-onboard-agency.sh <catalog> $PROFILE --warehouse-id $WAREHOUSE_ID"
