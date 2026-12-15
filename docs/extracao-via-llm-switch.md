# Extração de fatos pelo LLM Switch (modelo local explícito)

## Problema

1. Com `FACTS_LLM=auto`, a cadeia padrão `llamacpp,codex,claude,cursor` cai sozinha para CLIs externos quando o
   llama.cpp falha. O fallback é implícito e usa APIs pagas ou contas externas.
2. O `llamacpp` falava direto com o llama-server (8080) com outro modelo (`qwen3.6-27b-q6`, denso, ~22 GB).
   Na rodada noturna, isso pode carregar um modelo grande ao lado do residente, gerando pressão de memória ou
   descarregamentos pelo router.
3. Os providers CLI herdavam o ambiente inteiro (`_cli_env`). Se o extrator rodasse dentro de uma sessão aberta por
   um launcher do LLM Switch (`claude-switch openrouter/...`, por exemplo quando o agente chama `amh` pelo terminal),
   o `claude -p` iria para o mesmo gateway e modelo, inclusive um remoto pago.

Medido em 15/12/2026: nenhum hook de sessão chama LLM.
- `capture_session.py` monta o resumo por heurística.
- `console_bridge.py` só posta o evento no Agent Console.
- A extração roda no job noturno (`com.agent-memory-hub.nightly`), cujo launchd passa só `HOME` e `PATH`.

## Mudança

- **Provider `llmswitch`** (`scripts/extract_facts.py`):
  - destino `LLMSWITCH_URL` (só loopback; padrão `http://127.0.0.1:8090`);
  - modelo `LLMSWITCH_MODEL`, sempre enviado como `local/<apelido>`. O gateway nunca manda `local/...` para provedor remoto;
  - chave de inferência do gateway em `LLMSWITCH_API_KEY_FILE` (padrão `~/.config/llm-proxy/api-key`), nunca a de admin;
  - cabeçalho `X-LLM-Agent: agent-memory-hub`;
  - antes de pedir, confere em `/v1/models` se o apelido existe no motor local **ativo**. Se não existir (outro motor
    ativo, gateway fora do ar), falha sem carregar nada.
- **Sem fallback:** com `FACTS_LLM=llmswitch` não há cadeia. Uma falha deixa a sessão pendente; a fila é o
  `facts_extracted_at` vazio, persistido no store, e a próxima rodada tenta de novo.
- **`_cli_env`:** remove as variáveis de roteamento de sessão (`ANTHROPIC_BASE_URL`, `ANTHROPIC_AUTH_TOKEN`,
  `ANTHROPIC_MODEL`, `ANTHROPIC_DEFAULT_*_MODEL`, `ANTHROPIC_CUSTOM_HEADERS`, `CLAUDE_CODE_SUBAGENT_MODEL`,
  `CLAUDE_CODE_MAX_CONTEXT_TOKENS`, `LLM_SWITCH_API_KEY` e `ANTHROPIC_API_KEY` vazia).
  - Preserva a autenticação nativa, por exemplo `CLAUDE_CONFIG_DIR` e `CLAUDE_CODE_OAUTH_TOKEN`.
  - Mantém `AMH_NO_CAPTURE=1`, que impede a captura recursiva.
- **`bench_extract.py --provider llmswitch`** mede o mesmo caminho.

## Ativação (depois do merge deste branch)

No `.env` do hub (`~/Development/agent-memory-hub/.env`):

```
FACTS_LLM="llmswitch"
LLMSWITCH_MODEL="qwen3.6-35b-a3b"
```

`FACTS_CHAIN` e `LLAMACPP_*` deixam de ser usados pela extração e podem ficar como estão.

**Não ative antes do merge.** O código da `main` não conhece `llmswitch`: a extração falharia (sem fallback) e as
sessões ficariam pendentes até o merge.

## Validação (15/12/2026)

- Testes: 6 novos em `tests/test_extract_facts.py`:
  - destino e modelo `local/`;
  - recusa de remoto e de modelo ausente sem inferência;
  - recusa fora do loopback;
  - sem cadeia de fallback;
  - `_cli_env` sem roteamento de sessão;
  - chave real preservada.

  Suíte: 509 ok, 1 falha **preexistente**, que também falha na `main` (`test_capabilities.py::test_r3_launch_refuses…`, depende de estar fora de uma sessão lançada).
- Destino efetivo, pelo `uso.jsonl` do gateway: 8 de 8 pedidos `agent-memory-hub` → servidor `llama`, `remoto=false`,
  `local/qwen3.6-35b-a3b` → `qwen3.6-35b-a3b-agente`, status 200; nenhum remoto no período; custo 0.
- Benchmark (somente leitura, 8 sessões):
  - 8 de 8 ok, 2 vazias;
  - 37 fatos (21 preferências, 10 procedimentos, 3 configs, 2 fatos, 1 decisão);
  - 14 quase duplicados (≥ 0,90);
  - ~18 s por sessão;
  - a produção tinha 13 fatos armazenados nessas sessões, depois do dedup.

  Saídas em `eval-results/` (não versionado: contém fatos pessoais).

## Modelo

`qwen3.6-35b-a3b` (MoE, ~3B ativos) é o modelo que já fica residente para o Hermes e os agentes. Usá-lo não carrega
nada a mais e é rápido como um modelo pequeno. Não há modelo geral de 4B/8B instalado (o único de 7B,
`whiterabbitneo-v3-7b`, é especializado em segurança). Avaliar um de 4B/8B exige baixar o modelo; não foi feito.
