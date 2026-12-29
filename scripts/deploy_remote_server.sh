#!/usr/bin/env bash
# One-click Remote Linux GPU Server Daemon for RWKV-7 1.5B (W8A16) Web & Manga Translator (v1.2.0)
# Usage:
#   ./scripts/deploy_remote_server.sh start             # Bind 0.0.0.0:18080 with persistent API Key
#   ./scripts/deploy_remote_server.sh start --tunnel    # Also open a free HTTPS Cloudflare Quick Tunnel
#   ./scripts/deploy_remote_server.sh status            # Show endpoint URLs, API Key, and health
#   ./scripts/deploy_remote_server.sh stop              # Stop daemon & release GPU VRAM
#   ./scripts/deploy_remote_server.sh restart [--tunnel]
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
mkdir -p "${ROOT}/logs" "${ROOT}/data" "${ROOT}/bin"

ACTION="${1:-status}"
shift || true

ENABLE_TUNNEL=0
CUSTOM_KEY="${RWKV_API_KEY:-}"
GATEWAY_HOST="${GATEWAY_HOST:-0.0.0.0}"
GATEWAY_PORT="${GATEWAY_PORT:-18080}"
BACKEND_PORT="${BACKEND_PORT:-18060}"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --tunnel)
      ENABLE_TUNNEL=1
      shift
      ;;
    --api-key)
      CUSTOM_KEY="${2:-}"
      shift 2
      ;;
    --port)
      GATEWAY_PORT="${2:-18080}"
      shift 2
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 1
      ;;
  esac
done

KEY_FILE="${ROOT}/data/remote_api_key.txt"
CUDA_PID_FILE="${ROOT}/logs/remote_cuda.pid"
GW_PID_FILE="${ROOT}/logs/remote_gateway.pid"
TUNNEL_PID_FILE="${ROOT}/logs/remote_tunnel.pid"
TUNNEL_URL_FILE="${ROOT}/logs/remote_tunnel.url"

ensure_api_key() {
  if [[ -n "$CUSTOM_KEY" ]]; then
    printf "%s" "$CUSTOM_KEY" > "$KEY_FILE"
    chmod 600 "$KEY_FILE" 2>/dev/null || true
  elif [[ ! -s "$KEY_FILE" ]]; then
    python3 -c 'import secrets; print("rwkv-" + secrets.token_urlsafe(24), end="")' > "$KEY_FILE"
    chmod 600 "$KEY_FILE" 2>/dev/null || true
  fi
  cat "$KEY_FILE"
}

is_pid_running() {
  local pf="$1"
  if [[ -f "$pf" ]]; then
    local pid
    pid="$(cat "$pf" 2>/dev/null || true)"
    if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
      return 0
    fi
  fi
  return 1
}

kill_pid_file() {
  local pf="$1"
  if [[ -f "$pf" ]]; then
    local pid
    pid="$(cat "$pf" 2>/dev/null || true)"
    if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
      kill "$pid" 2>/dev/null || true
      sleep 0.5
      kill -9 "$pid" 2>/dev/null || true
    fi
    rm -f "$pf"
  fi
}

stop_all() {
  kill_pid_file "$TUNNEL_PID_FILE"
  rm -f "$TUNNEL_URL_FILE"
  kill_pid_file "$GW_PID_FILE"
  kill_pid_file "$CUDA_PID_FILE"
  echo "[OK] Stopped remote RWKV-7 translation daemon and released GPU VRAM."
}

print_summary() {
  local api_key=""
  [[ -s "$KEY_FILE" ]] && api_key="$(cat "$KEY_FILE")"
  echo "=================================================================="
  echo " RWKV-7 1.5B (W8A16) Remote Server Status (v1.2.0)"
  echo "=================================================================="
  if is_pid_running "$CUDA_PID_FILE"; then
    echo " CUDA Engine   : ONLINE (127.0.0.1:${BACKEND_PORT})"
  else
    echo " CUDA Engine   : STOPPED"
  fi
  if is_pid_running "$GW_PID_FILE"; then
    echo " HTTP Gateway  : ONLINE (${GATEWAY_HOST}:${GATEWAY_PORT})"
  else
    echo " HTTP Gateway  : STOPPED"
  fi

  local ips
  ips="$(hostname -I 2>/dev/null || true)"
  if [[ -n "$ips" ]]; then
    for ip in $ips; do
      [[ "$ip" == *:* ]] && continue
      echo " LAN/Server URL: http://${ip}:${GATEWAY_PORT}"
    done
  fi
  if is_pid_running "$TUNNEL_PID_FILE" && [[ -s "$TUNNEL_URL_FILE" ]]; then
    echo " HTTPS Tunnel  : $(cat "$TUNNEL_URL_FILE")"
  fi
  if [[ -n "$api_key" ]]; then
    echo " API Key       : ${api_key}"
  fi
  echo "=================================================================="
  echo " Fill the URL + API Key above into the PC or Android browser extension!"
}

