# Agent Capabilities — choose what each project gets

Pick, per project and per account, which MCP servers, skills, hooks and plugins an agent
starts with. Edit and approve in the dashboard (PWA) or the CLI; each machine applies the
approved revision the next time an agent starts in that project. Decisions and evidence:
[ADR 0001](adr/0001-agent-capabilities.md).

## Quick start

```bash
cd ~/Development/my-project
amh capabilities publish        # this machine/account's inventory -> store (names only, no secrets)
```

Then in the dashboard, **Capacidades** tab: pick the project, tick profiles (`base`,
`learning`, …) or individual MCPs/skills/hooks/plugins, **Salvar rascunho**, **Aprovar…**
(shows the diff, then **Confirmar**). Or from the CLI:

```bash
amh project set --profiles base,learning           # draft
amh project enable --skill handoff --mcp supabase  # draft (ambiguous names need the id)
amh project diff && amh project approve            # explicit approval = new revision
amh resolve                                        # effective config + the reason for each decision
amh launch claude                                  # start with it (--resume, --model… pass through)
amh project verify --bench                         # real lab session: desired x observed + processes
amh project rollback 1                             # back to revision 1 (as a new revision)
amh project revoke                                 # back to "start as today" (as a new revision)
```

No approved config for a project = the agent starts exactly as it does today.

## Screenshots (synthetic demo data)

| Overview: desired vs observed | Skills: per-item, with the reason |
|---|---|
| ![overview](demo/capabilities-overview.jpg) | ![skills](demo/capabilities-skills.jpg) |
| **Plugins: protected security plugin** | **Effective configuration and generated `--settings`** |
| ![plugins](demo/capabilities-plugins.jpg) | ![effective](demo/capabilities-effective.jpg) |

## Model

| Concept | Where |
|---|---|
| capability id | `mcp:user:godot`, `mcp:local:x`, `mcp:project:x` (repo `.mcp.json`), `mcp:plugin:firebase:firebase`, `mcp:claudeai:claude.ai Gmail`, `skill:user:handoff`, `skill:project:x`, `skill:synced:pdf`, `skill:plugin:<plugin>:<skill>`, `plugin:<id>@<market>`, `hook:optional:<name>`, `hook:plugin:<id>`, `hook:global:<event>:<sha8>` |
| profile | `{description, include, exclude}` — fnmatch patterns over ids; 25 built in (below), yours in `cap-profile` |
| project doc | `cap-project` `<project>@<account>`: `draft`, `approved` (with `revision`), last 20 `revisions` |
| inventory | `cap-inventory` `<target>` (account level) and `<target>\|<project>` (repo skills, `.mcp.json`, local scope) |
| observed | `cap-observed` `<target>\|<project>`: what the last real session loaded, and for which revision |
| local only | `~/.config/amh/capabilities/{hooks.json, policy.json, local.json, local/, observed/, cache/, .digest-key}` |

Resolution order: protected security plugins and mandatory items → blocked (`policy.json`
patterns, items `rejected` for this target in Sync) → global hooks always on → profiles →
project enable/disable → local override → run override (`amh resolve --enable/--disable`).
Later layers never undo the first three. A plugin skill/MCP pulls its plugin in; a plugin's
skills and hooks come with it; a component installed by two owners (user plugin and the same
plugin synced from claude.ai) runs if either owner is on. A repository's own `.mcp.json`
servers are never picked by a profile or wildcard — only by their exact id — and never become
mandatory.

States: `enabled`, `linked`, `always-on`, `disabled`, `blocked`, `unavailable`, and
`inherit` (no config).

## Plugin skill discovery

Claude Code registers a plugin's skills from the conventional `skills/<x>/SKILL.md` **plus**
every path listed under `skills` in the plugin's `plugin.json` and in its entry in the
marketplace's `marketplace.json` (a path is a skill if it holds a `SKILL.md`, else a folder of
skills; `./` is a skill at the plugin root). The registered name is `<manifest name>:<folder>`
and a plugin MCP is `plugin:<manifest name>:<server>` — the manifest `name`, which is not always
the install id (`qdrant-skills` registers as `qdrant:`, `youdotcom-agent-skills` as `you:`).
Ids keep the install-id name, so saved configs stay valid; only `name` follows the manifest
(this is what `deniedMcpServers` and the observed comparison match on).

