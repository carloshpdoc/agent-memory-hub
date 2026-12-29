#!/usr/bin/env bash
# Keeps gte-small running locally (llama-server) as a launchd agent, for EMBED_URL.
# Same vectors as the Supabase Edge Function (cosine >= 0.999), ~160 MB of RAM, loopback only.
#
# Usage:
#   scripts/install_embed_server.sh [model.gguf]    # downloads the pinned model if absent
#   EMBED_PORT=8100 scripts/install_embed_server.sh
#   scripts/install_embed_server.sh --uninstall     # keeps the model file
set -euo pipefail

LABEL="com.agent-memory-hub.embed"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
PORT="${EMBED_PORT:-8099}"
DATA="$HOME/.local/share/agent-memory-hub"
MODEL="$DATA/models/gte-small-q8_0.gguf"
SHA=945a2da32e7bfb2cdb3a3fde50bc40c5d103db84fedc078adf415f3bb10f2ed0
URL="https://huggingface.co/ggml-org/gte-small-Q8_0-GGUF/resolve/1dc93210ef4edf1a611523c8d17544c47564275b/gte-small-q8_0.gguf"

if [[ "${1:-}" == "--uninstall" ]]; then
  launchctl unload "$PLIST" 2>/dev/null || true
  rm -f "$PLIST"
  echo "removido: $PLIST"
  exit 0
fi

[[ "$(uname)" == "Darwin" ]] || { echo "ERROR: launchd e macOS only" >&2; exit 1; }
[[ "$PORT" =~ ^[0-9]+$ ]] || { echo "ERROR: EMBED_PORT invalida" >&2; exit 1; }
SERVER="$(command -v llama-server || true)"
[[ -n "$SERVER" ]] || { echo "ERROR: llama-server ausente (brew install llama.cpp)" >&2; exit 1; }

sha_ok() { [[ -f "$1" && "$(shasum -a 256 "$1" | cut -d' ' -f1)" == "$SHA" ]]; }
mkdir -p "$DATA/models" "$HOME/Library/LaunchAgents"
if ! sha_ok "$MODEL"; then
  if [[ -n "${1:-}" ]]; then cp "$1" "$MODEL.part"; else curl -fL --progress-bar -o "$MODEL.part" "$URL"; fi
  sha_ok "$MODEL.part" || { echo "ERROR: SHA-256 do modelo nao confere: $MODEL.part" >&2; exit 1; }
  mv "$MODEL.part" "$MODEL"
fi

launchctl unload "$PLIST" 2>/dev/null || true
for _ in 1 2 3 4 5; do lsof -nP -iTCP:"$PORT" -sTCP:LISTEN >/dev/null || break; sleep 1; done
if lsof -nP -iTCP:"$PORT" -sTCP:LISTEN >&2; then
  echo "ERROR: porta $PORT em uso por outro processo; escolha outra com EMBED_PORT" >&2
  exit 1
fi

cat > "$PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$SERVER</string>
    <string>-m</string><string>$MODEL</string>
    <string>--embeddings</string>
    <string>--pooling</string><string>mean</string>
    <string>-c</string><string>2048</string>
    <string>-np</string><string>4</string>
    <string>-b</string><string>512</string>
    <string>-ub</string><string>512</string>
    <string>--host</string><string>127.0.0.1</string>
    <string>--port</string><string>$PORT</string>
  </array>
  <key>KeepAlive</key><true/>
  <key>RunAtLoad</key><true/>
  <key>StandardOutPath</key><string>$DATA/embed.log</string>
  <key>StandardErrorPath</key><string>$DATA/embed.log</string>
</dict>
</plist>
PLIST
plutil -lint "$PLIST" >/dev/null
launchctl load "$PLIST"

for _ in $(seq 30); do
  if curl -fsS -m 2 "http://127.0.0.1:$PORT/health" >/dev/null 2>&1; then
    echo "instalado: $PLIST"
    echo "  no .env: EMBED_URL=\"http://127.0.0.1:$PORT\""
    echo "  log:     $DATA/embed.log"
    exit 0
  fi
  sleep 1
done
echo "ERROR: o servidor nao respondeu em 30 s; veja $DATA/embed.log" >&2
exit 1
