#!/usr/bin/env bash
# Starts the FastAPI app manually (no Docker) using the uv-managed venv.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
export PATH="/c/Users/lenovo/AppData/Roaming/Python/Python312/Scripts:$PATH"
set -a
source .env
set +a
exec uv run uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
