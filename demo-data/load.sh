#!/usr/bin/env bash
# Kilnworks demo data loader. Runs each SQL file in this folder, one statement at a time, in order.
# Usage: bash demo-data/load.sh [profile] [file.sql]
# Without a file, it runs each .sql file in demo-data/ (not in increments/).
# Uses the smallest serverless SQL warehouse (or KILNWORKS_WAREHOUSE_ID).
set -euo pipefail
PROFILE="${1:-DEFAULT}"
DIR="$(cd "$(dirname "$0")" && pwd)"
WAREHOUSE_ID="${KILNWORKS_WAREHOUSE_ID:-$(databricks warehouses list -p "$PROFILE" -o json | python3 -c '
import json, sys
d = json.load(sys.stdin) or []
sizes = ["2X-Small", "X-Small", "Small", "Medium", "Large"]
d.sort(key=lambda w: (0 if w.get("enable_serverless_compute") else 1,
                      sizes.index(w["cluster_size"]) if w.get("cluster_size") in sizes else 99))
print(d[0]["id"] if d else "")')}"
[ -n "$WAREHOUSE_ID" ] || { echo "No SQL warehouse found."; exit 1; }
echo "Warehouse: $WAREHOUSE_ID"
FILES=("$DIR"/*.sql)
[ -n "${2:-}" ] && FILES=("$2")
for f in "${FILES[@]}"; do
  echo "File: $(basename "$f")"
  # Split on ';' at the end of a line. Remove full-line comments first.
  python3 - "$f" > "$DIR/.statements" <<'PY'
import sys
text = "\n".join(l for l in open(sys.argv[1]).read().splitlines() if not l.strip().startswith("--"))
parts = [p.strip() for p in text.split(";\n") if p.strip()]
parts = [p.rstrip(";") for p in parts]
print("\x1e".join(parts), end="")
PY
  i=0
  while IFS= read -r -d $'\x1e' stmt || [ -n "$stmt" ]; do
    i=$((i + 1))
    echo "  Statement $i: $(echo "$stmt" | head -1 | cut -c1-70)"
    databricks experimental aitools tools query --warehouse "$WAREHOUSE_ID" -p "$PROFILE" "$stmt"
  done < "$DIR/.statements"
  rm -f "$DIR/.statements"
done
echo "Demo data loaded."
