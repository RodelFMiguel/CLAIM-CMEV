#!/usr/bin/env bash
# Start every Claim Buddy service in the background, from the claim_buddy folder:
#   scripts/start_all.sh          then open http://127.0.0.1:8400/
#   scripts/stop_all.sh           to stop them
# Logs go to data/logs/<name>.log. Settings come from the environment (see README.md); unset ones
# take the defaults in defaults.py: Ollama features only if Ollama is running, CarDD photos from CLAIM-CMEV.
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ ! -x .venv/bin/python ]]; then echo "No .venv: run scripts/setup.sh first."; exit 1; fi
if [[ -f .env ]]; then set -a; source .env; set +a; fi   # local secrets (LangSmith key etc.), not committed
eval "$(.venv/bin/python -c '
import shlex, defaults as d
print("CMEV=" + shlex.quote(str(d.cmev_root())))
for name, value in [("CLAIM_BUDDY_PHOTO_ROOT", d.photo_root()), ("CLAIM_BUDDY_POLICY_RETRIEVER", d.retriever_mode()),
                    ("CLAIM_BUDDY_LLM", d.llm_mode())]:
    print(f"export {name}=" + shlex.quote(str(value)))
' 2>/dev/null)"
MODELS="${CMEV_MODEL_REGISTRY_PATH:-$CMEV/artifacts/models}"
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

echo "Starting Claim Buddy"
echo "  photos from   $CLAIM_BUDDY_PHOTO_ROOT"
if [[ $CLAIM_BUDDY_LLM == ollama ]]; then echo "  Ollama        on: policy search, RAG explanations, message rewording"
else echo "  Ollama        off: policy sections fetched by number, template messages"; fi
if [[ ${LANGSMITH_TRACING:-false} == true ]]; then echo "  LangSmith     on: project '${LANGSMITH_PROJECT:-default}'"
else echo "  LangSmith     off: set LANGSMITH_TRACING=true and LANGSMITH_API_KEY (or put them in .env) to trace"; fi
DAMAGE_GAPS=()
[[ -x .venv-damage/bin/python ]] || DAMAGE_GAPS+=("no .venv-damage")
compgen -G "$MODELS/parts/*/model.safetensors" >/dev/null || DAMAGE_GAPS+=("no parts model in $MODELS")
compgen -G "$MODELS/damage-cardd/*/model.safetensors" >/dev/null || DAMAGE_GAPS+=("no damage model in $MODELS")
[[ -f artifacts/cost_tables/registry.json ]] || DAMAGE_GAPS+=("no cost table")
if [[ ${#DAMAGE_GAPS[@]} -eq 0 ]]; then
  start damage      .venv-damage/bin/python mcp_servers.damage_estimation.server http://127.0.0.1:8201/mcp
else
  echo "  damage        SKIPPED. Claims will stop at the estimate and go to a person. Missing:"
  printf '                  - %s\n' "${DAMAGE_GAPS[@]}"
  echo "                scripts/setup.sh --check says where to put them."
fi
start policy_admin  .venv/bin/python        mcp_servers.policy_admin.server      http://127.0.0.1:8202/mcp
start workshops     .venv/bin/python        mcp_servers.workshops.server         http://127.0.0.1:8203/mcp
start notifications .venv/bin/python        mcp_servers.notifications.server     http://127.0.0.1:8204/mcp
start invoices      .venv/bin/python        mcp_servers.invoices.server          http://127.0.0.1:8205/mcp
start payments      .venv/bin/python        mcp_servers.payments.server          http://127.0.0.1:8206/mcp
start underwriting  .venv/bin/python        agents.underwriting_agent.a2a_server http://127.0.0.1:8301/.well-known/agent-card.json
start finance       .venv/bin/python        agents.finance_agent.a2a_server      http://127.0.0.1:8302/.well-known/agent-card.json
start desk          .venv/bin/python        ui.desk                              http://127.0.0.1:8400/
echo "Ready: open http://127.0.0.1:8400/"
