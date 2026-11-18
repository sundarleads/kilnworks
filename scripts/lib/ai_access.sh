# shellcheck shell=bash
# Kilnworks: access to AI model services in extra schemas (built on Databricks Labs DQX).
# Made by Yougasundar Panneer Selvam on 18 Oct 2026. kilnworks-deploy.sh (step 11) and kilnworks-ai-access.sh source this file.
#
# Default: Kilnworks uses the model services in system.ai. Databricks gives access to them to all
# account users, so nothing is needed. For each extra schema (catalog.schema), the app service
# principal and the Kilnworks users get USE CATALOG, USE SCHEMA and EXECUTE. Unity Catalog applies
# the schema grant to all model services in the schema, also to model services added later.
# AI features run as the signed-in user, and the model list in Settings > AI also uses the app.
# Needs: PROFILE and the json() function of the calling script.

AI_USERS_PRINCIPAL="account users"

ai_schema_valid() {  # ai_schema_valid <catalog.schema>
  [[ "$1" =~ ^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$ ]]
}

# grant_ai_schema <catalog.schema> <app service principal>: 0 when all grants are done.
grant_ai_schema() {
  local cs="$1" app="$2" catalog="${1%%.*}" rc=0 p out
  if [ "$cs" = "system.ai" ]; then
    echo "  system.ai: Databricks gives access to all account users. Nothing to do."
    return 0
  fi
  for p in "$app" "$AI_USERS_PRINCIPAL"; do
    if out="$(databricks grants update catalog "$catalog" -p "$PROFILE" --json "{\"changes\": [
          {\"principal\": \"$p\", \"add\": [\"USE_CATALOG\"]}]}" 2>&1)" \
       && out="$(databricks grants update schema "$cs" -p "$PROFILE" --json "{\"changes\": [
          {\"principal\": \"$p\", \"add\": [\"USE_SCHEMA\", \"EXECUTE\"]}]}" 2>&1)"; then
      echo "  OK       $p: USE CATALOG on $catalog; USE SCHEMA, EXECUTE on $cs"
    else
      echo "  FAILED   $p on $cs. Databricks said: $(echo "$out" | tail -2 | tr '\n' ' ')"
      rc=1
    fi
  done
  return $rc
}

# check_ai_schema <catalog.schema> <app service principal>: prints OK or MISSING, returns 1 on MISSING.
check_ai_schema() {
  local have
  have="$(databricks grants get-effective schema "$1" --principal "$2" -p "$PROFILE" -o json 2>/dev/null | json '
out = {p.get("privilege") for a in d.get("privilege_assignments", []) for p in a.get("privileges", [])}
print(" ".join(sorted(x for x in out if x)))' || true)"
  if [[ " $have " == *" EXECUTE "* && " $have " == *" USE_SCHEMA "* ]] || [[ " $have " == *" ALL_PRIVILEGES "* ]]; then
    echo "  OK       AI models in $1: the app can use them"
    return 0
  fi
  echo "  MISSING  AI models in $1: the app has no USE SCHEMA or EXECUTE"
  return 1
}
