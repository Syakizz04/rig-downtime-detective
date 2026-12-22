#!/usr/bin/env bash
# Launch Rig Downtime Detective 100% Offline (llama.cpp GGUF Server + FastAPI Control Room)
# Pressing Ctrl+C cleanly shuts down BOTH processes so nothing drains laptop battery.

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
GGUF_PATH="${ROOT_DIR}/checkpoints/volve-detective-4b-grpo/gguf_q4_k_m/volve-detective-4b-grpo-Q4_K_M.gguf"
LLAMA_SERVER="$(find "${ROOT_DIR}/checkpoints/llama_cpp" -name "llama-server" -type f | head -n 1)"

if [[ ! -f "${GGUF_PATH}" ]]; then
  echo "Error: GGUF model not found at ${GGUF_PATH}"
  exit 1
fi

if [[ -z "${LLAMA_SERVER}" ]]; then
  echo "Error: llama-server binary not found under checkpoints/llama_cpp/"
  exit 1
fi

LLAMA_LIB_DIR="$(dirname "${LLAMA_SERVER}")"
export LD_LIBRARY_PATH="${LLAMA_LIB_DIR}:${LD_LIBRARY_PATH:-}"
export LOCAL_LLM_BASE_URL="http://127.0.0.1:8081/v1"
export LOCAL_GRPO_MODEL="volve-detective-grpo"

cleanup() {
  echo ""
  echo "Shutting down offline GGUF server and web UI (zero background processes left)..."
  [[ -n "${LLAMA_PID:-}" ]] && kill "${LLAMA_PID}" 2>/dev/null || true
  [[ -n "${WEB_PID:-}" ]] && kill "${WEB_PID}" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

echo "[1/2] Starting offline llama.cpp server (Q4_K_M GGUF) on http://127.0.0.1:8081 ..."
"${LLAMA_SERVER}" \
  --model "${GGUF_PATH}" \
  --alias "volve-detective-grpo" \
  --host 127.0.0.1 \
  --port 8081 \
  --ctx-size 4096 \
  --parallel 1 \
  --threads 4 \
  --threads-batch 8 \
  --cache-reuse 64 \
  --reasoning-format none \
  --log-disable &
LLAMA_PID=$!

echo -n "Waiting for 2.4 GB GGUF model to load into RAM"
for _ in {1..30}; do
  if "${ROOT_DIR}/.venv/bin/python" -c "import urllib.request; assert 'ok' in urllib.request.urlopen('http://127.0.0.1:8081/health', timeout=1).read().decode().lower()" 2>/dev/null; then
    echo " -> Loaded!"
    break
  fi
  echo -n "."
  sleep 1
done

echo "[2/2] Starting Control-Room Web UI on http://localhost:8765 ..."
"${ROOT_DIR}/.venv/bin/uvicorn" app.server:app --host 127.0.0.1 --port 8765 &
WEB_PID=$!

echo ""
echo "Ready! Open http://localhost:8765 in your browser (press Ctrl+C here anytime to stop everything)."
wait
