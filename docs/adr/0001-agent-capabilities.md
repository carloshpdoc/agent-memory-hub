# ADR 0001 — Agent Capabilities: per-project MCP servers, skills, hooks and plugins

Status: accepted (MVP) · Date: 2026-12-10 · Validated against Claude Code 2.1.341, re-validated on 2.1.345

## Context

Approving a capability for a machine (config sync, `sql/11`) is not the same as wanting it in
every project on that machine. A measured session on the author's machine, with no
per-project control, starts **103–104 MCP servers, 71 plugins, 649 skills, 321 tools**, peaks at
**25–50 child processes and ~2.8–4.7 GiB of summed child RSS**, and takes 8–34 s to its `init`
event (the range is two days of the same machine).
A learning project needs one MCP server and its own repo skills.

The hub must stay a memory/context/configuration layer: not an agent runtime, not an
orchestrator, not a required MCP gateway, no required daemon.

## Decisions

### D1 — Reuse `config_items`; no new table, no migration

Project selections, profiles, machine inventories and verification results are
`config_items` of new kinds (`cap-project`, `cap-profile`, `cap-inventory`, `cap-observed`),
read and written through the existing store (Supabase and SQLite backends both work).
`config_items.kind` is free text and the sync installer only ever reads its own kinds
(`skill`, `mcp`, `plugin`, `guard`, `hook`, `permission`), so `cap-*` items are never installed
by it; the dashboard Sync tab filters them out. Consequence: nothing to apply to production
to ship this.

### D2 — Lifecycle states are explicit and "active" needs evidence

Discovered/installed (catalog) → approved (existing per-target sync approvals; `rejected`
blocks) → assigned (project selection) → effective decision per capability:
`enabled`, `linked` (comes with a plugin), `always-on` (global hook), `disabled`, `blocked`
(policy or rejected), `unavailable` (missing executable/credential). **Active** is only what a
real session reports in its `init` event (`amh project verify`), stored as `cap-observed` and
shown next to the desired state. Selected in the dashboard is never presented as active.

### D3 — Claude Code adapter: one generated `--settings` file (hybrid, default)

Measured on 2.1.341 (experiments E1–E14, see `docs/capabilities.md`):

| Need | Mechanism | Result |
|---|---|---|
| drop an MCP server (user, plugin, claude.ai connector) | `deniedMcpServers: [{serverName}]` in `--settings` | removed by exact name, others intact (E6, E11) |
| drop a plugin and everything it brings | `enabledPlugins: {"id": false}` in `--settings` | plugin and its skills gone (E3); also `@synced` plugins (E13) |
| drop a user/project/claude.ai-synced skill | `skillOverrides: {"name": "off"}` in `--settings` | gone from skills and slash commands (E12, E14) |
| optional hook for one project | `hooks` in `--settings` | additive: user hooks keep running (E8) |
| only selected MCP servers | `--strict-mcp-config --mcp-config` | only those load; plugins/skills kept; connectors gone (E2) |

Rejected: `permissions.deny: ["Skill(x)"]` (the skill stays listed — E4, not isolation);
`--disable-slash-commands` (removes every skill, even per-session plugins — E9);
`--setting-sources project,local` + re-injection (works — E10 — but renames user skills into a
plugin namespace and drops user settings; unnecessary once E12 existed); moving/linking skill
folders per launch (global, racy between sessions); instructions telling the model to ignore
skills (not isolation).

`deniedMcpServers` is used for resource control only, never as a security boundary, and names
are never altered to get around administrative rules.

### D4 — Global hooks are always on; optional hooks are hub-managed; security plugins protected

