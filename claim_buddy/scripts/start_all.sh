#!/usr/bin/env bash
# Start every Claim Buddy service in the background, from the claim_buddy folder:
#   scripts/start_all.sh          then open http://127.0.0.1:8400/
#   scripts/stop_all.sh           to stop them
# Logs go to data/logs/<name>.log. Settings come from the environment (see README.md); without
# Ollama, run with CLAIM_BUDDY_POLICY_RETRIEVER=lookup CLAIM_BUDDY_LLM=none (the defaults below).
set -euo pipefail
cd "$(dirname "$0")/.."
export CLAIM_BUDDY_POLICY_RETRIEVER="${CLAIM_BUDDY_POLICY_RETRIEVER:-lookup}"
export CLAIM_BUDDY_LLM="${CLAIM_BUDDY_LLM:-none}"
export CLAIM_BUDDY_PHOTO_ROOT="${CLAIM_BUDDY_PHOTO_ROOT:-$HOME/CLAIM-CMEV/data/raw/CarDD_release/CarDD_COCO/test2017}"
export OTEL_INSTRUMENTATION_A2A_SDK_ENABLED=false
mkdir -p data/logs data/pids

start() {   # name, python, module, health URL
  local name=$1 py=$2 module=$3 health=$4
  if [[ -f data/pids/$name.pid ]] && kill -0 "$(cat data/pids/$name.pid)" 2>/dev/null; then
    echo "  $name already running"; return
  fi
  nohup "$py" -m "$module" > "data/logs/$name.log" 2>&1 &
  echo $! > "data/pids/$name.pid"
  for _ in $(seq 1 90); do
    if curl -s -o /dev/null -m 1 "$health"; then echo "  $name  $health"; return; fi
    if ! kill -0 "$(cat data/pids/$name.pid)" 2>/dev/null; then echo "  $name FAILED: see data/logs/$name.log"; exit 1; fi
    sleep 1
  done
  echo "  $name did not answer in 90 s: see data/logs/$name.log"; exit 1
}

echo "Starting Claim Buddy (photos from $CLAIM_BUDDY_PHOTO_ROOT)"
start damage        .venv-damage/bin/python mcp_servers.damage_estimation.server http://127.0.0.1:8201/mcp
start policy_admin  .venv/bin/python        mcp_servers.policy_admin.server      http://127.0.0.1:8202/mcp
start workshops     .venv/bin/python        mcp_servers.workshops.server         http://127.0.0.1:8203/mcp
start notifications .venv/bin/python        mcp_servers.notifications.server     http://127.0.0.1:8204/mcp
start invoices      .venv/bin/python        mcp_servers.invoices.server          http://127.0.0.1:8205/mcp
start payments      .venv/bin/python        mcp_servers.payments.server          http://127.0.0.1:8206/mcp
start underwriting  .venv/bin/python        agents.underwriting_agent.a2a_server http://127.0.0.1:8301/.well-known/agent-card.json
start finance       .venv/bin/python        agents.finance_agent.a2a_server      http://127.0.0.1:8302/.well-known/agent-card.json
start desk          .venv/bin/python        ui.desk                              http://127.0.0.1:8400/
echo "Ready: open http://127.0.0.1:8400/"
