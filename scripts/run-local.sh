#!/usr/bin/env bash
set -euo pipefail
umask 077

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${REPO_ROOT}"
export PYTHONPATH="${REPO_ROOT}/src${PYTHONPATH:+:${PYTHONPATH}}"
export VETSCRIBE_VAULT_DIR="${VETSCRIBE_VAULT_DIR:-${HOME}/vetscribe-vault}"
export VETSCRIBE_LLM_URL="${VETSCRIBE_LLM_URL:-http://127.0.0.1:11434/v1}"
PORT="${VETSCRIBE_PORT:-8765}"

echo "VetScribe starting on http://127.0.0.1:${PORT}"
echo "Vault directory: ${VETSCRIBE_VAULT_DIR}"
echo "Local LLM endpoint: ${VETSCRIBE_LLM_URL}"
exec python3 -m uvicorn --factory vetscribe.app:create_app --host 127.0.0.1 --port "${PORT}"
