# shellcheck shell=bash
# Para `source`: acesso ao servidor por SSH dentro do SSM, com os dados de dashboard/deploy.env.
_ENV="${DEPLOY_ENV:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../dashboard" && pwd)/deploy.env}"
if [[ -f "$_ENV" ]]; then
  while IFS='=' read -r k v; do
    [[ -z "${!k:-}" ]] && export "$k=$v"
  done < <(grep -E '^[A-Z0-9_]+=' "$_ENV")
fi
for _v in SSH_KEY SSM_INSTANCE AWS_PROFILE_DEPLOY; do
  [[ -n "${!_v:-}" ]] || { echo "ERRO: $_v nao definido em $_ENV" >&2; exit 1; }
done
AWS_REGION_DEPLOY="${AWS_REGION_DEPLOY:-us-east-1}"
DB_TUNNEL_PORT="${DB_TUNNEL_PORT:-15432}"
SSH=(ssh -i "$SSH_KEY" -o StrictHostKeyChecking=accept-new -o ServerAliveInterval=30 -o ExitOnForwardFailure=yes
     -o "ProxyCommand=aws ssm start-session --target %h --document-name AWS-StartSSHSession --parameters portNumber=%p --profile $AWS_PROFILE_DEPLOY --region $AWS_REGION_DEPLOY")
remote() { "${SSH[@]}" "ec2-user@$SSM_INSTANCE" "$@"; }