Claude Code has no per-hook switch; `disableAllHooks` would also kill the mandatory memory
capture/recall and guard hooks. So hooks already in the user's settings are `always-on` in
every project and shown as such. Project-optional hooks are defined per machine in
`~/.config/amh/capabilities/hooks.json` (never taken from synced data: a synced command would
be remote code) and injected additively through `--settings`. No hook dispatcher in the MVP:
the native additive merge already gives per-session selection without intercepting events.
Making an existing global hook optional means moving it out of the global settings — a
change to the user's environment that needs their approval. Plugins that ship security hooks
(`security-guidance`, `claude-security`, `hookify`) are protected: no project config or dashboard
edit can switch them off (they follow the user's global setting); only the machine's own
`policy.json` (`unprotect`) releases them. Plugin hooks are catalog items that follow their
plugin, so a hook is never shown as off while it runs.

### D5 — Project identity is not the absolute path

`AMH_PROJECT` > local map (`~/.config/amh/capabilities/local.json`) > normalized git remote
(`host/owner/repo`, credentials in the URL dropped) > `local/<dir>-<sha8(realpath)>`. Every
clone and git worktree of a repo, on any machine, is the same project (validated: a temporary
clone resolved to the same id). Configuration is per project **and** per account
(`<project>@<account>`); `CLAUDE_CONFIG_DIR=~/.claude` is its own account, not the default.

### D6 — Local-first, deterministic, no network or LLM on the start path (amended after review)

The resolver is pure and deterministic (same inputs, same bytes). `amh launch` asks the store
with a hard time limit (`AMH_CAPS_TIMEOUT`, 3 s) and otherwise uses the local cache of the last
approved revision, reported as stale. Cache entries carry an HMAC (local key) of content and
name, so hand edits, half writes and copies from another project/account are refused; entries
older than a maximum age are not used; revocations and deletions leave a marker so an offline
start does not resurrect them. No approved config = the agent starts exactly as today; nothing
unknown is ever switched on because the server is unreachable. If an approved config cannot be
applied (unreadable `~/.claude.json`, corrupt key) the launch starts nothing and says how to
start without it. Only the project document is fetched when there is no config (~0.34 s against
Supabase); with one, profiles and Sync rejections (a light query, no file contents) are fetched
in parallel. Edits need the store, are conditional on the hash that was read, and fail loudly
offline.

### D7 — Generated files are immutable and content-addressed (amended after review)

`~/.config/amh/generated/<account>/<project>/<hash>/{settings.json, mcp.json, manifest.json}`
(dirs 0700, files 0600). A running session keeps its directory; a new config gets a new one;
nothing is overwritten, renamed or deleted by the hub (so a command line saved by tmux
resurrect stays valid — validated on an isolated tmux server). Writes are atomic (temp dir +
rename) and read back. A directory is reused only if every file matches what would be generated
now; one altered after generation is left untouched (a session may be using it) and a fresh
directory is written next to it. The manifest never holds a credential. In strict mode
`mcp.json` carries credentials copied from the local **user/local-scope** config (same exposure
as `~/.claude.json`); a repository's `.mcp.json` servers are never copied there, because via
`--mcp-config` they would run without Claude Code's trust prompt. In strict mode the whole
directory name is an HMAC with a random local key, so the name (visible in `ps` and resurrect
files) does not allow guessing a weak secret. Hybrid mode writes no credential at all.

### D8 — `amh launch` resolves and delegates; nothing else

It resolves, generates, prints one status line and `exec`s the original binary with
structured argv (no shell, no `eval`), user arguments (`--resume`, `--continue`, `-r`,
`--model`, `--permission-mode`, …) passed through after its own flags; passing
`--settings`/`--mcp-config` by hand is refused for clarity. No process stays behind.
`amh resolve --json` is the stable interface for wrappers, tmux and a future workspace
manager.

## Consequences

- Plugin skills cannot be switched off one by one (only with the plugin); the UI says so.
- claude.ai connectors are learned from the first verified session, not statically.
- The dashboard edits drafts and records approvals; machines apply them on their next launch.
- Codex and Cursor adapters are not implemented yet (see the compatibility matrix).
