#!/usr/bin/env bash
# Live, labelled view of every backend service's log, from the claim_buddy folder:
#   scripts/tail_logs.sh              every service
#   scripts/tail_logs.sh underwriting finance    just those
# Ctrl-C to stop watching (the services themselves keep running).
set -euo pipefail
cd "$(dirname "$0")/.."

ALL=(damage policy_admin workshops notifications invoices payments underwriting finance desk)
NAMES=("$@")
[[ ${#NAMES[@]} -eq 0 ]] && NAMES=("${ALL[@]}")

FILES=()
for name in "${NAMES[@]}"; do
  f="data/logs/$name.log"
  [[ -f $f ]] && FILES+=("$f") || echo "no log yet for $name (is it running? scripts/start_all.sh)" >&2
done
[[ ${#FILES[@]} -eq 0 ]] && exit 1

pids=()
cleanup() { kill "${pids[@]}" 2>/dev/null || true; }
trap cleanup EXIT INT TERM

for f in "${FILES[@]}"; do
  name=$(basename "$f" .log)
  tail -n 10 -F "$f" 2>/dev/null | sed -u "s/^/[$name] /" &
  pids+=($!)
done

wait
