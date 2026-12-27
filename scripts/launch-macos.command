#!/usr/bin/env bash
set -euo pipefail
umask 077

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${REPO_ROOT}"

HOST="127.0.0.1"
PORT="${VETSCRIBE_PORT:-8765}"
export VETSCRIBE_VAULT_DIR="${VETSCRIBE_VAULT_DIR:-${HOME}/vetscribe-vault}"
export VETSCRIBE_LLM_URL="${VETSCRIBE_LLM_URL:-http://127.0.0.1:11434/v1}"

if ! command -v python3 >/dev/null 2>&1; then
  echo "Error: python3 not found. Install Python 3.11+ and retry."
  read -r -p "Press Enter to close..." _
  exit 1
fi

if [ -x ".venv/bin/python" ]; then
  if ! .venv/bin/python -I -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >/dev/null 2>&1; then
    echo "Error: existing .venv uses Python older than 3.11. Remove .venv and re-run after installing Python 3.11+."
    read -r -p "Press Enter to close..." _
    exit 1
  fi
else
  if ! python3 -I -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >/dev/null 2>&1; then
    echo "Error: Python 3.11+ is required (macOS ships Python 3.9). Install Python 3.11+ from python.org or Homebrew."
    read -r -p "Press Enter to close..." _
    exit 1
  fi
  echo "Creating local virtual environment in .venv ..."
  python3 -m venv .venv
fi

if ! .venv/bin/python -I -c "import vetscribe" >/dev/null 2>&1; then
  echo "Installing VetScribe into .venv ..."
  .venv/bin/python -m pip install -e .
fi

URL="http://${HOST}:${PORT}"
echo "Starting VetScribe on ${URL} (vault: ${VETSCRIBE_VAULT_DIR})"
echo "Press Ctrl+C to stop."
if command -v open >/dev/null 2>&1; then
  (sleep 3; open "${URL}") >/dev/null 2>&1 &
fi
exec .venv/bin/python -m uvicorn --factory vetscribe.app:create_app --host "${HOST}" --port "${PORT}"
