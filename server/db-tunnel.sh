#!/usr/bin/env bash
# Roda NO MAC. Abre o banco do servidor em 127.0.0.1:$DB_TUNNEL_PORT ate Ctrl-C (para pg_copy.py).
set -euo pipefail
. "$(cd "$(dirname "$0")" && pwd)/ssm.sh"
echo "banco em 127.0.0.1:$DB_TUNNEL_PORT; Ctrl-C fecha"
exec "${SSH[@]}" -N -L "127.0.0.1:$DB_TUNNEL_PORT:127.0.0.1:5432" "ec2-user@$SSM_INSTANCE"
