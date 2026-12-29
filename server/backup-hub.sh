#!/usr/bin/env bash
# Backup diario do hub: pg_dump -> S3, e o resultado em ops_status ('server-backup'), que o
# `amh health` le. Roda no servidor como o usuario postgres (amh-backup.timer).
set -euo pipefail
: "${BACKUP_BUCKET:?}" "${AWS_REGION:?}" "${DB:?}"
WORK="$(mktemp -d /var/tmp/amh-backup.XXXXXX)"
STEP=inicio

record() {  # record <json>
  psql -X -q -v ON_ERROR_STOP=1 -v p="$1" -d "$DB" <<'SQL'
insert into public.ops_status (machine, updated_at, payload) values ('server-backup', now(), :'p'::jsonb)
on conflict (machine) do update set updated_at = excluded.updated_at, payload = excluded.payload;
SQL
}
finish() {
  code=$?
  rm -rf "$WORK"
  [ "$code" -eq 0 ] || record "{\"ok\": false, \"error\": \"falhou em: $STEP (codigo $code)\"}"
  exit "$code"
}
trap finish EXIT

STEP=contagem
TABLES="$(psql -X -Atd "$DB" -c "select jsonb_build_object('sessions', (select count(*) from sessions),
  'session_chunks', (select count(*) from session_chunks), 'facts', (select count(*) from facts),
  'config_items', (select count(*) from config_items))")"

STEP=pg_dump
OUT="$WORK/amh.dump"
pg_dump -Fc -d "$DB" -f "$OUT"
pg_restore -l "$OUT" > "$WORK/lista"
grep -q "TABLE DATA public sessions" "$WORK/lista"
BYTES="$(stat -c %s "$OUT")"

STEP=envio
KEY="backups/amh_$(date -u +%Y%m%d_%H%M%S).dump"
aws s3 cp --only-show-errors --region "$AWS_REGION" "$OUT" "s3://$BACKUP_BUCKET/$KEY"

STEP=conferencia
SENT="$(aws s3api head-object --region "$AWS_REGION" --bucket "$BACKUP_BUCKET" --key "$KEY" --query ContentLength --output text)"
[ "$SENT" = "$BYTES" ]

STEP=registro
record "{\"ok\": true, \"bytes\": $BYTES, \"key\": \"$KEY\", \"tables\": $TABLES}"
echo "OK $KEY ($BYTES bytes)"