A `SKILL.md` on disk that no rule registers is **discovered, not registered**: it is counted per
plugin (`components.skill_md_unregistered`) and never becomes an item. Vocabulary used in the
CLI and the PWA: installed → discovered → registered → selected → resolved → observed.

Measured on 2026-12-17 (personal account; work in parentheses), against this session's own skill
list: registered skills 537 → 635 (497 → 596); `gamedev` 0 → 67 (marketplace.json),
`skills-for-real-engineers` 0 → 25 (plugin.json; 14 of them `disable-model-invocation`, which
keep the slash command and drop the description from the model's context), `humanizer` 0 → 1;
`figma`, `qdrant` and `huggingface-skills` were already right (19, 20 and 10 extra `SKILL.md`
files are not registered); 81 (82) names corrected to the manifest name, 4 (5) of them plugin MCPs
whose `deniedMcpServers` entry did not match before.

## Built-in profiles

The 11 original profiles are unchanged (pinned by hash in the tests). Added on 2026-12-17, each
checked against the real inventories of both accounts:

| profile | selects | left out, and why |
|---|---|---|
| `engineering-core` | `superpowers@claude-plugins-official`, Context7 plugin + MCP, your process skills (`verifica-nao-infere`, `peca-pequena`, `stacked-pr`, `handoff`, `continuar`) | `engineering@synced` and `skills-for-real-engineers`: they repeat debug, TDD and code review |
| `documentation` | synced `docx`/`pdf`/`pptx`/`xlsx`/`docs`, `claude-md-management`, `humanizer-blader`, `knowledge` | |
| `automation` | `claude-code-setup`, `session-report`, `computer-use`, `browser-mcp` | |
| `mobile-testing` | `memorydetective` plugin + MCP, `xcode-build-suite`, `video-review` MCP, `video-evidencia` | |
| `ai-research` | `huggingface-skills` plugin + MCP | Qdrant and SageMaker moved to their own profiles |
| `vector-search` | `qdrant-skills` | |
| `ml-cloud` | `sagemaker-ai` plugin + its `aws-mcp` | |
| `ai-agents` | `orchestration`, `parceiro`, `local-fast`, `local-smart`, `codex` | AWS Agents (enable per project); `agents` is a voice-agent skill, not about agents in general |
| `security` | `research` MCP (protected security plugins are always on) | |
| `reverse-engineering` | `reverse-engineering` plugin, `research` MCP | |
| `observability` | `engineering` MCPs `datadog`, `pagerduty`; `rollout-health` | the `engineering` plugin comes along with its 10 skills |
| `data-engineering` | `data-engineering` (Airflow, dbt), `bigquery` MCP | AWS Data Analytics and Snowflake: vendor-specific, enable per project |
| `product` | `product-management` MCPs `linear`, `notion`, `amplitude` | the plugin (8 skills) comes along; only one of its two installs |
| `research` | `research` MCP, `youdotcom-agent-skills` + `you-research` MCP, synced `deep-research` | |

Not created: `backend` (Firebase, Auth0 and AWS Serverless are independent vendors — enable the
one a project uses), and `testing`, `mobile-android`, `desktop`, `accessibility`, `performance`,
`cryptography`, `networking`, `firmware`, `devops` (no component of their own installed, or only
repeats of other profiles). A profile missing on one account only warns there; a saved config
that names a removed profile warns `perfil desconhecido` and loses that profile's items.

Resolved sizes (desired config, computed; personal account): full 112 MCP / 635 skills / 68
plugins; `base` 1 / 9 / 3; `base+engineering-core` 2 / 30 / 5; `base+mobile-core+mobile-testing+engineering-core`
4 / 67 / 9; `base+security+reverse-engineering` 2 / 10 / 4; `base+ai-research+ai-agents+research` 4 / 40 / 6.

## Redundancy diagnosis (read only)

`amh capabilities redundancy [--json]` and the PWA overview list, never change:
**proven** duplication (same plugin from two marketplaces; the same MCP endpoint — hash of url or
command+args — under two ids; byte-identical `SKILL.md`), **possible** overlap (same server or
skill name with different content; a skill named like a built-in one — CLI only, it needs the
version's built-in list) and **name collisions** (different ids, same name; never deduplicated).
Each member shows id, source, owner plugin, version, account and effective state. The catalog
stores only the hashes, never the endpoint. Measured 2026-12-17: personal 12 proven, 21 possible;
work 4 proven, 15 possible.

## What the PWA overview shows

Four layers side by side, each number tagged with where it comes from: **available** (measured
from disk), **selection** (profiles, overrides, shared components, plugin dependencies —
computed), **resolved** (computed by the resolver, with the reduction against the full
environment) and **observed** (measured by `amh project verify`, or "não verificado"). The skill
description figure is an *estimate of skill-description tokens* (characters of the descriptions
the model may invoke ÷ 4): an upper bound, not the model prefix — this session's own skill list
showed most skills by name only, without description, so Claude Code trims them past its budget.
Agents counted are plugin agents only; built-in types and `~/.claude/agents` are not inventoried.

Screenshots (real plugin inventory of one personal machine, scratch database, draft project; no
secrets — 2026-12-17):

| Layers, with provenance tags | Selection, dependencies, observed, protected |
|---|---|
| ![layers](demo/capabilities-layers.jpg) | ![selection](demo/capabilities-selection.jpg) |
| **Redundancy diagnosis (read-only)** | **Plugin skills found through `marketplace.json`** |
| ![redundancy](demo/capabilities-redundancy.jpg) | ![manifest skills](demo/capabilities-manifest-skills.jpg) |

## Free verification: `verify --init-only` rejected (measured)

Question: can `verify` stop at the stream's `init` event and spend no inference? Experiment
(2026-12-17, Claude Code 2.1.351): a local fake gateway as `ANTHROPIC_BASE_URL` recording every
request and answering 400, plus a CONNECT proxy as `HTTPS_PROXY` recording hostnames only; empty
scratch directory; no OpenRouter, nothing reached a provider.

- Full run: init at 6.30 s, first `POST /v1/messages` at 6.31 s; nothing reached the gateway
  before init.
- Kill at init (SIGTERM to the process group the moment `init` is read), 3 runs: every run still
  received `POST /v1/messages` 20–70 ms after the kill — the request is already leaving when init
  is printed. **Stopping at init does not avoid inference**, so `--init-only` was not added and
  `verify` is unchanged.
- Before init the process also opened ~10 TLS tunnels straight to `api.anthropic.com` (paths not
  visible through CONNECT; inference went to the gateway, so these are not the session's model call).
- The session's own `init` at full environment: 105 MCP servers, 73–74 plugins, 652 skills, 47
  agents, 360–373 tools.

A free alternative would be running the verify session against such a local gateway (init is
emitted with the full counts; the model call fails locally). Not implemented: a custom base URL
may change what Claude Code exposes (e.g. tool search), so its tool count would need its own
validation first.

## Hooks: what can and cannot be turned off

| Kind | Example | Per-project? | Shown as |
|---|---|---|---|
| global hooks (your `settings.json`) | memory capture/recall, security guard, notifications | **No** — Claude Code has no per-hook switch; `disableAllHooks` would also kill the mandatory ones, so the hub never writes it | `always-on` |
| managed (organization) hooks/settings | corporate policies | **No** — managed settings take precedence over `--settings` | not touched |
| hooks of a plugin | `hookify`, `security-guidance` | with the plugin only | `linked` (plugin on) / `disabled` (plugin off: they do not run) |
| protected security plugins | `security-guidance`, `claude-security`, `hookify` | **No** from any project config or the dashboard; they follow your global setting. Only `policy.json` `{"unprotect": [...]}` on the machine releases them | `enabled`/`disabled` with "protegido" |
| optional hooks (hub-managed) | a lint hook for Swift projects | **Yes** — defined in the machine's `hooks.json`, injected only where selected (additive) | `enabled` / `disabled` (not injected = not running) |

Tested: no project configuration can produce a generated `settings.json` that removes a hook
or sets `disableAllHooks`/`allowManagedHooksOnly` (test
`test_generated_settings_never_switch_hooks_off_or_touch_managed_keys`). `amh project verify`
counts hooks that ran per event and whether they failed; the session stream does not say which
command ran, so hooks are reported but not part of the "matches desired" verdict.

## Using it as plain `claude`

Recommended change to the shell's `claude()` function (validated in an isolated `zsh -f` with
a fake binary; nothing applied to a real `.zshrc` by the hub):

```zsh
_amh_claude() {
  local cli="${AMH_REPO:-$HOME/Development/agent-memory-hub}/scripts/capabilities/cli.py"
  if [[ "${AMH_LAUNCH:-1}" != 0 && -f "$cli" ]]; then
    python3 "$cli" launch claude "$@"
  else
    command claude "$@"
  fi
}
# inside claude(): call `_amh_claude "$@"` where it called `command claude "$@"`; when switching to
# the default account, `( unset CLAUDE_CONFIG_DIR; _amh_claude "$@" )` — an explicit
# CLAUDE_CONFIG_DIR=~/.claude is NOT the default account.
```

Every start prints which account it is using first — `amh [conta padrão: ~/.claude] …` or
`amh [conta work: ~/.claude-work] …` — then the project, revision and mode.

Behaviour (each case checked): approved config applied; `--resume <id>` of a session that lives
in the other account switches account and applies that account's config; `--resume`,
`--continue`, `--model`… preserved; `claude mcp …`/`--version`/`--help` go straight to the
binary; `AMH_LAUNCH=0 claude` and `command claude` skip it; no recursion (`exec` only ever
resolves an executable; a wrapper loop is stopped by `AMH_LAUNCH_DEPTH`). If the approved
selection cannot be applied (unreadable config, corrupt key), nothing starts and the message
says how to start without it — it never silently starts with everything on.

Cost per start (median of 7): direct binary 10 ms; local SQLite store 93 ms; offline (cache)
77 ms; Supabase, project without config 341 ms. Supabase with an approved config was not
measured (it would need writes to production); from the measured parts it is estimated at
~600 ms.

## tmux and tmux-assistant-resurrect

Validated on an isolated tmux server (`tmux -L`, own resurrect directories; the main server was
not touched): a session started with `amh launch claude`, one real message, `save`, normal
`/exit`, then `restore`. The plugin saves the process's own arguments, so the restored command
was `command claude --strict-mcp-config --mcp-config <same dir> --settings <same dir> --model …
--resume <id>` — the selection survives even though `command claude` skips the shell function.
The restored session had 1 child process (the hub's MCP server) versus 25–30 without a config,
its generated directory was intact, and the conversation came back. Manual resume by id kept
the same directory. A work-account session got the work directory and
`CLAUDE_CONFIG_DIR=~/.claude-work` in its environment; its full save/restore cycle was not run
because that directory was not trusted in the work account and accepting the trust dialog
would change that account's real settings.

## Offline behaviour

| Situation | What happens |
|---|---|
| store slow (> `AMH_CAPS_TIMEOUT`, 3 s) or down | everything from the local cache, marked stale with its age; the late network thread cannot reopen the store |
| no config ever fetched and store down | passthrough (starts as today), with the reason |
| cache edited by hand / half-written | refused: each entry carries an HMAC (local random key) of its content and name |
| cache copied from another project or account | refused (name and kind are part of the HMAC and checked) |
| cache older than `AMH_CAPS_CACHE_MAX_AGE_H` (720 h) | not used |
| config revoked (`amh project revoke`) or deleted in the store | a revocation marker is cached; an offline start afterwards does not bring it back |
| store returns a document that does not validate | error, not "offline" |
| Sync rejections unreachable | last cached set, with a warning; never cached → loud warning that rejected items are not blocked in this run |
| failure in the middle of a cache write | temp file + rename + read-back: the previous entry stays (tested) |
| two sessions at once | content-addressed directories: same config = same directory, reused only if every file matches what would be generated now |
| two editors at once (CLI, dashboard tabs, machines) | conditional update on the hash that was read: the second save gets "mudou enquanto você salvava" |

Limits: the HMAC protects against everything except a process that can read the local key
(the same user); edits need the store; a machine that never fetched a config cannot apply it.

## Compatibility matrix

Classification is based on tests with the installed versions (Claude Code 2.1.341, re-validated on
2.1.345 on 2026-12-11: experiments E2, E3, E5, E6, E8, E11, E12 and E15 behave the same and the 20
built-in skills are identical; `config` and `migrate-installer` are no longer subcommands), not on
what the hub can express.

| Capability | Claude Code | Codex CLI | Cursor |
|---|---|---|---|
| MCP selection | **Natively supported** — `deniedMcpServers` (hybrid) / `--strict-mcp-config` (strict); validated E2, E6, E11 + verify | Supported through adapter (documented `mcp_servers.<id>.enabled = false`, `-c` overrides in the installed CLI) — **adapter pending** | To validate (official docs URLs redirect elsewhere as of 2026-12-09) |
| User (global) skill selection | **Natively supported** — `skillOverrides: off`; validated E12 | Supported through adapter (documented `[[skills.config]] enabled = false`) — **pending** | To validate |
| Project skill selection | **Natively supported** — same mechanism; enabling validated end to end, disabling not separately validated | Documented (`.agents/skills`) — pending | To validate |
| claude.ai-synced skills | **Natively supported** — `skillOverrides` by full name; validated E14 | n/a | n/a |
| Plugin skill selection | **Supported with limitations** — only with the whole plugin (`enabledPlugins`) | n/a | To validate |
| Optional hook selection | **Supported through adapter** — additive `--settings` hooks; validated E8. Global hooks: **unsupported** per hook | To validate | To validate |
| Plugin selection | **Natively supported** — `enabledPlugins`; validated E3, E13 (incl. `@synced`) | To validate | To validate |
| Subagent selection | **Supported with limitations** — with their plugin (observed 49 → 9 agents); user agents not controlled | n/a | n/a |
| LSP selection | **Experimental** — with their plugin; not measured | n/a | n/a |

## Security

- Inventories, manifests, dry-runs and the dashboard carry **key names only** (tested: a
  marker credential in a fixture never reaches inventory, settings, manifest or API output).
- Strict-mode `mcp.json` holds credentials copied from the local **user/local-scope** config,
  0600 in 0700 directories (every level); servers from a repository's `.mcp.json` are never
  copied there (they would run without Claude Code's trust prompt). The directory name is an
  HMAC with a local random key, so it cannot be used to guess a weak secret.
- A generated directory is reused only if every file matches what would be generated now (a
  manifest edited together with the files does not fool it); an altered one is left untouched
  for inspection and a fresh one is written next to it.
- Hook commands come only from the machine's own `hooks.json`, never from synced data.
- A project config cannot enable a `blocked` item (policy or Sync rejection), cannot disable a
  mandatory or protected one, and a blocked plugin skill switches its plugin off rather than
  being shown as blocked while it runs.
- Ids, patterns and profile names are validated (no path separators into file names, no shell
  metacharacters); remote URLs drop embedded credentials; account names never collide.
- Dashboard: same bearer token as every other route; synchronous routes (no event-loop stall);
  private cache directory; concurrent edits rejected (409) by the item hash; approval and
  rollback are two-step and recorded as revisions. RLS on `config_items` is unchanged (no
  policies: only the service key the dashboard holds server-side can read or write).
- `deniedMcpServers` is resource control, not a security boundary. Managed policies are never
  touched.

## Benchmark (2026-12-10, Claude Code 2.1.341, `claude -p` + haiku, 3 runs, peak per session)

| Case | MCP | Skills | Child processes | Child RSS MiB (summed) | time to init s |
|---|---|---|---|---|---|
| baseline (no config) | 104 | 649 | 48 (46–50) | 4680 (4675–4697) | 33.6 (33.5–33.6) |
| learning profile [hybrid] | 1 | 50 | 5 (4–10) | 127 (112–144) | 3.6 |
| base + 1 skill [strict] | 1 | 30 | 8 (5–11) | 117 (111–124) | 3.5 |
| both at the same time | 1 / 1 | 50 / 30 | 6 / 6 | 146 / 148 | 3.7 |

Median (min–max), every run `success`, at least 19 samples per session. Most of what remains in
the configured cases is the hooks of the protected security plugins (`security-guidance`
starts its agent-SDK checks: ~127 MiB of short-lived processes at peak); the hub's MCP server is
~18 MiB. Releasing those plugins in `policy.json` brings a configured session to 1–2 children
/ ~18 MiB (measured before the protection was added). The baseline drifts with the machine: the
same measurement one day earlier gave 25 children, ~2.9 GiB and 8 s; compare cases measured on
the same day. Summed RSS is not exclusive memory; processes that detach from the tree are not
counted; these are short `-p` sessions sampled every 0.25 s until exit; long interactive sessions
were not measured. `claude` itself: ~273 MiB configured vs ~311 MiB baseline. Resolver +
inventory: ~0.15 s for ~700 capabilities.

## Pilot (2026-12-17, Claude Code 2.1.352, one project, personal account)

Profiles `base` + `engineering-core` + `database` + `learning`, hybrid, approved as rev 1; rev 2
added one skill by override and turned off one unused plugin MCP. Measured with a fake
Anthropic-compatible gateway that answers a valid `ok` stream (no inference reaches a provider),
the same synthetic prompt, the parent session's `CLAUDE_CODE_*`/`AMH_*` variables removed, 3
interleaved runs per case. Medians:

| | A: no selection | B: hybrid | C: strict (same selection) |
|---|---|---|---|
| MCP servers / plugins / skills at init (`-p`) | 105 / 74 / 654 | 17 / 14 / 61 | 2 / 14 / 61 |
| First request, `-p` | 185 KB | 151 KB (−18%) | 129 KB (−30%) |
| First request, interactive | 232 KB | 166 KB (−28%) | 183 KB (−21%) |
| Skills list in the request (`-p`) | 92 KB | 61 KB | 47 KB |
| Time to init (`-p`) | 6.7 s | 3.0 s | 1.0 s |
| CPU of the process tree (`-p`) | 21.4 s | 1.4 s | 1.1 s |
| Peak summed RSS (`-p`) | 3.0 GiB | 0.35 GiB | 0.40 GiB |

Token counts with a local model's tokenizer (not Claude's; relative only): 44.3k / 34.4k / 29.2k.

- **Hybrid vs strict.** Hybrid denies unselected servers but keeps the claude.ai connectors (12 of
  the 17 servers above; their tools stay deferred behind tool search). Strict loads only the
  selected user/local-scope servers: plugin MCP servers and connectors never start, even when the
  resolver selected them (`amh launch` warns about each one). That is the gap between what the
  resolver selects and what a strict session shows.
- **Artifact.** In interactive sessions without the artifacts MCP server, Claude Code adds a
  built-in `Artifact` tool of ~38 KB. That is why interactive strict is larger than interactive
  hybrid. Prefer hybrid by default; strict where isolation matters more than size.
- **Tool search.** A request with all tools inlined (388 tools, ~880 KB) appears only after the
  gateway answers 400: Claude Code drops beta headers step by step, then sends every tool without
  tool search, then repeats on a fallback model. With a valid response there is one request with
  tool search. Through `claude-switch`, Claude Code still uses tool search with local and
  OpenRouter model ids, and an isolated LLM Switch instance (own `--dir`/`--porta`, fake
  upstreams) forwards `/messages`, tools, `defer_loading` and the beta header unchanged (the
  OpenRouter route adds only its `provider` field).
- **Launchers validated.** Native `claude` (rev line + init counts), `claude-switch` with a local
  model (real local inference, end to end), `claude-switch` with an OpenRouter model id against an
  isolated test destination (no OpenRouter call). Codex and Hermes: see Limitations.
- **Limits of the synthetic tests.** One short prompt, no tool calls, no long sessions, no cache
  behaviour measured; the fake gateway reports zero usage, so token and cost figures are
  estimates; bytes are measured, tokens only with a non-Claude tokenizer; one machine, one day.

Decisions kept as the project's final configuration (rev 2, hybrid):

- `token-efficiency` enabled by project override (profiles unchanged).
- The MongoDB plugin MCP disabled by project override: the project does not use MongoDB; this also
  drops the plugin's skills. The `database` profile is unchanged.
- Both Supabase servers kept: the user-scope one (one project, authenticated, the one in use) and
  the plugin one (whole account, not authenticated). The plugin one cannot be turned off alone
  (see Backlog).
- The tmux status sidebar plugin and the Codex plugin stay off in this project, by choice; the
  Codex CLI itself is unaffected. Memory, security hooks, project skills and Context7 stay on.
- Validated after rev 2 with the fake gateway (native and `claude-switch`): rev line, skill
  present, no MongoDB skills, protected plugins loaded, global hooks ran, 14 tools sent (2 MCP),
  first request 146 KB native / 121 KB through `claude-switch`.

## Limitations

- Plugin skills only toggle with their plugin; global hooks never toggle per project.
- claude.ai connectors appear in the catalog after the first `amh project verify`.
- The dashboard does not see a machine's local `policy.json`; what it blocks is shown as active
  there and only blocked at launch on that machine.
- Codex and Cursor adapters: not implemented.
- Launchers: `claude-switch` (LLM Switch) ends in `amh launch claude`, so the approved selection
  applies with local and OpenRouter models (validated end to end 2026-12-17). `codex-switch`,
  `hermes-switch`, native Codex and Hermes start their own binaries directly: nothing is selected
  there until an adapter exists. Hermes is not in the matrix yet.
- A plugin whose `plugin.json` gives `mcpServers` as a file path (not an object) has its MCP server
  missing from the catalog: it starts whenever the plugin is on (hybrid) and cannot be turned off
  by its own override, only with the whole plugin.
- Hooks of unselected plugins stop in that project (e.g. a tmux status sidebar implemented as a
  plugin): enable the plugin by override where it is needed.
- Sessions started by the agent console app go through its ACP adapter, not `amh launch`, so
  they run with the full environment.
- Inventories published before 2026-12-17 lack the corrected names and counts: run
  `amh capabilities publish` again on each machine/account (the PWA flags it).
- Per-tool selection inside one MCP (e.g. only the crypto tools of `research`) is not possible.

## Backlog (documented, not implemented)

- **Bug — inventory discovery of plugin MCP servers declared by file reference.** When a plugin's
  `plugin.json` sets `mcpServers` to a path (e.g. `"./agents/claude/.mcp.json"`) instead of an
  object, the catalog finds no server, so the MCP is invisible to profiles, overrides and the
  PWA, and it starts whenever the plugin is on. Regression case: the Supabase plugin (0.1.17),
  whose server (whole-account scope) can today only be turned off with the plugin and its skills.
  Goal: list every plugin MCP and control each one individually while keeping the plugin's
  skills.
- **Strict mode keeps no plugin MCP servers.** `--strict-mcp-config` ignores every source except
  the generated `mcp.json`, and the adapter writes only user/local-scope servers there, so
  selected plugin servers (and claude.ai connectors) do not start; `amh launch` only warns.
  To evaluate: a strict mode that loads exactly the selected servers whatever their origin,
  without copying repository `.mcp.json` servers past the trust prompt or weakening other checks.
- **Roadmap:** capabilities adapter for Codex; capabilities adapter for Hermes; capabilities
  management for sessions started by the agent console app over ACP.

## Rollback

Each part is its own commit and can be reverted alone with `git revert <sha>`: catalog
discovery, profiles, redundancy, PWA layers, docs. No project config is migrated or rewritten by
any of them; reverting the profiles commit leaves saved configs that name a new profile with a
`perfil desconhecido` warning (they lose those items, nothing else). Republishing the inventory
after a revert restores the previous names.
