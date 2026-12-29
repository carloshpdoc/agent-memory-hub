#!/usr/bin/env bash
# Roda NO MAC. Leva server/ e sql/ ao servidor e executa o provision-hub.sh la.
#   bash server/deploy.sh            # banco, API e backup, tudo interno (127.0.0.1)
#   bash server/deploy.sh --expose   # idem, e publica a API no Cloudflare Tunnel (API_HOST)
# dashboard/deploy.env precisa tambem de: BACKUP_BUCKET, API_HOST.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
. "$HERE/ssm.sh"
: "${BACKUP_BUCKET:?BACKUP_BUCKET ausente em dashboard/deploy.env}"
[[ "$BACKUP_BUCKET" =~ ^[a-z0-9.-]+$ && "${AMH_API_PORT:-8097}" =~ ^[0-9]+$ ]] || { echo "ERRO: bucket ou porta invalidos" >&2; exit 1; }
DEST=/home/ec2-user/amh-hub-src
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
mkdir -p "$STAGE/server" "$STAGE/sql"
cp "$HERE"/{provision-hub.sh,backup-hub.sh,mint_token.py,roles.sql,amh-api.service,amh-backup.service,amh-backup.timer} "$STAGE/server/"
cp "$HERE/../dashboard/expose-cloudflare.sh" "$STAGE/server/"
cp "$HERE"/../sql/[0-9]*.sql "$STAGE/sql/"
echo "==> enviando para $DEST"
tar -C "$STAGE" -czf - . | remote "mkdir -p $DEST && tar -C $DEST -xzf -"
remote "BACKUP_BUCKET=$BACKUP_BUCKET BACKUP_REGION=$AWS_REGION_DEPLOY AMH_API_PORT=${AMH_API_PORT:-8097} bash $DEST/server/provision-hub.sh"
if [[ "${1:-}" == "--expose" ]]; then
  [[ "${TUNNEL_ID:-}" =~ ^[0-9a-f-]{36}$ && "${API_HOST:-}" =~ ^[a-z0-9.-]+$ ]] || { echo "ERRO: TUNNEL_ID ou API_HOST invalido" >&2; exit 1; }
  remote "TUNNEL_ID=$TUNNEL_ID DASHBOARD_HOST=$API_HOST EXPOSE_PORT=${AMH_API_PORT:-8097} bash $DEST/server/expose-cloudflare.sh"
fi
