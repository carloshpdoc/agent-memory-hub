#!/usr/bin/env bash
# Provisiona o banco do hub no servidor: Postgres 17 + pgvector + PostgREST + backup diario.
# Roda NO SERVIDOR (Amazon Linux 2023 arm64, ec2-user com sudo), a partir do bundle do server/deploy.sh.
# Idempotente: reexecutar preserva senhas, segredo JWT e dados. Tudo escuta so em 127.0.0.1.
set -euo pipefail

SRC="$(cd "$(dirname "$0")/.." && pwd)"
: "${BACKUP_BUCKET:?BACKUP_BUCKET obrigatorio}" "${BACKUP_REGION:?BACKUP_REGION obrigatorio}"
API_PORT="${AMH_API_PORT:-8097}"
PG_PORT=5432
DB=amh
SVC_USER=amhapi
ETC=/etc/amh-api
OPT=/opt/amh-api
PGDATA=/var/lib/pgsql/data
MARK="$PGDATA/amh.conf"

PGVECTOR=0.8.7
PGVECTOR_SHA=cac0b10c360f05b2d521200105ba3697e773d4cd3731f5a915a7e37ebe0bea85
PGRST=18.0
PGRST_SHA=14d28145284cbc3c44787e19566aafe860e6a8afb8e8f133682b6d1e0febdf06

as_pg() { sudo -u postgres env -C / psql -X -q -v ON_ERROR_STOP=1 "$@"; }
busy() { [ -n "$(sudo ss -ltnH "sport = :$1")" ]; }

echo "==> [1/9] portas livres (ou ja sao nossas)"
if busy "$PG_PORT" && ! sudo test -f "$MARK"; then echo "ERRO: porta $PG_PORT em uso por outro Postgres" >&2; exit 1; fi
if busy "$API_PORT" && ! systemctl is-active --quiet amh-api; then echo "ERRO: porta $API_PORT em uso" >&2; exit 1; fi
if sudo test -f "$PGDATA/PG_VERSION" && ! sudo test -f "$MARK"; then
  echo "ERRO: $PGDATA ja tem um Postgres que nao e do hub; nao mexi" >&2; exit 1
fi

echo "==> [2/9] pacotes"
sudo dnf install -y -q postgresql17-server postgresql17-contrib

echo "==> [3/9] pgvector $PGVECTOR"
if [ "$(cat /usr/share/pgsql/extension/vector.control 2>/dev/null | sed -n "s/^default_version = '\(.*\)'/\1/p")" != "$PGVECTOR" ]; then
  sudo dnf install -y -q postgresql17-server-devel gcc make tar gzip
  B="$(mktemp -d)"
  curl -fsSL -o "$B/v.tar.gz" "https://github.com/pgvector/pgvector/archive/refs/tags/v$PGVECTOR.tar.gz"
  echo "$PGVECTOR_SHA  $B/v.tar.gz" | sha256sum -c -
  tar -xzf "$B/v.tar.gz" -C "$B"
  PGC="$(command -v pg_server_config || command -v pg_config)"
  make -s -C "$B/pgvector-$PGVECTOR" OPTFLAGS="" PG_CONFIG="$PGC"
  sudo make -s -C "$B/pgvector-$PGVECTOR" install PG_CONFIG="$PGC"
  rm -rf "$B"
else
  echo "    ja instalado"
fi

echo "==> [4/9] Postgres (so loopback, memoria pequena)"
sudo test -f "$PGDATA/PG_VERSION" || sudo postgresql-setup --initdb
sudo tee "$MARK" >/dev/null <<EOF
listen_addresses = '127.0.0.1'
port = $PG_PORT
shared_buffers = 64MB
max_connections = 20
work_mem = 4MB
maintenance_work_mem = 64MB
effective_cache_size = 256MB
max_wal_size = 512MB
jit = off
password_encryption = scram-sha-256
EOF
sudo grep -q "amh.conf" "$PGDATA/postgresql.conf" || echo "include_if_exists = 'amh.conf'" | sudo tee -a "$PGDATA/postgresql.conf" >/dev/null
sudo tee "$PGDATA/pg_hba.conf" >/dev/null <<'EOF'
local all postgres               peer
local all all                    scram-sha-256
host  all all      127.0.0.1/32  scram-sha-256
EOF
sudo chown postgres:postgres "$MARK" "$PGDATA/pg_hba.conf"
sudo systemctl enable postgresql >/dev/null 2>&1
sudo systemctl restart postgresql

echo "==> [5/9] segredos (gerados so na 1a vez, nunca mostrados)"
id "$SVC_USER" >/dev/null 2>&1 || sudo useradd --system --home-dir "$OPT" --shell /sbin/nologin "$SVC_USER"
sudo install -d -m 750 -o root -g "$SVC_USER" "$ETC"
for f in authenticator.pw owner.pw jwt.secret; do
  sudo test -s "$ETC/$f" || openssl rand -hex 64 | tr -d '\n' | sudo install -m 600 /dev/stdin "$ETC/$f"
