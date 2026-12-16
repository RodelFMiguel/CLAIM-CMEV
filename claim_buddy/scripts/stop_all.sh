#!/usr/bin/env bash
# Stop the services started by scripts/start_all.sh (only those, by their recorded process ids).
cd "$(dirname "$0")/.."
for f in data/pids/*.pid; do
  [[ -e "$f" ]] || continue
  pid=$(cat "$f"); name=$(basename "$f" .pid)
  if kill "$pid" 2>/dev/null; then echo "  stopped $name"; fi
  rm -f "$f"
done
