---
name: project-conventions
description: Convenções intrínsecas do repositório agent-memory-hub (core stdlib-puro, backends, testes, denylist, verifica-nao-infere). Carregar como conhecimento de fundo ao trabalhar neste repo, antes de propor dependências, mexer no core, ou commitar.
user-invocable: false
---

# Convenções do agent-memory-hub

Contexto que **viaja com o repo**. Vale para qualquer um (humano ou agente) que edite este
código. Repositório **público** e com `CONTRIBUTING.md` — trate tudo como visível a terceiros.

## Core é stdlib-puro (não quebrar)

- O core — captura, recall, console bridge, MCP server, backup — é **stdlib Python puro de
  propósito** (`dependencies = []` no `pyproject.toml`). Não adicionar dependência de terceiros
  ao core. Se precisar de algo externo, isolar atrás de uma extra opcional (ver `[project.optional-dependencies]`)
  e manter o caminho stdlib como fallback.
- Entrypoint: console script `amh` = `mem_cli:run`. Os módulos vivem em `scripts/`.

## Backends (seleção por env)

- `AMH_BACKEND` (fallback legado `MEM_BACKEND`) escolhe o backend: `supabase` (default, compartilhado)
  ou `sqlite` (local por máquina). `AMH_DB`/`MEM_DB` apontam o arquivo sqlite.
- Identidade de sessão **entre máquinas** é o `session_id` (unique), não o `id` surrogate
  gerado por máquina. Qualquer merge/dedup de `sessions` casa por `session_id`.

## Testes e CI (manter verde)

- Suíte `pytest` em `tests/`. CI roda em Python 3.10 e 3.12 (`.github/workflows/ci.yml`).
- Ao mexer em API pública de um módulo, atualizar os testes na mesma mudança.
- Rodar a suíte (ou ao menos o teste afetado) antes de declarar pronto. O hook de PostToolUse
  já dispara o teste correspondente ao editar um `.py` — não ignore uma falha que ele mostrar.

## Denylist — nomes que nunca entram no repo (crítico)

- O hub roda ao lado de trabalho para empregadores/clientes. Os nomes deles **nunca** podem
  chegar ao repo — nem em exemplos, testes, docs ou mensagens de commit.
- A lista vive **só** em `.env` (gitignored): `COMMIT_DENYLIST="..."` (substrings, case-insensitive).
  Os git hooks em `.githooks/` (habilitados por clone via `scripts/setup.sh`) rodam
  `scripts/check_denylist.py` no `pre-commit` e no `commit-msg` e **bloqueiam** (exit 1) qualquer hit.
- Antes de sugerir um commit, rode `python3 scripts/check_denylist.py --staged` e trate um hit
  como bloqueio real, não aviso.

## verifica-nao-infere (filosofia do projeto)

- Nunca aceitar sinal indireto como prova. Medir a coisa em si: cobertura, bytes lidos, contagem
  de linhas, marcadores de erro — **não** exit code, "o processo existe?" ou última linha do log.
- Em job longo: `indexados + pulados + erros == enumerados`, por motivo. Se não fecha, o resultado
  não vale. Erro nunca é engolido — um `except: continue` vira linha com marcador e contagem.
- Detalhe completo na skill `verifica-nao-infere`.

## Diffs

- Patches pequenos, mínimos, só o necessário. Não reformatar código não tocado, não renomear/mover
  sem necessidade. Não adicionar docstrings/comentários/type hints em código que não foi alterado.
