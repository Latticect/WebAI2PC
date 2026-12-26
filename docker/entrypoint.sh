#!/bin/sh
set -eu

STATE_DIR="${COSMOS_MCP_STATE_DIR:-/state}"
WORKSPACE_DIR="${COSMOS_MCP_WORKSPACE:-/workspace}"
HOME_DIR="${HOME:-/home/cosmos}"
PORT="${COSMOS_PORT:-8096}"
BIND_HOST="${COSMOS_BIND_HOST:-0.0.0.0}"
TUNNEL_MODE="${COSMOS_TUNNEL_MODE:-openssh}"
PREFIX="${COSMOS_PREFIX:-pc}"
TOOL_PREFIX="${COSMOS_TOOL_PREFIX:-$PREFIX}"

mkdir -p "$STATE_DIR/config" "$WORKSPACE_DIR" "$HOME_DIR/.config" "$HOME_DIR/.cache" "$HOME_DIR/.local/share" "$HOME_DIR/.ssh"
chmod 700 "$HOME_DIR/.ssh"

set -- /opt/venv/bin/python -B -m cosmos_mcp.launcher.daemon \
  --state-dir "$STATE_DIR" \
  --runtime-python /opt/venv/bin/python \
  --host "$BIND_HOST" \
  --port "$PORT" \
  --mode "$TUNNEL_MODE" \
  --prefix "$PREFIX" \
  --tool-prefix "$TOOL_PREFIX" \
  --no-tray

if [ -n "${COSMOS_PUBLIC_URL:-}" ]; then
  set -- "$@" --public-url "$COSMOS_PUBLIC_URL"
fi

if [ -n "${COSMOS_TUNNEL_TOKEN:-}" ]; then
  set -- "$@" --tunnel-token "$COSMOS_TUNNEL_TOKEN"
fi

exec "$@"
