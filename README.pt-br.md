# agent-memory-hub

> 🇺🇸 Read in [English](README.md).

![agent-memory-hub](docs/banner.png)

Memória **persistente e compartilhada para agentes de IA** de código (Claude Code, Codex, Cursor
e qualquer ferramenta com MCP/REST), guardada no **seu próprio Supabase**. Toda sessão é salva
automaticamente numa tabela Postgres e recuperada no início da próxima, atravessando
**sessões, instâncias e máquinas**.

Um princípio diferencia tudo: **memória em que você confia, que se explica, e que é sua**. Não uma caixa-preta.

- **Explicável.** O recall mostra a proveniência de cada item (do fato: confiança e idade; da
  sessão: o `session_id`), e a confiança de um fato **decai com o tempo**, então memória velha
  desbota sozinha.
- **Com humano no portão.** O perfil cross-projeto e suas regras são **propostos**, nunca
  aplicados sozinhos. Você aprova ou rejeita; nada reescreve em silêncio como o agente trabalha.
- **Seu.** Postgres puro no seu Supabase. `pg_dump` quando quiser. Sem SaaS no meio, zero lock-in.

## Por quê

O Claude Code começa cada sessão do zero. Ferramentas como claude-mem ou mem0 resolvem isso, mas
ou guardam local (sem cross-máquina) ou passam por um serviço hospedado, e a maioria **aplica
sozinha** o que extrai. O `agent-memory-hub` é a versão self-owned e auditável: uma tabela no
Supabase que é sua, camadas opcionais que você liga conforme precisa (busca semântica, fatos,
um perfil cross-projeto do dev, backups), e um humano no loop sempre que a memória muda como o
agente se comporta.

- **Cross-sessão / instância / máquina:** qualquer setup apontando pro mesmo Supabase compartilha tudo.
- **Destilado, não despejado:** o recall injeta contexto compacto, ranqueado e explicável, não transcript cru.
- **Auto-melhorante, nos seus termos:** aprende como você trabalha entre projetos e propõe regras; você decide.

![Loop do perfil: sintetizar, revisar, aplicar](docs/profile-demo.gif)

> _Execução ilustrativa com dados genéricos. O loop: sintetiza um perfil de como você
> trabalha, você revisa cada padrão, aprova, e as regras aprovadas vão pra um arquivo que o
> seu `CLAUDE.md` importa. A máquina propõe, você decide._

## vs. `CLAUDE.md` / `AGENTS.md`

Eles não competem: `CLAUDE.md` (e o `AGENTS.md` do Cursor) são **instruções estáticas que você
escreve à mão**; o `agent-memory-hub` é **memória dinâmica capturada automaticamente**. Um
responde *"como eu quero que você trabalhe"* (convenções, comandos canônicos, regras); o outro
responde *"o que já fizemos, decidimos e quebramos antes"* — contexto episódico que não cabe num
arquivo mantido à mão porque muda a cada sessão.

| | `CLAUDE.md` / `AGENTS.md` | `agent-memory-hub` |
|---|---|---|
| **Natureza** | Instruções estáticas, escritas à mão | Memória dinâmica, capturada automaticamente |
| **Origem** | Você digita e mantém | Gerada do seu histórico real de sessões |
| **Tipo de conhecimento** | Regras ("sempre faça assim") | Episódico ("o que aconteceu / foi decidido / foi resolvido") |
| **Cross-sessão** | Recarrega o mesmo texto toda vez | Lembra sessões *específicas* passadas, sob demanda |
| **Cross-máquina** | Só se você versionar o arquivo | Automático (Supabase compartilhado) |
| **Evolui sozinho?** | Não | Sim — captura, e propõe regras (você aprova) |
| **Manutenção** | Você mantém à mão | Se mantém sozinho |

**Onde cada um ganha.** O `CLAUDE.md` é determinístico e versionado: uma regra escrita à mão
sempre carrega, igual, em todo PR — ideal pra convenções de commit, comandos de build, regras de
módulo, e tudo que *tem* que ser fixo. A memória é ranqueada e probabilística, e brilha onde um
arquivo estático estruturalmente não consegue: lembrar automaticamente, entre toda
sessão/máquina/ferramenta, de forma auditável e sua — pra você parar de re-explicar o projeto a
cada sessão.

**Eles se conectam.** Os dois não são rivais — o hub *alimenta* o `CLAUDE.md`. O perfil
cross-projeto observa seus padrões, **propõe regras**, você aprova, e elas vão pra um
`profile-rules.md` que o seu `CLAUDE.md` importa (`@~/.claude/profile-rules.md`). É o loop que
transforma histórico episódico nas regras estáticas que um `CLAUDE.md` guarda — fechando a
lacuna entre *o que aconteceu* e *como sempre trabalhar*. Use os dois: regras pro que precisa ser
garantido, memória pra tudo que você esqueceria.

## Features

- **Captura automática** de toda sessão, com checkpoint por turno que sobrevive a crash. Abra uma
  sessão com `AMH_NO_CAPTURE=1` para ela não entrar na memória.
- **Segredos nunca persistem:** redação sempre ligada na captura mascara blocos de private key,
  tokens de cloud/API e credenciais `NOME=valor` antes de qualquer coisa chegar ao banco, e o
  que você envolver em `<private>...</private>` na conversa nunca é gravado.
- **Recall** no início: um resumo de uma linha por sessão relevante, mais os **fatos** duráveis
  do projeto atual. Cada item carrega sua **proveniência** (do fato: confiança e idade; da
  sessão: o `session_id`), então o recall é explicável. A confiança dos fatos **decai com a
  idade** (half-life por tipo), então fato velho desbota do recall sem ser deletado.
- **Recall com orçamento de tokens:** o contexto injetado tem teto rígido (`RECALL_MAX_TOKENS`,
  default 1500). Estourou, degrada com elegância — primeiro índice compacto (detalhe completo a
  um `get_session` de distância via MCP), depois caem os itens de menor prioridade. Cada injeção
  fica registrada em `hooks/recall.log` (o que entrou, custo estimado, o que foi cortado) —
  memória sem caixa-preta e sem queimar teu budget de tokens.
