-- Papéis que o Supabase já traz e que um Postgres próprio precisa ter antes de sql/*.sql.
-- authenticator: a conexão do PostgREST (a senha é definida no provisionamento, fora do git).
-- service_role: o papel do token do hub; ignora RLS, como no Supabase. Sem papel anônimo.
do $$
begin
  if not exists (select 1 from pg_roles where rolname = 'authenticator') then
    create role authenticator login noinherit;
  end if;
  if not exists (select 1 from pg_roles where rolname = 'service_role') then
    create role service_role nologin bypassrls;
  end if;
end
$$;
grant service_role to authenticator;
revoke create on schema public from public;
grant usage on schema public to service_role;
alter default privileges in schema public grant all on tables to service_role;
alter default privileges in schema public grant execute on functions to service_role;
alter default privileges in schema public revoke execute on functions from public;
