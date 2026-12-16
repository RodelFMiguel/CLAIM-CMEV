#!/usr/bin/env bash
# Set up Claim Buddy on a new machine, from the claim_buddy folder:
#
#   scripts/setup.sh                 both environments, then a check of what else is needed
#   scripts/setup.sh --skip-damage   only the course environment (everything but the damage estimator)
#   scripts/setup.sh --check         only the check; installs nothing
#
# Needs Python 3.12 (python.org installer, or `brew install python@3.12`). Uses uv when it is
# installed (faster), otherwise python -m venv and pip. Safe to run again.
#
# Settings it respects: CLAIM_CMEV_ROOT (the CLAIM-CMEV checkout whose code and models the damage
# estimator uses; default: the folder above claim_buddy if it is a CLAIM-CMEV checkout, else
# ~/CLAIM-CMEV), CMEV_MODEL_REGISTRY_PATH (models elsewhere), CLAIM_BUDDY_PHOTO_ROOT (photos).
set -euo pipefail
cd "$(dirname "$0")/.."
BUDDY=$(pwd)

SKIP_DAMAGE=0; CHECK_ONLY=0
for arg in "$@"; do
  case $arg in
    --skip-damage) SKIP_DAMAGE=1 ;;
    --check) CHECK_ONLY=1 ;;
    *) echo "unknown option $arg (use --skip-damage or --check)"; exit 2 ;;
  esac
done

ok()   { printf '  \033[32mok\033[0m       %s\n' "$1"; }
miss() { printf '  \033[33mmissing\033[0m  %s\n' "$1"; MISSING=$((MISSING + 1)); }
MISSING=0

find_python() {
  for candidate in python3.12 python3 python; do
    if command -v "$candidate" >/dev/null 2>&1 && \
       [[ "$("$candidate" -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null)" == "3.12" ]]; then
      command -v "$candidate"; return
    fi
  done
  for candidate in /Library/Frameworks/Python.framework/Versions/3.12/bin/python3.12 \
                   /opt/homebrew/bin/python3.12 /usr/local/bin/python3.12 "$HOME/.local/bin/python3.12"; do
    [[ -x "$candidate" ]] && { echo "$candidate"; return; }
  done
}

make_env() {   # folder, requirements file
  local env=$1 req=$2
  if command -v uv >/dev/null 2>&1; then
    [[ -x "$env/bin/python" ]] || uv venv -q "$env" -p "$PY"
    uv pip install -q --python "$env/bin/python" -r "$req"
  else
    [[ -x "$env/bin/python" ]] || "$PY" -m venv "$env"
    "$env/bin/python" -m pip install -q --upgrade pip
    "$env/bin/python" -m pip install -q -r "$req"
  fi
}

# The CLAIM-CMEV checkout: its src/ holds the code, its artifacts/models the checkpoints.
if [[ -n "${CLAIM_CMEV_ROOT:-}" ]]; then
  CMEV=$(cd "$CLAIM_CMEV_ROOT" && pwd)
elif [[ -d "$BUDDY/../src/claim_cmev" ]]; then
  CMEV=$(cd "$BUDDY/.." && pwd)
else
  CMEV="$HOME/CLAIM-CMEV"
fi
MODELS="${CMEV_MODEL_REGISTRY_PATH:-$CMEV/artifacts/models}"

if [[ $CHECK_ONLY -eq 0 ]]; then
  PY=$(find_python || true)
  if [[ -z "$PY" ]]; then
    echo "Python 3.12 not found. Install it from https://www.python.org/downloads/ (macOS installer)"
    echo "or with Homebrew: brew install python@3.12. Then run this script again."
    exit 1
  fi
  echo "Using $PY"
  echo "Course environment (.venv): agents, MCP servers, desk, tests"
  make_env .venv requirements.txt
  if [[ $SKIP_DAMAGE -eq 0 ]]; then
    echo "Damage environment (.venv-damage): torch and the CLAIM-CMEV models (about 1 GB, a few minutes)"
    make_env .venv-damage mcp_servers/damage_estimation/requirements.txt
    SITE=$(.venv-damage/bin/python -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')
    echo "$CMEV/src" > "$SITE/claim_cmev_src.pth"
  fi
fi

echo
echo "Check"
[[ -x .venv/bin/python ]] && ok "course environment .venv" || miss "course environment .venv: run scripts/setup.sh"
if [[ $SKIP_DAMAGE -eq 0 ]]; then
  [[ -x .venv-damage/bin/python ]] && ok "damage environment .venv-damage" \
    || miss "damage environment .venv-damage: run scripts/setup.sh"
  [[ -d "$CMEV/src/claim_cmev" ]] && ok "CLAIM-CMEV code in $CMEV/src" \
    || miss "CLAIM-CMEV code: no $CMEV/src/claim_cmev. Clone CLAIM-CMEV, or set CLAIM_CMEV_ROOT"
  for model in parts damage-cardd; do
    if compgen -G "$MODELS/$model/*/model.safetensors" >/dev/null; then
      ok "model $model in $MODELS"
    else
      miss "model $model: copy artifacts/models/$model from a machine that has it into $MODELS/"
    fi
  done
  [[ -f artifacts/cost_tables/registry.json ]] && ok "cost table artifacts/cost_tables" \
    || miss "cost table artifacts/cost_tables (it is in git: pull the claim-buddy branch again)"
fi
PHOTOS="${CLAIM_BUDDY_PHOTO_ROOT:-$CMEV/data/raw/CarDD_release/CarDD_COCO/test2017}"
if compgen -G "$PHOTOS/*.jpg" >/dev/null || compgen -G "$PHOTOS/*.png" >/dev/null; then
  ok "photos in $PHOTOS"
else
  miss "photos: none in $PHOTOS. Put damage photos there (CarDD test2017 works best), or set CLAIM_BUDDY_PHOTO_ROOT"
fi
if command -v ollama >/dev/null 2>&1; then
  ok "Ollama (optional): pull nomic-embed-text and llama3.1:8b, then start with CLAIM_BUDDY_POLICY_RETRIEVER=chroma CLAIM_BUDDY_LLM=ollama"
else
  echo "  optional  Ollama not installed: runs without RAG generation and message rewording (https://ollama.com)"
fi

echo
if [[ $MISSING -eq 0 ]]; then
  echo "Ready: scripts/start_all.sh, then open http://127.0.0.1:8400/"
else
  echo "$MISSING item(s) missing. scripts/start_all.sh still starts everything it can; without the damage"
  echo "estimator, claims stop at the estimate. Tests and evals run anyway: .venv/bin/python -m pytest -q"
fi