- **Busca** em todo o histórico: **híbrida** (keyword + semântico via `pgvector`), com
  **`--rerank`** opcional via LLM.
- **Camada de fatos** (opcional, bring-your-own-LLM): preferências / decisões / configs /
  **procedimentos** (how-tos que funcionaram) duráveis, com validade temporal, deduplicados por
  significado. Fato novo que contradiz um quase-igual antigo **superseda ele** já na extração
  (`valid_until` + `superseded_by`, não-destrutivo) em vez de acumular memórias conflitantes.
- **Job de defrag** (`scripts/defrag_facts.py`, opcional): passada periódica estilo sleep-time
  com teu LLM local — superseda duplicatas, invalida fatos efêmeros que envelheceram.
  Não-destrutivo, conservador por default (na dúvida, mantém).
- **Perfil de desenvolvedor** (opcional): destila como você trabalha *entre todos os seus
  projetos* num perfil, e transforma os padrões que você aprova em regras que o agente segue.
  Um loop auto-melhorante, com humano no portão.
- **Regras → enforcement** (`scripts/enforce_rules.py`, opcional): regra aprovada que dá pra
  mecanizar vira guard PreToolUse que *bloqueia* o comando shell violador — regra em markdown é
  wish list; hook é contrato. Com humano no portão: dry-run mostra cada regex, e ele nunca edita
  teu `settings.json` sozinho.
- **Cross-ferramenta:** Claude Code, Codex CLI e Cursor CLI (`agent`) via hooks, Cursor IDE via adapter, qualquer ferramenta via o template.
- **Skills sincronizadas entre máquinas, aprovadas por máquina:** o `amh sync` (também no
  nightly, no `amh import` e em background a cada início de sessão, no máximo a cada 10 min;
  `SESSION_SYNC=0` desliga) publica as skills de `~/.claude/skills` no hub e instala só as
  aprovadas para aquela máquina na aba **Sincronização** do dashboard: uma cópia em
  `~/.claude/skills` (Claude Code; o Cursor lê também) e um link em `~/.agents/skills` (Codex).
  Editada nas duas máquinas: vence a mais recente e a outra vai para backup. Skills que são
  link para um repositório próprio nunca são sobrescritas. **Hooks e permissões** sincronizam
  do mesmo jeito (fase 2): hooks do Claude Code e do Codex (fora os do próprio hub e os de
  apps/plugins) e regras de permissão do Claude Code e do Cursor CLI, um item por regra; hook
  editado vira item novo, pendente; caminhos da home são reescritos por máquina; hook cujo
  script não existe na máquina não é instalado; todo merge num arquivo de config faz backup
  antes. **Servidores MCP** (fase 3: Claude Code por conta, Codex, Cursor) sincronizam pelo
  CLI de cada ferramenta quando ele existe; credenciais nunca saem da máquina (viajam como
  `__LOCAL__` e o destino só instala o servidor se já tiver aquele valor), e uma edição na
  origem devolve o servidor a pendente. A **política do guard** (`guard.json`) também é um
  item: aprove a política de uma máquina para outra que não tem.
- **Uma política de proteção para quatro ferramentas:** o `hooks/guard.py` roda antes de
  comandos de shell e escritas de arquivo no Claude Code, Codex, Cursor e Gemini CLI (o
  `install_guard.py` liga no formato de hook de cada uma) e aplica uma política local só, o
  `guard.json` (fora do git; parta do `guard.example.json`): comandos destrutivos com exceções
  explícitas, caminhos protegidos e segredos de alta precisão no texto escrito. Conferido
  contra 4,6 mil chamadas reais do histórico do autor antes de substituir um guard anterior.
- **Arquivo dos transcripts brutos (opcional):** as ferramentas apagam os transcripts locais
  (o Claude Code depois de `cleanupPeriodDays`, 30 dias por padrão). Com `ARCHIVE_RAW=1`, o
  `archive_transcripts.py` (nightly, ou `amh import`) envia os transcripts completos de Claude
  Code, Codex e Cursor para um bucket privado do Supabase Storage: com a mesma máscara da
  captura, sem imagens em base64, comprimidos (uns 40 MB/mês com uso pesado). Projetos de
  trabalho (`ARCHIVE_EXCLUDE`, padrão `COMMIT_DENYLIST`) ficam de fora, já que o bruto tem
  arquivos de código inteiros.
