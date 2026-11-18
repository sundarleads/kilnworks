#!/usr/bin/env bash
# Kilnworks: onboard one agency catalog (built on Databricks Labs DQX).
# Usage: bash scripts/kilnworks-onboard-agency.sh <agency_catalog> [profile] [--warehouse-id <id>]
#   --warehouse-id  use the same warehouse as kilnworks-deploy.sh. Without it, the script selects one.
# Example: bash scripts/kilnworks-onboard-agency.sh community_grants gen-si-workspace
#
# Each step checks first. You can run it again. Run scripts/kilnworks-deploy.sh before this script.
# 1. Makes sure the schemas bronze, silver and quarantine exist.
# 2. Studio (app service principal and Studio task runner): read access to bronze only.
# 3. Creates the agency service principal kilnworks-runner-<catalog>, and checks that you have the role
#    "Service Principal: User" on it. The first time, the script stops and shows the clicks
#    (or gives the role itself when KILNWORKS_ACCOUNT_ID is set).
# 4. Gives it access to this agency catalog only (schema level), and to the Kilnworks runs table.
# 5. Creates or updates the agency landing job kilnworks-landing-<catalog> (runs as that service principal).
# 6. Lets Kilnworks start the job (app service principal: Can manage run).
# 7. Checks the result and prints each access with OK or MISSING.
# The deploying user must own the agency catalog or have MANAGE on it.
# Optional: KILNWORKS_ACCOUNT_ID (Databricks account ID) lets the script give the role of step 3.
set -euo pipefail

AGENCY=""
PROFILE="DEFAULT"
WAREHOUSE_ARG="${KILNWORKS_WAREHOUSE_ID:-}"
usage() { echo "Usage: bash scripts/kilnworks-onboard-agency.sh <agency_catalog> [profile] [--warehouse-id <id>]"; exit 1; }
POSITIONAL=0
while [ $# -gt 0 ]; do
  case "$1" in
    --warehouse-id) [ $# -ge 2 ] || usage; WAREHOUSE_ARG="$2"; shift 2 ;;
    --warehouse-id=*) WAREHOUSE_ARG="${1#*=}"; shift ;;
    -*) echo "Unknown option: $1"; usage ;;
    *) POSITIONAL=$((POSITIONAL + 1))
       case $POSITIONAL in 1) AGENCY="$1" ;; 2) PROFILE="$1" ;; *) usage ;; esac
       shift ;;
  esac
done
[ -n "$AGENCY" ] || usage
[[ "$AGENCY" =~ ^[A-Za-z0-9_-]+$ ]] || { echo "Catalog name can have letters, digits, _ and - only."; exit 1; }
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
STUDIO_CATALOG="${KILNWORKS_CATALOG:-kilnworks}"
# The runs table has its own schema (see kilnworks-deploy.sh step 10). The DQX bundle does not manage it.
RUNS_SCHEMA="landing"
RUNS_TABLE="$STUDIO_CATALOG.$RUNS_SCHEMA.kw_landing_runs"
STUDIO_RUNNER="${KILNWORKS_RUNNER_SP:-kilnworks_runner_sp}"
AGENCY_RUNNER="kilnworks-runner-$AGENCY"
AGENCY_JOB="kilnworks-landing-$AGENCY"
APP_NAME="kilnworks-studio"
CODE_ROOT="/Workspace/Shared/kilnworks/pipeline/files"
DQX_VERSION="0.16.0"

json() { python3 -c "import json,sys; d=json.load(sys.stdin); $1"; }
sp_app_id() {  # sp_app_id <display name>  (empty when missing)
  databricks service-principals list -p "$PROFILE" -o json --filter "displayName eq '$1'" \
    | json 'print((d[0].get("applicationId","") if d else ""))'
}
# shellcheck source=lib/sp_user_role.sh
source "$ROOT/scripts/lib/sp_user_role.sh"
# shellcheck source=lib/warehouse.sh
source "$ROOT/scripts/lib/warehouse.sh"

echo "Kilnworks onboard agency: $AGENCY. Profile: $PROFILE"
ME="$(databricks current-user me -p "$PROFILE" -o json | json 'print(d["userName"])')"

WAREHOUSE_ID="$(pick_warehouse "$WAREHOUSE_ARG")"
echo "Warehouse: $WAREHOUSE_ID"
sql() { databricks experimental aitools tools query --warehouse "$WAREHOUSE_ID" -p "$PROFILE" "$1" >/dev/null; }

STUDIO_RUNNER_ID="$(sp_app_id "$STUDIO_RUNNER")"
APP_SP="$(databricks apps get "$APP_NAME" -p "$PROFILE" -o json 2>/dev/null | json 'print(d.get("service_principal_client_id",""))' || true)"
[ -n "$STUDIO_RUNNER_ID" ] && [ -n "$APP_SP" ] || { echo "Kilnworks is not deployed. Run scripts/kilnworks-deploy.sh first."; exit 1; }
databricks tables get "$RUNS_TABLE" -p "$PROFILE" >/dev/null 2>&1 \
  || { echo "Table $RUNS_TABLE not found. Run scripts/kilnworks-deploy.sh first."; exit 1; }
