#!/usr/bin/env bash
# Turnkey Linux / WSL2 launcher: starts rwkv_lighting_cuda (:18060)
# and RWKV-7 Universal Translation Gateway v1.0 (:18080).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [[ -n "${RWKV_SERVER_BIN:-}" ]]; then
  SERVER_BIN="$RWKV_SERVER_BIN"
elif [[ -x "${ROOT}/bin/rwkv_lighting_cuda" ]]; then
  SERVER_BIN="${ROOT}/bin/rwkv_lighting_cuda"
elif command -v rwkv_lighting_cuda >/dev/null 2>&1; then
  SERVER_BIN="$(command -v rwkv_lighting_cuda)"
else
  echo "ERROR: rwkv_lighting_cuda binary not found. Run ./scripts/setup_and_download.sh or set RWKV_SERVER_BIN." >&2
  exit 1
fi

VOCAB="${RWKV_VOCAB:-${ROOT}/assets/rwkv_vocab_v20230424.txt}"
ACTIVE_MODEL="${RWKV_MODEL:-${ROOT}/models/rwkv7-g1n-1.5b-translator.w8a16.rwkvq}"

BACKEND_PORT="${BACKEND_PORT:-18060}"
GATEWAY_PORT="${GATEWAY_PORT:-18080}"
GATEWAY_HOST="${GATEWAY_HOST:-127.0.0.1}"

mkdir -p "${ROOT}/logs" "${ROOT}/data"

if ! curl -fsS --max-time 1 "http://127.0.0.1:${BACKEND_PORT}/v1/models" >/dev/null 2>&1; then
  echo "[1/2] Starting rwkv_lighting_cuda [RWKV-7 1.5B W8A16 (~2.38 GiB VRAM + Native CUDA Graph)] on 127.0.0.1:${BACKEND_PORT} ..."
  nohup "$SERVER_BIN" \
    --model-path "$ACTIVE_MODEL" \
    --vocab-path "$VOCAB" \
    --wkv32 \
    --host 127.0.0.1 \
    --port "$BACKEND_PORT" \
    --state-db-path "${ROOT}/data/rwkv_sessions.db" \
    > "${ROOT}/logs/rwkv_lighting_cuda.log" 2>&1 &
  for i in $(seq 1 45); do
    if curl -fsS --max-time 1 "http://127.0.0.1:${BACKEND_PORT}/v1/models" >/dev/null 2>&1; then
      echo "  -> rwkv_lighting_cuda READY in ${i}s"
      break
    fi
    sleep 1
  done
else
  echo "[1/2] rwkv_lighting_cuda already listening on 127.0.0.1:${BACKEND_PORT}"
fi

echo "[2/2] Starting RWKV-7 Universal Translation Gateway v1.2 on ${GATEWAY_HOST}:${GATEWAY_PORT} ..."
API_KEY_ARGS=()
if [[ -n "${RWKV_API_KEY:-}" ]]; then
  API_KEY_ARGS=(--api-key "${RWKV_API_KEY}")
fi
exec python3 "${ROOT}/server/gateway.py" \
  --host "$GATEWAY_HOST" \
  --port "$GATEWAY_PORT" \
  --backend "http://127.0.0.1:${BACKEND_PORT}" \
  --feedback "${ROOT}/data/feedback.jsonl" \
  --cache-db "${ROOT}/data/translation_cache.db" \
  "${API_KEY_ARGS[@]}"
