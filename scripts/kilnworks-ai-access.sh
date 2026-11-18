#!/usr/bin/env bash
# Kilnworks: give Kilnworks access to the AI model services in extra schemas (built on Databricks Labs DQX).
# Made by Yougasundar Panneer Selvam on 18 Oct 2026.
# Usage: bash scripts/kilnworks-ai-access.sh <catalog.schema> [<catalog.schema> ...] [--profile <profile>]
#
# kilnworks-deploy.sh does the same at step 11 with --ai-schema. Use this script to add a schema
# later without a full deploy. Not needed for system.ai. See scripts/lib/ai_access.sh.
# The deploying user must own the catalog and schema or have MANAGE on them.
set -euo pipefail

PROFILE="DEFAULT"
SCHEMAS=()
APP_NAME="kilnworks-studio"
usage() { echo "Usage: bash scripts/kilnworks-ai-access.sh <catalog.schema> [<catalog.schema> ...] [--profile <profile>]"; exit 1; }
while [ $# -gt 0 ]; do
  case "$1" in
    --profile) [ $# -ge 2 ] || usage; PROFILE="$2"; shift 2 ;;
    --profile=*) PROFILE="${1#*=}"; shift ;;
    -*) echo "Unknown option: $1"; usage ;;
    *) SCHEMAS+=("$1"); shift ;;
  esac
done
[ ${#SCHEMAS[@]} -gt 0 ] || usage
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
json() { python3 -c "import json,sys; d=json.load(sys.stdin); $1"; }
# shellcheck source=lib/ai_access.sh
source "$ROOT/scripts/lib/ai_access.sh"
for cs in "${SCHEMAS[@]}"; do
  ai_schema_valid "$cs" || { echo "\"$cs\" is not catalog.schema (letters, digits, _ and - only)."; exit 1; }
done

echo "Kilnworks AI access. Profile: $PROFILE"
APP_SP="$(databricks apps get "$APP_NAME" -p "$PROFILE" -o json 2>/dev/null | json 'print(d.get("service_principal_client_id",""))' || true)"
[ -n "$APP_SP" ] || { echo "  Kilnworks is not deployed. Run scripts/kilnworks-deploy.sh first."; exit 1; }
FAILED=0
for cs in "${SCHEMAS[@]}"; do
  grant_ai_schema "$cs" "$APP_SP" || FAILED=1
  [ "$cs" = "system.ai" ] || check_ai_schema "$cs" "$APP_SP" || FAILED=1
done
[ $FAILED -eq 0 ] || { echo; echo "  Some access is missing. You must own the schema or have MANAGE on it."; exit 3; }
echo
echo "Done. In Kilnworks: Settings > AI > select the catalog, the schema and the model service > Save."