databricks workspace get-status "$CODE_ROOT/src/landing_job.py" -p "$PROFILE" >/dev/null 2>&1 \
  || { echo "Landing code not found in $CODE_ROOT. Run scripts/kilnworks-deploy.sh first."; exit 1; }

grant() {  # grant <securable type> <full name> <principal> <privileges as JSON list>
  databricks grants update "$1" "$2" -p "$PROFILE" --json "{\"changes\": [
    {\"principal\": \"$3\", \"add\": $4}]}" >/dev/null
}
revoke() {  # revoke <securable type> <full name> <principal> <privileges as JSON list>
  databricks grants update "$1" "$2" -p "$PROFILE" --json "{\"changes\": [
    {\"principal\": \"$3\", \"remove\": $4}]}" >/dev/null
}

echo
echo "Step 1 of 7: schemas bronze, silver and quarantine."
databricks catalogs get "$AGENCY" -p "$PROFILE" >/dev/null 2>&1 \
  || { echo "  Catalog $AGENCY not found, or you have no access to it. It must exist, and you must own it"
       echo "  or have MANAGE and USE CATALOG on it."; exit 1; }
for SCHEMA in bronze silver quarantine; do
  sql "CREATE SCHEMA IF NOT EXISTS \`$AGENCY\`.\`$SCHEMA\`"
  echo "  $AGENCY.$SCHEMA is there."
done

echo
echo "Step 2 of 7: Studio read access to bronze (profiling and checks)."
for P in "$STUDIO_RUNNER_ID" "$APP_SP"; do
  grant catalog "$AGENCY" "$P" '["USE_CATALOG"]'
  grant schema "$AGENCY.bronze" "$P" '["USE_SCHEMA", "SELECT"]'
done
# Older Kilnworks versions gave the Studio task runner write access. The agency runner has it now.
for SCHEMA in silver quarantine; do
  revoke schema "$AGENCY.$SCHEMA" "$STUDIO_RUNNER_ID" '["CREATE_TABLE", "MODIFY"]' || true
done
echo "  Done. Studio can read $AGENCY.bronze. Studio cannot write silver or quarantine."

echo
echo "Step 3 of 7: agency service principal $AGENCY_RUNNER."
SP_JSON="$(databricks service-principals list -p "$PROFILE" -o json --filter "displayName eq '$AGENCY_RUNNER'" \
  | json 'print(json.dumps(d[0]) if d else "")')"
if [ -z "$SP_JSON" ]; then
  # Use the create result: a new service principal can take some seconds to show in the list.
  SP_JSON="$(databricks service-principals create --display-name "$AGENCY_RUNNER" -p "$PROFILE" -o json)"
  echo "  Created."
else
  echo "  Already there."
fi
RUNNER_ID="$(echo "$SP_JSON" | json 'print(d["applicationId"])')"
RUNNER_SCIM_ID="$(echo "$SP_JSON" | json 'print(d["id"])')"
echo "  Application ID: $RUNNER_ID"
databricks service-principals patch "$RUNNER_SCIM_ID" -p "$PROFILE" --json '{
  "schemas": ["urn:ietf:params:scim:api:messages:2.0:PatchOp"],
  "Operations": [{"op": "add", "path": "entitlements", "value": [{"value": "workspace-access"}]}]}' >/dev/null
echo "  Entitlement: Workspace access."
ensure_sp_user_role "$AGENCY_RUNNER" "$RUNNER_ID" "bash scripts/kilnworks-onboard-agency.sh $AGENCY $PROFILE${WAREHOUSE_ARG:+ --warehouse-id $WAREHOUSE_ARG}"

echo
echo "Step 4 of 7: access for $AGENCY_RUNNER (this agency catalog only)."
grant catalog "$AGENCY" "$RUNNER_ID" '["USE_CATALOG"]'
grant schema "$AGENCY.bronze" "$RUNNER_ID" '["USE_SCHEMA", "SELECT"]'
for SCHEMA in silver quarantine; do
  grant schema "$AGENCY.$SCHEMA" "$RUNNER_ID" '["USE_SCHEMA", "SELECT", "MODIFY", "CREATE_TABLE"]'
done
grant catalog "$STUDIO_CATALOG" "$RUNNER_ID" '["USE_CATALOG"]'
grant schema "$STUDIO_CATALOG.$RUNS_SCHEMA" "$RUNNER_ID" '["USE_SCHEMA"]'
grant table "$RUNS_TABLE" "$RUNNER_ID" '["SELECT", "MODIFY"]'
echo "  Done. bronze: read. silver, quarantine: read, write, create table. Runs table: read, write."

echo
echo "Step 5 of 7: landing job $AGENCY_JOB."
JOB_JSON="$(CATALOG="$AGENCY" RUNNER_NAME="$AGENCY_RUNNER" RUNNER_APP_ID="$RUNNER_ID" CODE_ROOT="$CODE_ROOT" \
  STUDIO_CATALOG="$STUDIO_CATALOG" RUNS_SCHEMA="$RUNS_SCHEMA" DQX_VERSION="$DQX_VERSION" \
  python3 -c '
import os, string, sys
text = open(sys.argv[1]).read()
print(string.Template(text).substitute({k: os.environ[k] for k in
    ["CATALOG", "RUNNER_NAME", "RUNNER_APP_ID", "CODE_ROOT", "STUDIO_CATALOG", "RUNS_SCHEMA", "DQX_VERSION"]}))
' "$ROOT/pipeline/agency_job.json.template")"
JOB_ID="$(databricks jobs list -p "$PROFILE" --name "$AGENCY_JOB" -o json | json 'print(d[0]["job_id"] if d else "")')"
set +e
if [ -n "$JOB_ID" ]; then
  OUT="$(databricks jobs reset -p "$PROFILE" --json "{\"job_id\": $JOB_ID, \"new_settings\": $JOB_JSON}" 2>&1)"
else
  OUT="$(databricks jobs create -p "$PROFILE" --json "$JOB_JSON" -o json 2>&1)"
fi
RC=$?
set -e
if [ $RC -ne 0 ]; then
  echo "  Could not create or update the job. Databricks said:"
  echo "$OUT" | tail -3 | sed 's/^/    /'
  if echo "$OUT" | grep -qi "servicePrincipal.user\|service principal user\|run_as"; then
    echo
    echo "  To let the job run as $AGENCY_RUNNER, give yourself this role one time:"
    echo "  Settings > Identity and access > Service principals > $AGENCY_RUNNER > Permissions >"
    echo "  Grant access > $ME > Service Principal: User > Save. Then run this script again."
  fi
  exit 2
fi
[ -n "$JOB_ID" ] || JOB_ID="$(echo "$OUT" | json 'print(d["job_id"])')"
echo "  Job ID: $JOB_ID. It runs as $AGENCY_RUNNER."

echo
echo "Step 6 of 7: let Kilnworks start the job."
databricks jobs update-permissions "$JOB_ID" -p "$PROFILE" --json "{\"access_control_list\": [
  {\"service_principal_name\": \"$APP_SP\", \"permission_level\": \"CAN_MANAGE_RUN\"},
  {\"group_name\": \"users\", \"permission_level\": \"CAN_VIEW\"}]}" >/dev/null
echo "  App service principal: Can manage run. Users: Can view."

echo
echo "Step 7 of 7: check the result."
FAILED=0
check_privs() {  # check_privs <type> <full name> <principal> <label> <required privileges separated by spaces>
  local have
  have="$(databricks grants get-effective "$1" "$2" --principal "$3" -p "$PROFILE" -o json | python3 -c '
import json, sys
d = json.load(sys.stdin)
out = set()
for a in d.get("privilege_assignments", []):
    for p in a.get("privileges", []):
        out.add(p.get("privilege"))
print(" ".join(sorted(x for x in out if x)))')"
  for need in ${5}; do
    if [[ " $have " == *" $need "* || " $have " == *" ALL_PRIVILEGES "* ]]; then
      echo "  OK       $4: $need on $2"
    else
      echo "  MISSING  $4: $need on $2"; FAILED=1
    fi
  done
}
check_privs schema "$AGENCY.bronze" "$RUNNER_ID" "$AGENCY_RUNNER" "USE_SCHEMA SELECT"
check_privs schema "$AGENCY.silver" "$RUNNER_ID" "$AGENCY_RUNNER" "USE_SCHEMA SELECT MODIFY CREATE_TABLE"
check_privs schema "$AGENCY.quarantine" "$RUNNER_ID" "$AGENCY_RUNNER" "USE_SCHEMA SELECT MODIFY CREATE_TABLE"
check_privs schema "$STUDIO_CATALOG.$RUNS_SCHEMA" "$RUNNER_ID" "$AGENCY_RUNNER" "USE_SCHEMA"
check_privs table "$RUNS_TABLE" "$RUNNER_ID" "$AGENCY_RUNNER" "SELECT MODIFY"
RUN_AS="$(databricks jobs get "$JOB_ID" -p "$PROFILE" -o json | json 'print(d["settings"].get("run_as",{}).get("service_principal_name",""))')"
if [ "$RUN_AS" = "$RUNNER_ID" ]; then echo "  OK       job $AGENCY_JOB runs as $AGENCY_RUNNER"; else echo "  MISSING  job run_as"; FAILED=1; fi
[ $FAILED -eq 0 ] || { echo; echo "Some access is missing. Fix it, then run this script again."; exit 3; }

echo
echo "Agency $AGENCY is onboarded."
echo "Next: in Kilnworks, open a table of $AGENCY > Landing tab > Save. The access check then runs."
