# shellcheck shell=bash
# Kilnworks: the role "Service Principal: User" for the deploying user (built on Databricks Labs DQX).
# Made by Yougasundar Panneer Selvam on 18 Oct 2026. kilnworks-deploy.sh and kilnworks-onboard-agency.sh source this file.
#
# A job can run as a service principal only when the deploying user has the role
# "Service Principal: User" on it. The creator of a service principal is its Manager, but a
# Manager does not get the User role. So:
# - The scripts check the role just after they make the service principal (a test job that runs
#   as it is made and deleted at once).
# - With KILNWORKS_ACCOUNT_ID set, the scripts give the role with the workspace rule-set API.
# - Without it, the scripts stop (exit 2) and show the clicks. This is one time for each
#   service principal.
# Needs: PROFILE, ME and the json() function of the calling script.

RULE_SETS_API="/api/2.0/preview/accounts/access-control/rule-sets"

# sp_user_role_check <application id>: 0 when the role is there, 1 when it is missing.
# Other errors stop the script.
sp_user_role_check() {
  local out job_id
  if out="$(databricks jobs create -p "$PROFILE" -o json --json "{\"name\": \"kilnworks-run-as-check\",
      \"max_concurrent_runs\": 1, \"run_as\": {\"service_principal_name\": \"$1\"}}" 2>&1)"; then
    job_id="$(echo "$out" | json 'print(d["job_id"])')"
    databricks jobs delete "$job_id" -p "$PROFILE" >/dev/null 2>&1 \
      || echo "  WARNING: delete the test job kilnworks-run-as-check ($job_id) in the Jobs page."
    return 0
  fi
  if echo "$out" | grep -qi "servicePrincipal.user\|service principal user\|run_as\|run as"; then
    return 1
  fi
  echo "  ERROR: the role check failed: $out"
  exit 1
}

# sp_user_role_give <application id>: adds "users/$ME" to roles/servicePrincipal.user.
# The rule set is read first and the other grants stay (the API replaces the full rule set).
sp_user_role_give() {
  local name enc current body
  name="accounts/$KILNWORKS_ACCOUNT_ID/servicePrincipals/$1/ruleSets/default"
  enc="$(python3 -c 'import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1], safe=""))' "$name")"
  current="$(databricks api get "$RULE_SETS_API?name=$enc&etag=" -p "$PROFILE")" || return 1
  body="$(echo "$current" | KW_NAME="$name" KW_ME="users/$ME" python3 -c '
import json, os, sys
d = json.load(sys.stdin)
rules = d.get("grant_rules", [])
user_rule = next((r for r in rules if r.get("role") == "roles/servicePrincipal.user"), None)
if user_rule is None:
    user_rule = {"role": "roles/servicePrincipal.user", "principals": []}
    rules.append(user_rule)
if os.environ["KW_ME"] not in user_rule.setdefault("principals", []):
    user_rule["principals"].append(os.environ["KW_ME"])
name = os.environ["KW_NAME"]
print(json.dumps({"name": name, "rule_set": {"name": name, "grant_rules": rules, "etag": d.get("etag", "")}}))')"
  databricks api put "$RULE_SETS_API" -p "$PROFILE" --json "$body" >/dev/null
}

# ensure_sp_user_role <display name> <application id> <command to run again>
ensure_sp_user_role() {
  if sp_user_role_check "$2"; then
    echo "  Service Principal: User on $1 for $ME: OK."
    return 0
  fi
  if [ -n "${KILNWORKS_ACCOUNT_ID:-}" ]; then
    if sp_user_role_give "$2"; then
      for _ in 1 2 3 4 5 6; do
        if sp_user_role_check "$2"; then
          echo "  Service Principal: User on $1 given to $ME (rule-set API): OK."
          return 0
        fi
        sleep 10
      done
    fi
    echo "  The API could not give the role. Do it by hand:"
  fi
  echo
  echo "  STOP (one time for $1). Give yourself the role \"Service Principal: User\":"
  echo "    Settings > Identity and access > Service principals > $1 > Permissions >"
  echo "    Grant access > $ME > Service Principal: User > Save."
  echo "  Then run again: $3"
  echo "  (To do this step automatically, set KILNWORKS_ACCOUNT_ID. See docs/setup.md.)"
  exit 2
}
