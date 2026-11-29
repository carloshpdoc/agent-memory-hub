---
name: db-migration
description: Autorar uma migração SQL numerada em sql/ e validá-la contra o schema VIVO do Postgres/Supabase, fechando o débito de sql/*.sql desalinhado. Invocar com /db-migration quando precisar criar/alterar tabela, índice ou coluna no hub.
disable-model-invocation: true
---

# Migração de banco (agent-memory-hub)

As migrações vivem em `sql/`, numeradas sequencialmente (`NN-nome.sql`). O risco conhecido é
`sql/*.sql` **não** refletir o schema vivo (ex.: a coluna/unique `sessions.session_id` existe no
banco mas não aparece em `sql/01-schema.sql`). Esta skill autora a migração **e mede** o schema
real — nada de inferir do arquivo.

## Passos

1. **Próximo número** (não inferir — medir):
   ```bash
   ls sql/[0-9]*.sql | sed -E 's|.*/([0-9]+)-.*|\1|' | sort -n | tail -1
   ```
   O novo arquivo é `sql/<NN+1>-<nome-curto>.sql`.

2. **Ler o schema vivo ANTES de escrever** (fonte da verdade é o banco, não os `.sql`):
   - Via `psql`/pooler com a `DATABASE_URL` do `.env`, ou pelo SQL editor do Supabase:
     ```sql
     select column_name, data_type, is_nullable
     from information_schema.columns
     where table_name = '<tabela>' order by ordinal_position;
     select indexname, indexdef from pg_indexes where tablename = '<tabela>';
     ```
   - Comparar com o que `sql/` declara. Documentar a diferença real.

3. **Escrever a migração idempotente** — guards sempre, para rodar duas vezes sem erro:
   `create table if not exists`, `add column if not exists`, `create index if not exists`,
   `create unique index if not exists`, `drop ... if exists`. Comentário no topo dizendo o que
   a migração reconcilia e por quê.

4. **Aplicar** no banco (Supabase SQL editor ou `psql "$DATABASE_URL" -f sql/<NN>-<nome>.sql`).
   Não embutir segredo no arquivo; a conexão vem do `.env` (gitignored).

5. **Porta de cobertura (verifica-nao-infere)**: re-rodar as queries do passo 2 e confirmar que o
   schema vivo **agora** bate com a migração. Só então declarar fechado. Se o backend sqlite também
   mantém a tabela (`scripts/store/sqlite.py`, `sql/sqlite/`), aplicar o equivalente lá.

6. **Denylist + testes**: `python3 scripts/check_denylist.py --staged` (bloqueio real em hit) e
   rodar os testes de store/snapshot afetados antes de sugerir commit.

## Notas

- `psycopg` pode não estar instalado em todos os pythons do ambiente — prefira `psql` ou o SQL
  editor do Supabase para introspecção, e não assuma um cliente específico sem medir.
- Numeração sequencial é a convenção; não renomear arquivos antigos.
