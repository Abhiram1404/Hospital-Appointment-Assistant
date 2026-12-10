#!/usr/bin/env bash
# Runs the locally downloaded Qdrant binary (no Docker) with storage in ./.qdrant
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
export QDRANT__STORAGE__STORAGE_PATH="$(pwd -W 2>/dev/null || pwd)/.qdrant"
export QDRANT__SERVICE__HTTP_PORT=6333
export QDRANT__SERVICE__GRPC_PORT=6334
exec "/c/Users/lenovo/qdrant_bin/qdrant.exe"