start_all() {
  if [[ ! -s "${ROOT}/models/rwkv7-g1n-1.5b-translator.w8a16.rwkvq" ]] || { [[ ! -x "${ROOT}/bin/rwkv_lighting_cuda" ]] && ! command -v rwkv_lighting_cuda >/dev/null 2>&1; }; then
    echo "[Setup] Downloading missing W8A16 weights / CUDA server / Manga ONNX weights..."
    bash "${ROOT}/scripts/setup_and_download.sh"
  fi

  local api_key
  api_key="$(ensure_api_key)"

  local server_bin
  if [[ -n "${RWKV_SERVER_BIN:-}" ]]; then
    server_bin="$RWKV_SERVER_BIN"
  elif [[ -x "${ROOT}/bin/rwkv_lighting_cuda" ]]; then
    server_bin="${ROOT}/bin/rwkv_lighting_cuda"
  else
    server_bin="$(command -v rwkv_lighting_cuda)"
  fi

  if ! is_pid_running "$CUDA_PID_FILE" && ! curl -fsS --max-time 1 "http://127.0.0.1:${BACKEND_PORT}/v1/models" >/dev/null 2>&1; then
    echo "[1/3] Starting rwkv_lighting_cuda on 127.0.0.1:${BACKEND_PORT} ..."
    nohup "$server_bin" \
      --model-path "${RWKV_MODEL:-${ROOT}/models/rwkv7-g1n-1.5b-translator.w8a16.rwkvq}" \
      --vocab-path "${RWKV_VOCAB:-${ROOT}/assets/rwkv_vocab_v20230424.txt}" \
      --wkv32 \
      --host 127.0.0.1 \
      --port "$BACKEND_PORT" \
      --state-db-path "${ROOT}/data/rwkv_sessions.db" \
      > "${ROOT}/logs/rwkv_lighting_cuda.log" 2>&1 &
    echo $! > "$CUDA_PID_FILE"
    for i in $(seq 1 45); do
      if curl -fsS --max-time 1 "http://127.0.0.1:${BACKEND_PORT}/v1/models" >/dev/null 2>&1; then
        echo "  -> CUDA backend ready in ${i}s"
        break
      fi
      sleep 1
    done
  fi

  kill_pid_file "$GW_PID_FILE"
  echo "[2/3] Starting RWKV-7 Remote Gateway on ${GATEWAY_HOST}:${GATEWAY_PORT} (API Key auth enabled)..."
  nohup python3 "${ROOT}/server/gateway.py" \
    --host "$GATEWAY_HOST" \
    --port "$GATEWAY_PORT" \
    --backend "http://127.0.0.1:${BACKEND_PORT}" \
    --api-key "$api_key" \
    --feedback "${ROOT}/data/feedback.jsonl" \
    --cache-db "${ROOT}/data/translation_cache.db" \
    > "${ROOT}/logs/gateway.log" 2>&1 &
  echo $! > "$GW_PID_FILE"
  sleep 1

  if [[ "$ENABLE_TUNNEL" == "1" ]]; then
    kill_pid_file "$TUNNEL_PID_FILE"
    rm -f "$TUNNEL_URL_FILE"
    local cf_bin="${ROOT}/bin/cloudflared"
    if command -v cloudflared >/dev/null 2>&1; then
      cf_bin="$(command -v cloudflared)"
    elif [[ ! -x "$cf_bin" ]]; then
      echo "[3/3] Downloading standalone cloudflared binary for instant HTTPS tunnel..."
      curl -fL --retry 2 "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64" -o "$cf_bin"
      chmod +x "$cf_bin"
    fi
    echo "[3/3] Opening Cloudflare HTTPS Quick Tunnel -> http://127.0.0.1:${GATEWAY_PORT} ..."
    nohup "$cf_bin" tunnel --no-autoupdate --url "http://127.0.0.1:${GATEWAY_PORT}" \
      > "${ROOT}/logs/cloudflared.log" 2>&1 &
    echo $! > "$TUNNEL_PID_FILE"
    for _ in $(seq 1 20); do
      local turl
      turl="$(grep -oE 'https://[a-zA-Z0-9.-]+\.trycloudflare\.com' "${ROOT}/logs/cloudflared.log" 2>/dev/null | head -n 1 || true)"
      if [[ -n "$turl" ]]; then
        printf "%s" "$turl" > "$TUNNEL_URL_FILE"
        break
      fi
      sleep 1
    done
  fi

  print_summary
}

case "$ACTION" in
  start)
    start_all
    ;;
  stop)
    stop_all
    ;;
  restart)
    stop_all
    start_all
    ;;
  status)
    print_summary
    ;;
  logs)
    tail -n 60 "${ROOT}/logs/gateway.log" "${ROOT}/logs/rwkv_lighting_cuda.log" 2>/dev/null || true
    ;;
  *)
    echo "Usage: $0 {start|stop|restart|status|logs} [--tunnel] [--api-key KEY] [--port 18080]" >&2
    exit 1
    ;;
esac