- **Levar a memória sem usar a rede:** uma máquina que não pode enviar nada usa o backend SQLite
  local e exporta um snapshot cifrado com [age](https://age-encryption.org), que você leva à mão e
  junta ao hub em outra máquina com `amh merge` (sem duplicar, sem apagar, com contagem de linhas
  conferida). O `amh work-export` captura e exporta num comando só, no macOS sob um sandbox que
  nega todo acesso à rede.
- **Fatos verificados contra o código:** um fato que cita um arquivo do repo é conferido toda
  noite no clone local do projeto (`verify_facts.py`); se o arquivo sumiu, o recall mostra o
  fato com um aviso e baixa a prioridade dele. Não-destrutivo: o aviso some quando o arquivo volta.
- **Passagem de contexto entre ferramentas:** comece numa ferramenta e continue em outra. Quando
  o último trabalho num projeto foi em outra ferramenta ou outra máquina (últimas 24h), o recall
  abre com onde parou: o objetivo, o último pedido, a última resposta do agente e o estado do git
  salvo na captura (branch, commit, arquivos não commitados). Sob demanda: `get_handoff` no MCP
  ou `amh handoff`. O `amh continuar <claude|codex|cursor>` abre esse agente com o contexto da
  última sessão da pasta.
- **[Agent Console](#agent-console-opcional)** (app desktop opcional): rode Claude Code, Codex e
  Cursor lado a lado e deixe um delegar tarefa para outro.
- **[Capacidades por projeto](#capacidades-por-projeto):** escolha quais MCPs, skills e plugins
  cada projeto carrega.
- **Custo por tarefa:** o `amh cost` soma quanto cada tarefa custou no Claude Code e no Codex.
  Uma tarefa é o projeto mais a branch do git, quando o trabalho foi numa feature branch; senão, a
  própria sessão. A captura guarda os tokens por modelo, e o valor em dólar é calculado na hora
  pela tabela pública de preços de API (`hooks/usage.py`): serve para comparar tarefas,
  ferramentas e modelos, não é a sua fatura. `--by project|tool|model` reagrupa. O Cursor não
  registra tokens e é contado à parte.
- **Pergunte à memória pelo terminal:** `amh ask "como configuramos o backup?"` responde a partir
  do seu histórico e cita as sessões usadas (`amh show <id>` abre uma). Só os trechos mais
  próximos da pergunta vão para a LLM, a mesma da camada de fatos (`--llm` troca, `--context`
  mostra o que seria enviado). Quando a memória não tem a resposta, ele diz. Sessões e fatos que
  casam com a `COMMIT_DENYLIST` ficam fora do que é enviado, exceto na própria máquina do trabalho.
- **MCP server** (`scripts/mcp_server.py`, stdlib puro): tools dedicadas — `recall_relevant`,
  `recent_sessions`, `get_facts`, `get_handoff`, `get_session` — pra qualquer agente MCP (Claude Code, Cursor,
  Codex) consultar a memória **on-demand, com a tarefa em mãos**, não só o recall passivo do boot.
- **Console de memória** (`scripts/memory.py`): navegue, busque e inspecione pelo terminal —
  `stats`, `recent`, `search`, `facts`, `show`, `profile`, mais `standup` (o que você tocou
  hoje/na semana), `health`, `log` e `doctor`. Instalável como comando `amh` global (`pipx install -e .`).
- **Export em Markdown** (`amh export`): dump legível e versionável no git de fatos, resumos de
  sessão e regras aprovadas — leia, diffe e commite o que teu agente sabe. O banco continua a
  fonte de verdade; o export é a cópia auditável.
- **Procedimentos → skills** (`amh skills`, ou escolha no dashboard): promove fatos `procedure` (how-tos que funcionaram
  numa sessão real) a arquivos `SKILL.md` do Claude Code, fechando o ciclo *sessão → fato
  procedural → skill reutilizável*. Dry-run por default, e nunca sobrescreve skill existente —
  depois de criada, o arquivo é seu pra editar.
- **Saúde & observabilidade** (`memory.py health` / `log`): reconcilia transcripts locais com o
  Supabase e vigia a taxa de erro da captura, então uma **falha silenciosa de captura aparece**
  em vez de passar batido — memória que você *verifica*, não só confia. Sessões deixadas de fora de
  propósito aparecem à parte, não como falha. O `amh doctor` confere a instalação: runtimes, `.env`,
  um handshake MCP de verdade e um ping no banco.
- **Digest semanal** (`scripts/weekly_digest.py`): resumo de 7 dias entre todos os projetos
  (sem LLM), com gancho pro seu fluxo de conteúdo.
- **Testado & medido:** uma suíte pytest offline + CI (em todo push/PR) travam o pipeline de
  captura pra os bugs silenciosos não voltarem, e um harness de eval de recall
  (`scripts/eval_recall.py`, hit@k / MRR) faz a qualidade do recall ser *medida*, não assumida —
  foi assim que confirmamos que um viés de recency pioraria e mantivemos a fusão híbrida 1:1
  como default calibrado.
- **Backups seus:** `pg_dump` diário em `.sql` portável. Zero lock-in.
- **Sem LLM no núcleo** (a parte "semântica" usa modelo embarcado, não LLM de chat); cada peça
  com LLM é opcional e tem opção grátis.

## Como funciona

```mermaid
flowchart TD
    subgraph S["Sessão de IA (Claude Code)"]
        direction TB
        SS["SessionStart"] --> RECALL["recall_session.py<br/>injeta um resumo das sessões anteriores relevantes"]
        STOP["Stop (a cada turno)"] --> CAP["capture_session.py<br/>checkpoint contínuo, background, upsert"]
        SE["SessionEnd"] --> SAVE["capture_session.py<br/>salvamento final"]
    end

    RECALL -.->|lê| DB[("Supabase, seu projeto<br/>tabela public.sessions")]
    CAP -->|grava| DB
    SAVE -->|grava| DB

    DB -->|opcional| DUMP["pg_dump<br/>cron num host always-on"]
    DUMP --> GZ([".sql.gz"])
    GZ --> PULL["puxa pra sua máquina"]
```

- A captura é **idempotente** (upsert por `session_id`). O checkpoint do `Stop` faz com que
  até um kill abrupto preserve a sessão até o último turno.
- **Sessões muito longas** (mais de 2M de caracteres) são salvas no máximo a cada 10 minutos
  enquanto você trabalha, e sempre no fim, porque cada gravação reescreve a conversa inteira. O hub
  guarda até 5M de caracteres; acima disso, fica com o começo e o fim e deixa de fora o meio, que
  continua no transcript local. Uma gravação que falhou ou foi adiada fica anotada na máquina, e o
  backfill noturno a refaz.
- O recall injeta só um **resumo compacto** (uma linha extrativa por sessão, não o transcript
  cru). Os transcripts completos ficam disponíveis sob demanda via Supabase MCP ou REST.
- O resumo é **determinístico e sem LLM**: o hook guarda a primeira pergunta substantiva, a
  última e os contadores de turnos. Rode `sql/04-summary.sql` para adicionar a coluna.

## O que é automático vs. o que espera por você

A regra de design: **coletar e ler é automático; tudo que muda como o teu agente se comporta
passa por você.** A divisão é proposital — é a defesa deste projeto contra memory poisoning
(veja os non-goals no [`ROADMAP.md`](ROADMAP.md)). `amh help` imprime esse mapa no terminal.

**Automático — hooks; você nunca executa nada:**

| O quê | Quando roda |
|---|---|
| Captura da sessão (checkpoint por turno + save final) | todo `Stop` / `SessionEnd` |
| Redação de secrets + remoção de `<private>` | dentro da captura, sempre |
| Recall injetado (fatos + sessões relevantes) | todo `SessionStart` |
| Orçamento de tokens + log de injeção (`hooks/recall.log`) | dentro do recall, sempre |
| Supersessão temporal de fatos | dentro da extração de facts, quando ela roda |

**Agendado — o job noturno (`scripts/install_nightly.sh`, em UMA máquina só):**

| O quê | Quando | Nota |
|---|---|---|
| Sessões do Claude Code que os hooks perderam | toda noite | só relata até você definir `NIGHTLY_BACKFILL=1` ([por quê](#configurando-em-outra-máquina)) |
| Import de sessões do Codex / Cursor / Cursor CLI (adapters) | toda noite | lê os transcripts locais desta máquina; pula os `codex exec` do próprio hub |
| Extração de facts das sessões novas | toda noite | teto de `EXTRACT_MAX_SESSIONS` (30); `FACTS_LLM=auto` cai de llama.cpp → Codex → Claude → Cursor |
| Fatos conferidos contra o código | toda noite | sinaliza fatos que citam um arquivo que sumiu |
| Embeddings pendentes | toda noite | sem LLM |
| Arquivo dos transcripts brutos | toda noite | só com `ARCHIVE_RAW=1` |
| Sync de skills, hooks, permissões e MCPs | toda noite | instala só o que você aprovou para a máquina |
| Defrag, padrões do perfil, `DIGEST.md` | semanal (`NIGHTLY_WEEKLY_DAY`, default domingo) | padrões ficam só *propostos* |

O `amh health` mostra quando rodou por último, qual passo falhou e quantas sessões ainda
esperam extração, pra o ciclo não parar em silêncio. `amh nightly` roda agora.

**Sob demanda — as mesmas peças, uma de cada vez:**

| O quê | Comando | Nota |
|---|---|---|
| Extração de facts | `python3 scripts/extract_facts.py` | precisa do teu LLM acessível (ex.: llama.cpp local) |
| Re-extrair sessões antigas | `amh reprocess [how-to\|all]` | um comando: reseta + roda em loop até esvaziar (o dedup mantém seguro). Com `--embed`, também preenche embeddings de sessão |
| Defrag / reflexão | `python3 scripts/defrag_facts.py` | idem; não-destrutivo |
| Embeddings pendentes | `python3 scripts/embed_pending.py` | **sem LLM** — só chama a função de embed do Supabase; ideal pra cron na EC2 (precisa só da `EMBED_KEY`) |

**Manual de propósito — com humano no portão (todos são dry-run por default):**

| O quê | Comando | Por que ter portão |
|---|---|---|
| Padrões → regras no `CLAUDE.md` | `amh profile` (aprovar) e depois `apply_profile_rules.py --write` | uma regra muda como o agente age em tudo |
| Regras → hook bloqueador | `enforce_rules.py --write` | um regex errado bloqueia comando legítimo |
| Procedures → skills | `amh skills --write` | uma skill entra no contexto do teu agente |
| Export em Markdown | `amh export` | snapshot sob demanda |

## Requisitos e ferramentas suportadas

A memória em si é só Postgres, então o que é específico de ferramenta é apenas a captura e o
recall automáticos.

| Ferramenta | Captura | Recall no início da sessão |
|---|---|---|
| [Claude Code](https://claude.com/claude-code) | hooks, a cada turno | sim |
| Codex CLI | hook, a cada turno (adapter como backfill) | sim |
| Cursor CLI (`agent`) | hook, a cada turno (adapter como backfill) | sob demanda, via MCP |
| Cursor IDE | adapter (nightly ou `amh import`) | sob demanda, via MCP |

- **Ler e consultar a memória compartilhada:** qualquer ferramenta de IA com MCP ou REST,
  por exemplo Cursor, Codex CLI, Gemini CLI ou ChatGPT, via Supabase MCP ou a REST API.
- **Capturar de outra ferramenta:** um **adapter** varre os transcripts locais dela e sobe os
  novos (`scripts/adapters/`); veja
  [Capturar de outras ferramentas](#capturar-de-outras-ferramentas-adapters) pra adicionar mais.

Também precisa:

- Um projeto [Supabase](https://supabase.com) (free tier).
- `python3` (hooks e backup são stdlib puro, sem pip).

## Começando (e: como configurar em outra máquina)

> **Atalho:** depois de clonar e preencher o `.env`, rode `./scripts/setup.sh`. Ele aplica as
> migrações SQL e instala os hooks do Claude Code num passo só (idempotente; não liga a camada
> opcional de fatos com LLM). Os passos manuais abaixo explicam o que ele faz.

### 1. Clone
```bash
git clone https://github.com/carloshpdoc/agent-memory-hub.git
cd agent-memory-hub
```

### 2. Crie um projeto Supabase
Em [supabase.com](https://supabase.com): novo projeto. Ative **Data API** e **RLS**.
Pegue em **Settings > API**: Project URL, publishable key, secret key.

### 3. Aplique o schema
Abra o **SQL Editor** no Supabase e rode [`sql/01-schema.sql`](sql/01-schema.sql).
Ele cria a tabela `sessions`, o índice full-text e o RLS.

### 4. Configure o `.env`
```bash
cp .env.example .env
# edite o .env com seu SUPABASE_URL e SUPABASE_SECRET_KEY (e as vars de backup, se usar)
```
O `.env` é gitignored. Os hooks leem dele direto.

### 5. Ligue os hooks no Claude Code
Adicione no seu `settings.json` (`~/.claude/settings.json` para escopo user), usando o
**caminho absoluto** do seu clone:

```json
{
  "hooks": {
    "SessionStart": [
      { "matcher": "", "hooks": [
        { "type": "command", "command": "python3 /CAMINHO/ABS/agent-memory-hub/hooks/recall_session.py", "timeout": 15 }
      ]}
    ],
    "Stop": [
      { "matcher": "", "hooks": [
        { "type": "command", "command": "payload=$(cat); printf '%s' \"$payload\" | python3 /CAMINHO/ABS/agent-memory-hub/hooks/capture_session.py >/dev/null 2>&1 &" }
      ]}
    ],
    "SessionEnd": [
      { "matcher": "", "hooks": [
        { "type": "command", "command": "python3 /CAMINHO/ABS/agent-memory-hub/hooks/capture_session.py", "timeout": 20 }
      ]}
    ]
  }
}
```
> Se você já tem hooks nesses eventos, **acrescente** estas entradas aos arrays existentes.

### 6. (opcional) Adicione o Supabase MCP
Deixa o agente consultar as memórias de forma interativa:
```bash
claude mcp add --scope user --transport http supabase \
  "https://mcp.supabase.com/mcp?project_ref=<SEU_PROJECT_REF>"
# depois autentique: /mcp > supabase
```

### 7. (opcional) Módulo de backup
Num host always-on com `pg_dump` igual ou acima da versão major do seu Postgres, e o repo clonado:
- Coloque as credenciais do pooler no `~/.pgpass` (chmod 600):
  `HOST:5432:postgres:postgres.<PROJECT_REF>:SENHA`
- Preencha as vars `PG_POOLER_*` no `.env`.
- Cron: `30 3 * * * /CAMINHO/ABS/agent-memory-hub/scripts/backup.sh >> .../backup.log 2>&1`
- Puxe cópias pro local com `scripts/pull-backups.sh` (defina `REMOTE_SSH` e `SSH_KEY` no `.env`).

## Configurando em outra máquina

É o ponto central, e é trivial:

1. Clone o repo na nova máquina.
2. Copie o **mesmo `.env`** (mesmas credenciais Supabase).
3. Rode `./scripts/setup.sh`.

Pronto. Essa máquina passa a gravar e ler na **mesma memória compartilhada**. As migrações são
idempotentes (e puladas se ela não tiver credenciais de banco, já que o schema é compartilhado).
A camada de fatos fica desligada, então uma máquina mais fraca só captura e lê, enquanto a
extração pesada de fatos roda só onde você habilitar.

Para também subir o histórico **anterior** do Claude Code daquela máquina (sessões de antes dos
hooks), rode `python3 scripts/backfill_sessions.py --dry-run` para prever, depois sem a flag para
enviar. É idempotente (pula as sessões que já estão no Supabase).

Sessões abertas com `AMH_NO_CAPTURE=1` (benchmarks, rotinas agendadas que você não quer como
memória) nunca são gravadas. Os hooks anotam o ID delas em `.capture-exclusions.jsonl` (local, fora
do git: ID, conta, motivo e data, sem conteúdo), então o backfill as pula e o `amh health` não as
conta como faltando. As abertas assim **antes** de esse arquivo existir não estão nele: revise o
dry-run e registre-as com `--exclude-from revisadas.json --apply`. Depois, defina
`NIGHTLY_BACKFILL=1` no `.env` para o job noturno importar o que os hooks perderam; sem isso, esse
passo só relata. Uma sessão que falha 3 vezes fica suspensa até o `--retry-failed`.

## Capturar de outras ferramentas (adapters)

Os hooks do Claude Code são um caminho de captura. Ferramentas sem hooks de ciclo de vida são
cobertas por um **adapter** que varre os transcripts locais delas e sobe os novos (idempotente),
igual ao `backfill_sessions.py`. O job noturno roda os adapters (ou ponha num cron) e eles gravam com `tool=<nome>`, então
recall, busca e fatos tratam todas as ferramentas igual.

- **Codex CLI** ([`scripts/adapters/codex.py`](scripts/adapters/codex.py)) lê
  `~/.codex/sessions/**/rollout-*.jsonl`. Rode com `--dry-run` para prever. Sessões abertas pelo próprio hub (prompt começando com `[agent-memory-hub:internal]`) são puladas.
  O Codex também ganha **hooks nativos** (o `install_hooks.py` escreve `~/.codex/hooks.json`):
  recall no SessionStart e captura a cada turno no Stop ([`hooks/codex_capture.py`](hooks/codex_capture.py)),
  então as sessões chegam na hora; aprove uma vez no `/hooks` do Codex. O adapter continua como
  backfill (`amh import` roda ele e o do Cursor sob demanda). Os dois adapters aplicam a mesma
  máscara de segredos/`<private>` da captura do Claude Code.
- **Cursor** ([`scripts/adapters/cursor.py`](scripts/adapters/cursor.py)) lê o chat do Cursor do
  seu store SQLite (`.../Cursor/User/globalStorage/state.vscdb`), reconstruindo cada conversa a
  partir das bubbles de mensagem. Um guard pula conversas ainda em andamento. `--dry-run` pra
  prever; em outro SO, aponte o banco com `CURSOR_DB=...`.
- **Cursor CLI** ([`scripts/adapters/cursor_cli.py`](scripts/adapters/cursor_cli.py)), o comando
  `agent` (antes `cursor-agent`), guarda os chats separados do IDE, em
  `~/.cursor/chats/<md5(workspace)>/<chat>/` (`meta.json` com o cwd, `store.db` com blobs
  endereçados por conteúdo). O adapter lê o pedido (`<user_query>`) e as respostas em texto do
  agente, sem o contexto que o CLI injeta, o raciocínio e as chamadas de ferramenta. Cada turno é
  capturado com o estado do git: o CLI roda os hooks do Claude Code (`~/.claude/settings.json`), e a
  captura do Stop repassa os turnos dele (transcript em `~/.cursor/projects/*/agent-transcripts/`)
  para este adapter; um hook `stop` nativo ([`hooks/cursor_capture.py`](hooks/cursor_capture.py),
  ligado pelo `install_hooks.py` em `~/.cursor/hooks.json`) faz o mesmo. O `amh continuar` também relê o último
  chat da pasta antes de procurar, então Cursor CLI → Claude Code funciona na hora. O
  `amh import` e o nightly fazem o backfill do resto. Aponte outra pasta com `CURSOR_CHATS=...`.
- **Adicionar uma ferramenta:** escreva um adapter pequeno que mapeie os transcripts dela para
  `(session_id, cwd, turnos user/assistant)` e faça upsert com `tool=<nome>`. Use o `codex.py`
  (JSONL) ou o `cursor.py` (SQLite) como template. Gemini CLI é uma boa primeira contribuição.

## Referência de configuração

| Var | Usada por | Significado |
|-----|-----------|-------------|
| `SUPABASE_URL` | hooks, backup.py | `https://<ref>.supabase.co` |
| `SUPABASE_SECRET_KEY` | hooks | service_role key (escreve, ignora RLS) |
| `PG_POOLER_HOST`, `PG_POOLER_USER` | backup.sh | host do Session Pooler, `postgres.<ref>` |
| `BACKUP_DIR`, `KEEP` | backup.sh, backup.py | diretório de saída, quantos manter |
| `REMOTE_SSH`, `SSH_KEY` | pull-backups.sh | host always-on, chave SSH |
| `EMBED_KEY` | embed_pending.py, search.py | guard da função de embeddings (Fase 2) |
| `CHUNK_MAX_SECONDS` | embed_pending.py | tempo máximo de chunking por rodada (default 600) |
| `COMMIT_DENYLIST` | .githooks (check_denylist.py) | nomes separados por vírgula (empregadores, clientes) que bloqueiam o commit se aparecerem no diff, nos paths ou na mensagem; o `setup.sh` ativa os hooks |
| `WORKSPACE_ROOTS` | hooks, adapters | onde ficam os projetos, separados por `:` (default `~/Development`). Pasta sem git dentro dela vira o primeiro segmento |
| `PROJECT_ALIASES` | hooks, extração | pares `glob=chave`, ex.: `shop-app-clone*=shop-app`, pra clones que só existem em outra máquina |
| `EXTRACT_MAX_SESSIONS` | extract_facts.py, nightly.py | sessões por rodada (default do nightly 30; 0 = sem teto) |
| `FACTS_LLM`, `FACTS_CHAIN` | fatos, `amh ask`, perfil | qual LLM usar e a ordem do fallback no `auto` (veja [Fatos](#fatos-e-preferências-opcional-fase-4)) |
| `NIGHTLY_BACKFILL` | nightly.py | `1` deixa o job noturno importar as sessões do Claude Code que os hooks perderam; senão, só relata |
| `CAPTURE_SKIP_PATHS` | captura do Cursor CLI | pastas cujos chats nunca são capturados |
| `ARCHIVE_RAW`, `ARCHIVE_EXCLUDE` | archive_transcripts.py | `1` liga o arquivo dos transcripts brutos; nomes que ficam de fora (padrão `COMMIT_DENYLIST`) |
| `SNAPSHOT_AGE_RECIPIENT`, `SNAPSHOT_AGE_IDENTITY` | snapshot.py | chave pública age para exportar, arquivo da chave privada para juntar |
| `SSL_CERT_FILE` | todos os módulos | certificados CA, para Pythons atrás de inspeção TLS |
| `NIGHTLY_WEEKLY_DAY` | nightly.py | 0=seg … 6=dom (default 6) pra defrag/perfil/digest |
| `AMH_BACKEND` | todos os módulos (store) | `supabase` (padrão) ou `sqlite` (experimental, veja abaixo); o antigo `MEM_BACKEND` ainda é lido como fallback |
| `AMH_DB` | backend sqlite | arquivo do banco (padrão `~/.local/share/agent-memory-hub/mem.db`); o antigo `MEM_DB` ainda é lido como fallback |

**Backend SQLite local (experimental).** `AMH_BACKEND=sqlite` guarda a memória num arquivo
local por máquina em vez do Supabase: as mesmas operações, full-text pelo FTS5 e busca vetorial
pelo [sqlite-vec](https://github.com/asg017/sqlite-vec) quando ele carrega (senão, um fallback em
Python puro, mais lento). Não há sincronização automática entre máquinas: você leva um snapshot
cifrado (`amh snapshot` / `amh merge`). O vetor da consulta ainda vem da Edge Function `embed`. Para testar com os seus dados, copie o Supabase para um arquivo
(o Supabase só é lido) e rode os evals contra ele:

```bash
python3 scripts/copy_store.py --db /tmp/mem.db
AMH_BACKEND=sqlite AMH_DB=/tmp/mem.db python3 scripts/eval_recall.py --auto 60 --spread
```

**Chave de projeto.** O projeto de uma sessão é o nome do repositório no remote do git, então
todos os clones do mesmo repo compartilham memória entre pastas e máquinas. Sessões abertas
fora de um projeto (`/`, `~`, a própria pasta de trabalho) ficam sem projeto: nada é injetado
como "projeto atual" nelas, e os fatos delas recebem o escopo `_none` (buscável, nunca
injetado sozinho). Pra re-chavear um banco existente: `python3 scripts/migrate_project_keys.py`
(simulação) e depois `--apply` (faz backup dos valores antigos; `--restore <arquivo>` desfaz).

## Consultando sua memória

- **Console:** `python3 scripts/memory.py` abre um prompt interativo, ou use como subcomandos:
  `stats`, `recent [N]`, `search [--project P] "<q>"`, `facts [projeto]`, `show <id>`,
  `standup [today|yesterday|week]`, `health`, `log [N]` e outros (`amh help` lista todos). Stdlib puro, sem servidor, sem key num
  browser. Dá pra usar um alias
  (`alias amh='python3 /CAMINHO/ABS/agent-memory-hub/scripts/memory.py'`) ou instalar o comando
  `amh` de verdade a partir do clone: `pipx install -e .` (ou `pip install -e .`). O modo editable
  mantém os arquivos no clone, então config e `amh health` resolvem normal; a config é lida de
  `$AGENT_MEMORY_HUB_ENV`, depois `~/.config/agent-memory-hub/.env`, depois o `.env` do repo.
- **MCP server (dedicado):** `scripts/mcp_server.py` expõe `recall_relevant`, `recent_sessions`,
  `get_facts`, `get_handoff`, `get_session` via stdio/JSON-RPC (stdlib puro, sem deps), pra qualquer
  agente consultar a memória **on-demand com a tarefa no contexto** — não só o recall passivo do
  início. O `recall_relevant` devolve o trecho que casou, não o começo do transcript:
  ```bash
  claude mcp add --scope user agent-memory-hub -- python3 /CAMINHO/ABS/agent-memory-hub/scripts/mcp_server.py
  ```
  No Codex e no Cursor, o `scripts/install_mcp.py` registra (`--dry-run`, `--uninstall`, `--verify`).
- **Supabase MCP:** peça ao agente. Ele roda SQL via Supabase MCP.
- **REST full-text:** `GET /rest/v1/sessions?content_tsv=fts(simple).<termo>` com a secret key.
- **Filtros:** por `project`, `machine`, `started_at`, `session_id`.

## Busca semântica (Fase 2)

Opcional. Adiciona recall por significado em cima do full-text, usando `pgvector` e o modelo
`gte-small` rodando dentro de uma Supabase Edge Function (grátis, sem API externa).

1. Rode [`sql/02-phase2-pgvector.sql`](sql/02-phase2-pgvector.sql). Adiciona a coluna
   `embedding`, o índice HNSW e a RPC `match_sessions`. Rode também
   [`sql/03-hybrid-search.sql`](sql/03-hybrid-search.sql) para a RPC `hybrid_search` e depois
   [`sql/09-session-chunks.sql`](sql/09-session-chunks.sql), pra sessões longas serem buscáveis
   além dos primeiros ~2000 caracteres (ou só rode `python3 scripts/migrate.py`).
2. Defina um segredo de guard e faça deploy da função:
   ```bash
   supabase secrets set EMBED_KEY=$(openssl rand -hex 24)
   supabase functions deploy embed --no-verify-jwt   # as keys novas não são JWT
   ```
   Coloque a mesma `EMBED_KEY` no seu `.env`.
3. Embede as linhas existentes: `python3 scripts/embed_pending.py`. Rode num cron pra manter
   novas sessões embedadas (ex.: `*/15 * * * *` no seu host always-on). Ele também divide cada
   sessão em chunks por turno (até 48 por sessão, um vetor cada); o rank semântico da sessão é
   o do melhor chunk. Cada rodada tem teto de `CHUNK_MAX_SECONDS` e continua na próxima.
4. Busque: `python3 scripts/search.py "como configuramos o backup"`. Roda **hybrid search**
   (keyword + semântico, fundidos com Reciprocal Rank Fusion), então termos exatos que a
   busca vetorial pura perderia ainda aparecem, e vice-versa. Adicione `--rerank` para um
   segundo passe opcional via LLM que reordena os top candidatos por relevância (precisa de `FACTS_LLM`).

A Edge Function devolve só vetores e contadores, nunca o conteúdo das sessões.

## Eval de recall (verifique o recall, não só confie)

A mesma postura que a ferramenta tem com a captura, aplicada ao próprio recall: medir se ele
traz o contexto certo, em vez de assumir. O [`scripts/eval_recall.py`](scripts/eval_recall.py)
roda o caminho real de recall e pontua com **hit@k** e **MRR**.

```bash
python3 scripts/eval_recall.py --auto 30            # regressão de retrieval
python3 scripts/eval_recall.py --auto 60 --spread   # amostra representativa do corpus todo
python3 scripts/eval_recall.py --gold tests/eval/recall_gold.example.json
```

- **`--auto N`** amostra N sessões recentes, transforma o resumo de cada uma numa query, e checa
  se aquela sessão volta no topo. Não prova que o recall é *esperto*, mas grita quando o recall
  está *quebrado* (embeddings fora, FTS mal configurado) — a falha silenciosa que este projeto
  existe pra pegar. Adicione **`--spread`** pra amostrar o corpus inteiro em vez das mais
  recentes (determinístico, reprodutível) — é o modo de medição representativa.
  Queries que saem de várias sessões (prompts agendados ou de template) ficam de fora e são
  contadas: pra elas "a sessão certa" é indefinida.
- **`--gold ARQUIVO`** pontua casos curados `{query, expect:{project?, contains?}}` (os casos
  gold são seus; o arquivo que vem junto é só um exemplo de formato).

Medido no corpus real do autor (645 sessões em 70 projetos, recall híbrido com embeddings por
chunk, `--auto 60 --spread`, out/2026):

| métrica | resultado |
|---|---|
| hit@1 | 81,7% |
| hit@3 | 90,0% |
| hit@5 | 93,3% |
| MRR | 0,860 |

ou seja: dado só o resumo de uma linha de uma sessão passada como query, a sessão exata volta
em primeiro quatro vezes em cada cinco, contra 644 distratores. (O número de jul/2026, 46,7% de
hit@1, vinha de uma amostra enviesada pelos IDs ordenados por data de uma ferramenta e contava
prompts repetidos como erro; ver `docs/00-design-decisions.md`.) Os seus números vão variar com o seu
corpus — o ponto é que dá pra *medir* os seus com um comando. (O harness também matou uma
"melhoria" plausível: peso de recência, medido em −27 a −45 pp de hit@1, rejeitado. Ver
`docs/00-design-decisions.md`.)

## Eval de resultado (a memória melhora a resposta?)

O hit@k diz que a sessão certa voltou; não diz que a resposta melhorou. O
[`scripts/eval_answers.py`](scripts/eval_answers.py) mede a resposta em si, com e sem o hub, nas
mesmas perguntas, com um juiz que não sabe qual é qual:

```bash
python3 scripts/eval_answers.py --cases 30 --llm claude
```

Medido no corpus do autor (30 sessões pessoais, Claude respondendo e julgando, out/2026):

| | nota | certa | parcial | errada | não sabe |
|---|---|---|---|---|---|
| com o hub | 0,57 | 46,7% | 20,0% | 6,7% | 26,7% |
| sem | 0,07 | 0,0% | 13,3% | 0,0% | 86,7% |

Pareado: o hub respondeu melhor em 18 perguntas, pior em 1 e empatou em 11. Com 30 casos, as taxas
variam alguns pontos entre amostras; o que vale ler é a direção. Sessões que casam com a
`COMMIT_DENYLIST` nunca entram na amostra.

## Fatos e preferências (opcional, Fase 4)

Tudo acima funciona **sem nenhuma LLM** (a parte "semântica" usa o `gte-small` embarcado, não
um modelo de chat). Esta camada opcional é a única que usa LLM, e é **bring-your-own-LLM com
opções grátis**, então nunca força custo nem um provedor específico.

Quando ligada, um cron opcional destila cada sessão em fatos atômicos duráveis (preferências,
decisões, configs) com validade temporal, deduplicados por significado. O recall passa a
injetar os fatos relevantes (projeto atual + globais) no topo do digest.

1. Rode [`sql/05-facts.sql`](sql/05-facts.sql) (tabela de fatos, modelo de validade, RPC `match_facts`).
2. Escolha um provedor no `.env` via `FACTS_LLM`:
   - `llamacpp`: local, grátis, privado (precisa de um `llama-server` rodando; gramática JSON-schema, API compatível com OpenAI).
   - `ollama`: local, grátis, privado (precisa do Ollama rodando).
   - `gemini`: free tier do Google AI Studio (`GEMINI_API_KEY`).
   - `openai`: OpenAI ou qualquer endpoint compatível (Groq, OpenRouter, local).
   - `llmswitch`: um gateway local, só modelos locais e sem fallback
     ([detalhes](docs/extracao-via-llm-switch.md)).
   - `codex`, `claude`, `cursor`: a CLI já instalada e logada (usa o seu plano).
   - `auto`: tenta a `FACTS_CHAIN` em ordem (padrão `llamacpp,codex,claude,cursor`). Se o modelo
     local estiver fora do ar, trechos das suas sessões vão para o próximo; escolha um provedor
     local pelo nome para evitar isso.
   - `off` (default): desligado; o resto da ferramenta não muda.
3. Rode `python3 scripts/extract_facts.py` (coloque num cron pra processar novas sessões).

## Capacidades por projeto

Escolha quais MCPs, skills, hooks e plugins cada projeto recebe, combinando perfis prontos
(`base`, `web`, `mobile-core`, `database`...) e ajustes por item. Nada muda na sua config global:
cada projeto ganha um arquivo de `--settings` gerado. Medido neste repo com o Claude Code 2.1.352
(medianas de 3 rodadas, modo híbrido, o padrão):

| | tudo ligado | selecionado |
|---|---|---|
| MCPs / skills | 105 / 654 | 17 / 61 |
| Primeira requisição (interativo) | 232 KB | 166 KB |
| Tempo para iniciar (`claude -p`) | 6,7 s | 3,0 s |
| Memória da árvore de processos (`claude -p`) | 3,0 GiB | 0,35 GiB |

12 dos 17 MCPs restantes são conectores do claude.ai, que o modo híbrido mantém; o estrito os
remove. Por enquanto, só no Claude Code: Codex e Cursor ainda não têm adaptador.

```bash
amh capabilities publish            # dentro do projeto: inventário para o dashboard (sem segredos)
amh project set --profiles base,learning && amh project approve
amh launch claude                   # inicia com a seleção aprovada; --resume etc. passam intactos
amh project verify --bench          # sessão real (uma chamada curta ao modelo): desejado x observado
amh capabilities redundancy         # só leitura: quais skills e MCPs se sobrepõem
```

Ou marque na aba **Capacidades** do dashboard. Sem config aprovada = inicia como hoje; funciona
offline a partir de um cache verificado. Detalhes, matriz de compatibilidade e limites:
[docs/capabilities.md](docs/capabilities.md).

## Agent Console (opcional)

Um app desktop (Electron, em [`app/`](app)) que conduz Claude Code, Codex e Cursor pelo
[Agent Client Protocol](https://agentclientprotocol.com), com a memória compartilhada por trás:

![Agent Console: uma sessão do Claude Code delegou os testes ao Codex, que espera uma permissão](docs/demo/agent-console.jpg)

> _A interface real, com dados fictícios._

- **Todas as sessões numa janela,** inclusive as do Claude Code e do Codex abertas num terminal
  comum, e quais estão esperando uma permissão. As sessões abrem num modo que pergunta antes.
- **Delegação:** uma sessão passa uma tarefa para outro agente e é acordada com o resultado. No
  projeto, o agente só escreve nos caminhos que você listou; quem garante é o sandbox do macOS, não
  o prompt, e sem ele a tarefa não roda. O `install_mcp.py` permite delegar de um terminal também.
- **Continuar em outro lugar:** leve uma sessão para outro agente com um pacote de contexto, ou
  retome uma do histórico de qualquer máquina ou ferramenta. Uma tarefa pode ter sua própria worktree.
- **Pelo terminal:** o `amh app` lista as sessões, mostra o que cada uma fez e responde pedidos de
  permissão, útil por SSH.

```bash
cd app && npm install && npm start    # precisa de Node; rode install_mcp.py depois do build para delegar do terminal
```

Experimental e desenvolvido no macOS. A interface é em português.

## Dashboard (opcional)

Uma visão web da memória compartilhada, instalável como PWA: operação (passos do nightly,
captura por máquina, fila de extração, skills instaladas), fatos com confiança decaída, busca
de sessões, revisão do perfil com aprovar/rejeitar, consumo de tokens do recall, aprovação dos
itens sincronizados por máquina, promoção de procedimentos a skills e as capacidades de cada
projeto. O estado
local de cada máquina chega por uma linha em `ops_status` que o hook de captura envia (com
throttle). FastAPI, mesma origem, token bearer, publicado atrás de um Cloudflare Tunnel — veja
[`dashboard/README.md`](dashboard/README.md).

## Segurança

- Segredos só no `.env` e `~/.pgpass` (gitignored, chmod 600). Nunca commite.
- RLS ligado. A key pública (anon) não lê sem política. Os hooks usam a secret key.
- A secret key é poderosa. Trate como senha.

## Licença

[MIT](LICENSE)

## Star, compartilhe, contribua

Se isso te poupou de re-explicar seu projeto pro agente pela décima vez hoje, dá uma star no
repo. Ajuda de verdade outras pessoas a encontrarem.

Ideias, arestas, ou um adapter de captura pra sua ferramenta (Gemini CLI, Windsurf, Zed...)? Abra
uma issue ou um pull request — veja o [CONTRIBUTING.md](CONTRIBUTING.md) pro setup de dev e o guia
de adapters, e o [ROADMAP.md](ROADMAP.md) pro que está planejado (com algumas good first issues).
Se você construir algo em cima do agent-memory-hub, vou adorar ver.

## Feito por

Feito por **[buildcomcarlos.com](https://buildcomcarlos.com)**: artigos e ferramentas open
sobre agentes de IA, iOS e shipar software sozinho. Se esse projeto foi útil, o site é onde
ficam os deep dives e os próximos experimentos. Aparece lá.
