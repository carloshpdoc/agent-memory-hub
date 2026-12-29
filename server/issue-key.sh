#!/usr/bin/env bash
# Roda NO MAC. Busca no servidor o token da API e a senha do banco e grava direto no .env local,
# sem mostrar: AMH_API_URL, AMH_API_KEY e HUB_DATABASE_URL (pelo tunel server/db-tunnel.sh).
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
. "$HERE/ssm.sh"
: "${API_HOST:?API_HOST ausente em dashboard/deploy.env}"
ENV_FILE="${ENV_FILE:-$HERE/../.env}"
put() { python3 "$HERE/env_set.py" "$ENV_FILE" "$1"; }

printf 'https://%s' "$API_HOST" | put AMH_API_URL
remote 'sudo cat /etc/amh-api/jwt.secret | python3 /opt/amh-api/mint_token.py' | put AMH_API_KEY
PW="$(remote 'sudo cat /etc/amh-api/owner.pw')"
[[ "$PW" =~ ^[0-9a-f]{128}$ ]] || { echo "ERRO: senha do banco nao veio inteira; HUB_DATABASE_URL nao foi gravada" >&2; exit 1; }
printf 'postgresql://amh_owner:%s@127.0.0.1:%s/amh' "$PW" "$DB_TUNNEL_PORT" | put HUB_DATABASE_URL
echo "AMH_BACKEND nao foi alterado: a virada e um passo separado."
