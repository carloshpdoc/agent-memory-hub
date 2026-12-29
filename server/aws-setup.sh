#!/usr/bin/env bash
# Roda NO MAC, com um perfil AWS que possa criar bucket e IAM. Cria o que o hub usa na AWS e grava
# a chave do Mac direto no .env, sem mostrar. Idempotente, exceto a chave (so na 1a vez).
#   bash server/aws-setup.sh <bucket> <papel-da-instancia> <perfil-aws> [regiao]
set -euo pipefail
[[ $# -ge 3 ]] || { sed -n 2,4p "$0"; exit 2; }
BUCKET="$1"; ROLE="$2"; PROFILE="$3"; REGION="${4:-us-east-1}"
HERE="$(cd "$(dirname "$0")" && pwd)"
ENV_FILE="${ENV_FILE:-$HERE/../.env}"
USER_NAME=amh-hub-mac
aws_() { aws --profile "$PROFILE" --region "$REGION" "$@"; }
put() { python3 "$HERE/env_set.py" "$ENV_FILE" "$1"; }

echo "Conta: $(aws_ sts get-caller-identity --query Arn --output text)"
cat <<EOF
Vou criar ou ajustar:
  - bucket privado s3://$BUCKET ($REGION): sem acesso publico, criptografado, com versoes
    backups/ expira em 30 dias; versoes antigas de qualquer arquivo, em 30 dias
  - usuario IAM $USER_NAME: le e grava so em s3://$BUCKET/transcripts/, com uma chave nova
  - papel $ROLE: le e grava so em s3://$BUCKET/backups/
EOF
read -r -p "Digite sim para continuar: " ANSWER
[[ "$ANSWER" == sim ]] || { echo "nada foi feito"; exit 1; }

if ! aws_ s3api head-bucket --bucket "$BUCKET" 2>/dev/null; then
  if [[ "$REGION" == us-east-1 ]]; then aws_ s3api create-bucket --bucket "$BUCKET" >/dev/null
  else aws_ s3api create-bucket --bucket "$BUCKET" --create-bucket-configuration "LocationConstraint=$REGION" >/dev/null; fi
fi
aws_ s3api put-public-access-block --bucket "$BUCKET" --public-access-block-configuration \
  BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
aws_ s3api put-bucket-encryption --bucket "$BUCKET" --server-side-encryption-configuration \
  '{"Rules":[{"ApplyServerSideEncryptionByDefault":{"SSEAlgorithm":"AES256"}}]}'
aws_ s3api put-bucket-versioning --bucket "$BUCKET" --versioning-configuration Status=Enabled
aws_ s3api put-bucket-lifecycle-configuration --bucket "$BUCKET" --lifecycle-configuration '{"Rules":[
  {"ID":"backups-30d","Status":"Enabled","Filter":{"Prefix":"backups/"},"Expiration":{"Days":30}},
  {"ID":"versoes-antigas-30d","Status":"Enabled","Filter":{},"NoncurrentVersionExpiration":{"NoncurrentDays":30},
   "AbortIncompleteMultipartUpload":{"DaysAfterInitiation":7}}]}' >/dev/null

policy() {  # policy <prefixo>
  printf '{"Version":"2012-10-17","Statement":[
    {"Effect":"Allow","Action":["s3:GetObject","s3:PutObject"],"Resource":"arn:aws:s3:::%s/%s/*"},
    {"Effect":"Allow","Action":"s3:ListBucket","Resource":"arn:aws:s3:::%s","Condition":{"StringLike":{"s3:prefix":"%s/*"}}}]}' \
    "$BUCKET" "$1" "$BUCKET" "$1"
}
aws_ iam get-user --user-name "$USER_NAME" >/dev/null 2>&1 || aws_ iam create-user --user-name "$USER_NAME" >/dev/null
aws_ iam put-user-policy --user-name "$USER_NAME" --policy-name amh-transcripts --policy-document "$(policy transcripts)"
aws_ iam put-role-policy --role-name "$ROLE" --policy-name amh-backups --policy-document "$(policy backups)"

printf %s "$BUCKET" | put S3_BUCKET
printf %s "$REGION" | put S3_REGION
if [[ "$(aws_ iam list-access-keys --user-name "$USER_NAME" --query 'length(AccessKeyMetadata)' --output text)" == 0 ]]; then
  KEYS="$(aws_ iam create-access-key --user-name "$USER_NAME" --query 'AccessKey.[AccessKeyId,SecretAccessKey]' --output text)"
  printf %s "$KEYS" | cut -f1 | put S3_ACCESS_KEY
  printf %s "$KEYS" | cut -f2 | put S3_SECRET_KEY
else
  echo "$USER_NAME ja tem chave: mantida (para trocar, apague a antiga no console e rode de novo)"
fi
echo "pronto. Em dashboard/deploy.env: BACKUP_BUCKET=$BUCKET"
