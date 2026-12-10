# Agent Capabilities — choose what each project gets

Pick, per project and per account, which MCP servers, skills, hooks and plugins an agent
starts with. Edit and approve in the dashboard (PWA) or the CLI; each machine applies the
approved revision the next time you run `amh launch claude` in that project. Decisions and
evidence: [ADR 0001](adr/0001-agent-capabilities.md).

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
```

No approved config for a project = the agent starts exactly as it does today.

## Model

| Concept | Where |
|---|---|
| capability id | `mcp:user:godot`, `mcp:plugin:firebase:firebase`, `mcp:claudeai:claude.ai Gmail`, `skill:user:handoff`, `skill:project:x`, `skill:synced:pdf`, `skill:plugin:<plugin>:<skill>`, `plugin:<id>@<market>`, `hook:optional:<name>`, `hook:global:<event>:<sha8>` |
| profile | `{description, include, exclude}` — fnmatch patterns over ids; 11 built in, yours in `cap-profile` |
| project doc | `cap-project` `<project>@<account>`: `draft`, `approved` (with `revision`), last 20 `revisions` |
| inventory | `cap-inventory` `<target>` (account level) and `<target>\|<project>` (repo skills, `.mcp.json`, local scope) |
| observed | `cap-observed` `<target>\|<project>`: what the last real session loaded |
| local only | `~/.config/amh/capabilities/{hooks.json, policy.json, local.json, local/, observed/, cache/, .digest-key}` |

Resolution order: mandatory (hub MCP) → blocked (`policy.json` patterns, items `rejected` for
this target in Sync) → global hooks always on → profiles → project enable/disable → local
override → run override (`amh resolve --enable/--disable`). Later layers never undo the first
three. Plugin skills/MCPs pull their plugin in; a plugin's skills come with it.

States: `enabled`, `linked`, `always-on`, `disabled`, `blocked`, `unavailable`, and
`inherit` (no config).

## Compatibility matrix

Classification is based on tests with the installed versions (Claude Code 2.1.341), not on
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
- Strict-mode `mcp.json` holds credentials copied from the local config, 0600 in a 0700 dir;
  the directory name depends on them only through an HMAC with a local random key.
- Hook commands come only from the machine's own `hooks.json`, never from synced data.
- A project config cannot enable a `blocked` item (policy or Sync rejection) or disable a
  mandatory one; every override layer is checked (tests s20, s21).
- Ids, patterns and profile names are validated (no path separators into file names, no
  shell metacharacters); remote URLs drop embedded credentials; generated paths are hashed.
- Dashboard: same bearer token as every other route; concurrent edits are rejected (409) by
  item hash; approval and rollback are two-step and recorded as revisions.
- `deniedMcpServers` is resource control, not a security boundary. Managed policies are never
  touched.

## Offline and rollback

- Start path: store with a 3 s limit (`AMH_CAPS_TIMEOUT`), else the verified local cache
  (reported as stale with its age), else passthrough. No LLM, no daemon, no gateway.
- Edits need the store; offline they fail with the reason instead of queueing silently.
- Rollback = `amh project rollback <rev>` or the dashboard: a new revision with the old config.
- Old generated directories are never removed by the hub, so sessions and saved command lines
  that point at them keep working.

## Integrating a launcher (tmux, wrappers, a workspace manager)

```bash
amh resolve --json          # project, account, target, config source, revision, every decision
                            # with reasons, effective sets, and the Claude --settings preview
```

Or call `amh launch claude [args…]`: it `exec`s `claude --settings <dir>/settings.json [args…]`
(strict: `--strict-mcp-config --mcp-config <dir>/mcp.json` too) and sets `AMH_CAPS_DIR` and
`AMH_CAPS_PROJECT` in the child environment. A saved command line (tmux resurrect) remains
valid because the directory is immutable.

## Benchmark (2026-12-10, Claude Code 2.1.341, `claude -p` + haiku, 3 runs, peak per session)

| Case | MCP | Skills | Child processes | Child RSS MiB (summed) | time to init s |
|---|---|---|---|---|---|
| baseline (no config) | 103 | 649 | 25 (25–30) | 2857 (2780–3054) | 8.1 (7.9–9.2) |
| learning profile [hybrid] | 1 | 41 | 2 (1–3) | 18 (18–23) | 3.2 |
| base + 1 skill [strict] | 1 | 21 | 1 (1–2) | 18 (18–29) | 3.2 |
| both at the same time | 1 / 1 | 41 / 21 | 1 / 4 | 20 / 22 | 3.4 |

Median (min–max). Summed RSS is not exclusive memory. These are short `-p` sessions sampled
every 0.25 s until exit (15+ samples each); long interactive sessions were not measured.
`claude` itself: ~250 MiB configured vs ~310 MiB baseline. Resolver + inventory: ~0.15 s for
~700 capabilities.

## Limitations

- Plugin skills only toggle with their plugin; global hooks never toggle per project.
- claude.ai connectors appear in the catalog after the first `amh project verify`.
- Plugins with nested skill folders show an incomplete component list (control still works).
- The dashboard on a server shows what machines published; it cannot inspect a machine.
- Codex and Cursor adapters: not implemented.
