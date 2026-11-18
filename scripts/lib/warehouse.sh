# shellcheck shell=bash
# Kilnworks: select the SQL warehouse (built on Databricks Labs DQX).
# Made by Yougasundar Panneer Selvam on 18 Oct 2026. kilnworks-deploy.sh and kilnworks-onboard-agency.sh source this file.
# Needs: PROFILE of the calling script.

# pick_warehouse <wanted id or empty>: prints the warehouse ID. Stops the script when there is none.
# With an ID: that warehouse must be in the workspace. Without an ID: a serverless warehouse
# first, then the smallest size.
pick_warehouse() {
  local wanted="$1" picked
  if [ -n "$wanted" ] && ! [[ "$wanted" =~ ^[A-Za-z0-9]+$ ]]; then
    echo "  STOP: warehouse ID \"$wanted\" is not correct. It can have letters and digits only." >&2
    exit 1
  fi
  picked="$(databricks warehouses list -p "$PROFILE" -o json | KW_WH="$wanted" python3 -c '
import json, os, sys
d = json.load(sys.stdin) or []
want = os.environ["KW_WH"]
sizes = ["2X-Small", "X-Small", "Small", "Medium", "Large", "X-Large", "2X-Large", "3X-Large", "4X-Large"]
def key(w):
    return (0 if w.get("enable_serverless_compute") else 1,
            sizes.index(w.get("cluster_size")) if w.get("cluster_size") in sizes else 99)
pick = [w for w in d if w.get("id") == want] if want else sorted(d, key=key)
print(pick[0]["id"] if pick else "")')"
  if [ -z "$picked" ] && [ -n "$wanted" ]; then
    echo "  STOP: warehouse $wanted is not in this workspace (profile $PROFILE)." >&2
    echo "  Find the ID in SQL Warehouses > (warehouse) > Overview." >&2
    exit 1
  fi
  if [ -z "$picked" ]; then
    echo "  STOP: no SQL warehouse found. Create one, then run this script again." >&2
    exit 1
  fi
  echo "$picked"
}
