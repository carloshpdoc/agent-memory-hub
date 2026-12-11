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
| profile | `{description, include, exclude}` — fnmatch patterns over ids; 11 built in, yours in `cap-profile` |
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

## Limitations

- Plugin skills only toggle with their plugin; global hooks never toggle per project.
- claude.ai connectors appear in the catalog after the first `amh project verify`.
- The dashboard does not see a machine's local `policy.json`; what it blocks is shown as active
  there and only blocked at launch on that machine.
- Codex and Cursor adapters: not implemented.