done

echo "==> [6/9] banco, papeis e schema"
[ "$(as_pg -Atc "select 1 from pg_database where datname='$DB'")" = 1 ] || as_pg -c "create database $DB"
as_pg -d "$DB" < "$SRC/server/roles.sql"
as_pg -d "$DB" -c "do \$\$ begin if not exists (select 1 from pg_roles where rolname='amh_owner') then create role amh_owner login; end if; end \$\$"
# senhas pela entrada padrao: argumento de processo aparece no ps
{ printf "alter role authenticator password '"; sudo cat "$ETC/authenticator.pw"; printf "';\nalter role amh_owner password '"
  sudo cat "$ETC/owner.pw"; printf "';\n"; } | as_pg -d "$DB"
for f in "$SRC"/sql/[0-9]*.sql; do as_pg -d "$DB" < "$f"; echo "    ok $(basename "$f")"; done
as_pg -d "$DB" <<'EOF'
grant all on schema public to amh_owner;
do $$
declare r record;
begin
  for r in select c.oid::regclass as t from pg_class c where c.relnamespace = 'public'::regnamespace and c.relkind = 'r' loop
    execute format('alter table %s owner to amh_owner', r.t);
    execute format('grant all on table %s to service_role', r.t);
  end loop;
end $$;
EOF

echo "==> [7/9] PostgREST $PGRST"
if [ ! -x "$OPT/postgrest-$PGRST" ]; then
  B="$(mktemp -d)"
  curl -fsSL -o "$B/p.tar.xz" "https://github.com/PostgREST/postgrest/releases/download/v$PGRST/postgrest-v$PGRST-linux-static-aarch64.tar.xz"
  echo "$PGRST_SHA  $B/p.tar.xz" | sha256sum -c -
  tar -xJf "$B/p.tar.xz" -C "$B"
  sudo install -d -m 755 "$OPT"
  sudo install -m 755 "$B/postgrest" "$OPT/postgrest-$PGRST"
  rm -rf "$B"
fi
sudo ln -sfn "$OPT/postgrest-$PGRST" "$OPT/postgrest"
{ printf 'db-uri = "postgres://authenticator:'; sudo cat "$ETC/authenticator.pw"; printf '@127.0.0.1:%s/%s"\n' "$PG_PORT" "$DB"
  printf 'jwt-secret = "'; sudo cat "$ETC/jwt.secret"; printf '"\n'
  cat <<EOF
db-schemas = "public"
db-pool = 5
db-max-rows = 1000
openapi-mode = "disabled"
server-host = "127.0.0.1"
server-port = $API_PORT
EOF
} | sudo install -m 640 -o root -g "$SVC_USER" /dev/stdin "$ETC/postgrest.conf"

echo "==> [8/9] servicos"
printf 'BACKUP_BUCKET=%s\nAWS_REGION=%s\nDB=%s\n' "$BACKUP_BUCKET" "$BACKUP_REGION" "$DB" | sudo install -m 644 /dev/stdin "$ETC/backup.env"
sudo install -m 755 "$SRC/server/backup-hub.sh" "$OPT/backup-hub.sh"
sudo install -m 755 "$SRC/server/mint_token.py" "$OPT/mint_token.py"
sudo install -m 644 "$SRC/server/amh-api.service" "$SRC/server/amh-backup.service" "$SRC/server/amh-backup.timer" /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable amh-api >/dev/null 2>&1
sudo systemctl restart amh-api
sudo systemctl enable --now amh-backup.timer >/dev/null 2>&1

echo "==> [9/9] conferencia"
sleep 3
URL="http://127.0.0.1:$API_PORT/sessions?select=session_id&limit=1"
ANON="$(curl -s -o /dev/null -w '%{http_code}' "$URL")"
AUTH="$(sudo cat "$ETC/jwt.secret" | python3 "$OPT/mint_token.py" | sed 's/^/header = "Authorization: Bearer /; s/$/"/' | curl -s -o /dev/null -w '%{http_code}' -K - "$URL")"
echo "    sem token: $ANON (esperado 401); com token: $AUTH (esperado 200)"
[ "$ANON" = 401 ] && [ "$AUTH" = 200 ] || { sudo journalctl -u amh-api -n 20 --no-pager; exit 1; }
sudo ss -ltnH | awk '{print $4}' | grep -E ":($PG_PORT|$API_PORT)\$" | grep -v '^127\.0\.0\.1:' && { echo "ERRO: porta aberta para fora" >&2; exit 1; }
free -m | sed -n 1,3p
echo "==> OK"
