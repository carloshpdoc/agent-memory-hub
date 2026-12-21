# agent-memory-hub

[![CI](https://github.com/carloshpdoc/agent-memory-hub/actions/workflows/ci.yml/badge.svg)](https://github.com/carloshpdoc/agent-memory-hub/actions/workflows/ci.yml)

> 🇧🇷 Leia em [Português](README.pt-br.md).

![agent-memory-hub](docs/banner.png)

Persistent, **shared memory for AI coding agents** (Claude Code, Codex, Cursor, and any
MCP/REST-capable tool), backed by **your own Supabase**. Every session is auto-saved to a Postgres table and
recalled at the start of the next one, across **sessions, tool instances, and machines**.

One stance sets it apart: **memory you can trust, explain, and own**. Not a black box.

- **Explainable.** Recall shows each item's provenance (a fact's confidence and age, a session's
  `session_id`), and a fact's confidence **decays with age**, so stale memory fades on its own.
- **Human-gated.** The cross-project developer profile and its rules are **proposed**, never
  applied on their own. You approve or reject; nothing silently rewrites how your agent works.
- **Yours.** Plain Postgres on your own Supabase. `pg_dump` anytime. No SaaS in the middle, no lock-in.

## Why

Claude Code starts every session from zero. Tools like claude-mem or mem0 solve this, but either
store locally (no cross-machine) or run through a hosted service, and most auto-apply whatever they
extract. `agent-memory-hub` is the self-owned, auditable take: a Supabase table you own, optional
layers you switch on as you need them (semantic search, facts, a cross-project developer profile,
backups), and a human in the loop wherever memory changes how the agent behaves.

- **Cross-session / instance / machine:** any setup pointing at the same Supabase shares everything.
- **Distilled, not dumped:** recall injects compact, ranked, explainable context, not raw transcripts.
- **Self-improving, on your terms:** it learns how you work across projects and proposes rules; you decide.

## vs. `CLAUDE.md` / `AGENTS.md`

They don't compete: `CLAUDE.md` (and Cursor's `AGENTS.md`) are **static instructions you
write by hand**; `agent-memory-hub` is **dynamic memory captured automatically**. One answers
*"how I want you to work"* (conventions, canonical commands, rules); the other answers *"what we
already did, decided, and broke before"* — episodic context that doesn't fit a hand-kept file
because it changes every session.

| | `CLAUDE.md` / `AGENTS.md` | `agent-memory-hub` |
|---|---|---|
| **Nature** | Static instructions, written by hand | Dynamic memory, captured automatically |
| **Source** | You type and maintain it | Generated from your real session history |
| **Kind of knowledge** | Rules ("always do it this way") | Episodic ("what happened / was decided / was fixed") |
| **Cross-session** | Reloads the same text every time | Recalls *specific* past sessions, on demand |
| **Cross-machine** | Only if you version the file | Automatic (shared Supabase) |
| **Evolves itself?** | No | Yes — captures, and proposes rules (you gate them) |
| **Upkeep** | You maintain it manually | Maintains itself |

**Where each wins.** `CLAUDE.md` is deterministic and versioned: a hand-written rule always
loads, identically, in every PR — right for commit conventions, build commands, module rules,
and anything that *must* be fixed. Memory is ranked and probabilistic, and shines where a static
file structurally can't: remembering automatically, across every session/machine/tool, auditably
and self-owned — so you stop re-explaining the project every session.

**They connect.** The two aren't rivals — the hub *feeds* `CLAUDE.md`. Its cross-project profile
watches your patterns, **proposes rules**, you approve, and they land in a `profile-rules.md`
your `CLAUDE.md` imports (`@~/.claude/profile-rules.md`). That's the loop that turns episodic
history into the static rules a `CLAUDE.md` holds — closing the gap between *what happened* and
*how to always work*. Use both: rules for what must be guaranteed, memory for everything you'd
otherwise forget.

## Features

- **Auto-capture** of every session, with a per-turn checkpoint that survives crashes. Open a
  session with `AMH_NO_CAPTURE=1` to keep it out of the memory.
- **Secrets never persist:** always-on redaction at capture masks private-key blocks, cloud/API
  tokens and `NAME=value` credentials before anything reaches the database, and anything you wrap
  in `<private>...</private>` in the conversation is never stored at all.
- **Recall** at session start: a clean one-line summary per relevant session, plus the durable
  **facts** for the current project. Each item carries its **provenance** (facts: confidence and
  since-when; sessions: the `session_id`) so recall is explainable. Fact confidence **decays with
  age** (per-kind half-life), so stale facts fade from recall without being deleted.
- **Recall on a token budget:** the injected context has a hard cap (`RECALL_MAX_TOKENS`,
  default 1500). Over budget it degrades gracefully — compact index first (full detail one MCP
  `get_session` away), then lowest-priority items drop. Every injection is logged to
  `hooks/recall.log` (what went in, estimated cost, what was cut) — no blackbox memory, no
  burned token budgets.
- **Search** your whole history: **hybrid** (keyword + semantic via `pgvector`), with an
  optional LLM **`--rerank`** second pass.
- **Facts layer** (optional, bring-your-own-LLM): durable preferences / decisions / configs /
  **procedures** (how-tos that worked) with temporal validity, deduped by meaning. A new fact
  that contradicts an old near-match **supersedes it** at extraction time (`valid_until` +
  `superseded_by`, non-destructive) instead of piling up conflicting memories.
- **Defrag job** (`scripts/defrag_facts.py`, optional): periodic sleep-time pass with your local
  LLM — supersedes duplicates, invalidates stale ephemeral facts. Non-destructive, conservative
  by default ("keep" when unsure).
- **Developer profile** (optional): distills how you work *across all your projects* into a profile,
  and turns the patterns you approve into rules your agent follows. A self-improving loop, human-gated.
- **Rules → enforcement** (`scripts/enforce_rules.py`, optional): approved rules that are
  mechanizable become a PreToolUse guard that *blocks* the violating shell command — a rule in
  markdown is a wish list; a hook is a contract. Human-gated: dry-run shows every regex, and it
  never edits your `settings.json` itself.
- **Cross-tool:** Claude Code, Codex CLI and the Cursor CLI (`agent`) via hooks, the Cursor IDE via its adapter, any tool via the adapter template.
- **Skills synced across machines, approved per machine:** `amh sync` (also in the nightly,
  `amh import`, and in the background at every session start, at most every 10 min;
  `SESSION_SYNC=0` turns that off) publishes the skills in `~/.claude/skills` to the hub and installs only those
  approved for that machine in the dashboard's **Sync** tab: once in `~/.claude/skills`
  (Claude Code; Cursor reads it too) and linked from `~/.agents/skills` (Codex). Edited on two
  machines: the newer wins and the other is backed up. Skills symlinked to their own git repo
  are never overwritten. **Hooks and permissions** sync the same way (phase 2): Claude Code
  and Codex hooks (not the hub's own nor app/plugin hooks) and Claude Code / Cursor CLI
  permission rules, one item per rule; an edited hook is a new item that starts pending,
  home paths are rewritten per machine, a hook whose script is missing is not installed,
  and every merge into a config file is backed up first. **MCP servers** (phase 3, Claude
  Code per account, Codex, Cursor) sync through each tool's own CLI where it has one;
  credentials never leave the machine (they travel as `__LOCAL__` and the target installs the
  server only if it has that value), and an edit at the source sends the server back to
  pending. The **guard policy** (`guard.json`) is an item too: approve another machine's
  policy for a machine that has none.
- **One guard policy for four tools:** `hooks/guard.py` runs before shell commands and file
  writes in Claude Code, Codex, Cursor and Gemini CLI (`install_guard.py` wires each tool's own
  hook format) and enforces one local policy, `guard.json` (gitignored; start from
  `guard.example.json`): destructive commands with explicit exceptions, protected paths, and
  high-precision secrets in written text. Checked against 4.6k real tool calls from the
  author's history before replacing a previous per-tool guard.
- **Raw transcript archive (opt-in):** tools delete local transcripts (Claude Code after
  `cleanupPeriodDays`, default 30). With `ARCHIVE_RAW=1`, `archive_transcripts.py` (nightly, or
  `amh import`) uploads the full transcripts of Claude Code, Codex and Cursor to a private
  Supabase Storage bucket: redacted like the capture, base64 images stripped, gzipped (about
  40 MB/month for heavy use). Work projects (`ARCHIVE_EXCLUDE`, default `COMMIT_DENYLIST`) are
  skipped, since raw transcripts include whole source files.
- **Moving memory without a network:** a machine that must not send anything runs the local
  SQLite backend and exports an [age](https://age-encryption.org)-encrypted snapshot, which you
  carry by hand and join to the hub elsewhere with `amh merge` (no duplicates, nothing deleted,
  row counts checked). `amh work-export` captures and exports in one command, on macOS under a
  sandbox that denies all network access.
- **Facts verified against the code:** a fact that cites a repo file is checked every night
  in the project's local clone (`verify_facts.py`); if the file is gone, recall shows the fact
  with a warning and lowers its priority. Non-destructive: the flag clears when the file returns.
- **Cross-tool handoff:** start in one tool, continue in another. When the last work on a
  project happened in a different tool or on another machine (last 24h), recall opens with
  where it left off: the goal, the latest ask, the agent's last reply and the git state saved
  at capture (branch, commit, uncommitted files). On demand: MCP `get_handoff` or `amh handoff`.
  `amh continuar <claude|codex|cursor>` opens that agent with the context of this folder's last
  session.
- **[Agent Console](#agent-console-optional)** (optional desktop app): run Claude Code, Codex and
  Cursor side by side and let one delegate a task to another.
- **[Per-project capabilities](#per-project-capabilities):** choose which MCP servers, skills and
  plugins each project loads.
- **Cost per task:** `amh cost` adds up what each task cost across Claude Code and Codex. A
  task is the project plus its git branch when the work was on a feature branch (both tools
  record the branch), otherwise the session itself. Capture stores tokens per model in
  `sessions.usage`; dollars are computed at report time from the public API price table in
  `hooks/usage.py`, so they are an API-equivalent unit for comparing tasks, tools and models,
  not a subscription bill. `--by project|tool|model` regroups. Cursor does not record tokens
  and is counted apart; `amh import` fills the usage of older sessions from the transcripts
  still on each machine.
- **Ask the memory from the terminal:** `amh ask "how did we set up the backup?"` answers from
  your own history and cites the sessions it used (`amh show <id>` opens one). Retrieval is the
  recall search plus, inside each session found, the passages closest to the question
  (`best_chunks`) and the closest valid facts; only those excerpts go to the LLM, the same
  `FACTS_LLM` chain as fact extraction (`--llm claude` overrides it, `--context` prints what
  would be sent). It says so when the memory has no answer. Sessions and facts whose project
  or machine matches `COMMIT_DENYLIST` stay out of what is sent, except on the work machine
  itself (its hostname matches a term). Inside an agent it is redundant:
  the agent answers from `recall_relevant` itself.
- **MCP server** (`scripts/mcp_server.py`, pure stdlib): dedicated tools — `recall_relevant`,
  `recent_sessions`, `get_facts`, `get_handoff`, `get_session` — so any MCP agent (Claude Code, Cursor, Codex)
  queries the memory **on-demand, with the task in hand**, not just the passive recall at boot.
- **Memory console** (`scripts/memory.py`): browse, search and inspect from the terminal —
  `stats`, `recent`, `search`, `facts`, `show`, `profile`, plus `standup` (what you touched
  today/this week), `health`, `log` and `doctor` (below). Installable as a global `amh` command
  (`pipx install -e .`).
- **Markdown export** (`amh export`): a human-readable, git-versionable dump of facts, session
  summaries and approved rules — read, diff and commit what your agent knows. The database stays
  the source of truth; the export is the audit copy.
- **Procedures → skills** (`amh skills`, or pick them in the dashboard): promotes `procedure` facts (how-tos that worked in a
  real session) to Claude Code `SKILL.md` files, closing the loop *session → procedural fact →
  reusable skill*. Dry-run by default, and it never overwrites an existing skill — once created,
  the file is yours to edit.
- **Health & observability** (`memory.py health` / `log`): reconciles local transcripts against
  Supabase and watches the capture error rate, so a **silent capture failure surfaces** instead
  of going unnoticed — memory you can *verify*, not just trust. Sessions left out on purpose are
  listed apart, not as failures. `amh doctor` checks the setup itself: runtimes, `.env`, a real
  MCP handshake and a ping to the database.
- **Weekly digest** (`scripts/weekly_digest.py`): a 7-day summary across all projects (LLM-free),
  with a hook into your content workflow.
- **Tested & measured:** an offline pytest suite + CI (on every push/PR) pin the capture pipeline
  so the silent-capture bugs can't return, and a recall eval harness (`scripts/eval_recall.py`,
  hit@k / MRR) means recall quality is *measured*, not assumed — that's how we confirmed a recency
  bias would hurt and kept the 1:1 hybrid fusion as the calibrated default.
- **Your own backups:** daily `pg_dump` to a portable `.sql`. No lock-in.
- **No LLM in the core** (the "semantic" part uses an embedded model, not a chat LLM); every
  LLM-powered piece is optional and has a free option.

## How it works

```mermaid
flowchart TD
    subgraph S["AI coding session (Claude Code)"]
        direction TB
        SS["SessionStart"] --> RECALL["recall_session.py<br/>injects a digest of relevant past sessions"]
        STOP["Stop (each turn)"] --> CAP["capture_session.py<br/>continuous checkpoint, background, upsert"]
        SE["SessionEnd"] --> SAVE["capture_session.py<br/>final save"]
    end

    RECALL -.->|reads| DB[("Supabase, your project<br/>table public.sessions")]
    CAP -->|writes| DB
    SAVE -->|writes| DB

    DB -->|optional| DUMP["pg_dump<br/>cron on an always-on host"]
    DUMP --> GZ([".sql.gz"])
    GZ --> PULL["pull to your machine"]
```

- Capture is **idempotent** (upsert by `session_id`). The `Stop` checkpoint means even an
  abrupt kill keeps the session up to its last turn.
- **Very long sessions** (over 2M characters) are saved at most every 10 minutes while you work and
  always at the end, since each save rewrites the whole conversation. Up to 5M characters are
  stored; past that the hub keeps the start and the end and leaves out the middle, which stays in
  the local transcript. A save that failed or was postponed is noted locally, and the nightly
  backfill redoes it.
- Recall injects only a **compact digest** (one extractive summary line per session, not raw
  transcript). Full transcripts stay queryable on demand via the Supabase MCP or REST.
- The summary is **deterministic and LLM-free**: the capture hook keeps the first substantive
  user ask, the last one, and turn counts. Run `sql/04-summary.sql` to add the column.

## What's automatic vs. what waits for you

The design rule: **collecting and reading are automatic; anything that changes how your agent
behaves goes through you.** The split is deliberate — it's this project's defense against
memory poisoning (see the non-goals in [`ROADMAP.md`](ROADMAP.md)). `amh help` prints the
whole map in the terminal.

**Automatic — hooks; you never run anything:**

| What | When it runs |
|---|---|
| Session capture (per-turn checkpoint + final save) | every `Stop` / `SessionEnd` |
| Secrets redaction + `<private>` stripping | inside capture, always |
| Recall injection (facts + relevant sessions) | every `SessionStart` |
| Token budget + injection log (`hooks/recall.log`) | inside recall, always |
| Temporal fact supersession | inside facts extraction, whenever it runs |

**Scheduled — the nightly job (`scripts/install_nightly.sh`, on ONE machine):**

| What | When | Note |
|---|---|---|
| Claude Code sessions the hooks missed | every night | only reports until you set `NIGHTLY_BACKFILL=1` ([why](#adding-another-machine)) |
| Codex / Cursor / Cursor CLI session import (adapters) | every night | reads this machine's local transcripts; skips the hub's own `codex exec` calls |
| Facts extraction from new sessions | every night | capped by `EXTRACT_MAX_SESSIONS` (30); `FACTS_LLM=auto` falls back llama.cpp → Codex → Claude → Cursor |
| Facts checked against the code | every night | flags facts that cite a file that is gone |
| Pending embeddings | every night | no LLM |
| Raw transcript archive | every night | only with `ARCHIVE_RAW=1` |
| Skills, hooks, permissions and MCP sync | every night | installs only what you approved for the machine |
| Defrag, profile patterns, `DIGEST.md` | weekly (`NIGHTLY_WEEKLY_DAY`, default Sunday) | profile patterns are only *proposed* |

`amh health` shows when it last ran, which step failed and how many sessions still wait for
extraction, so the loop can't stop silently. `amh nightly` runs it now.

**On demand — the same pieces, one at a time:**

| What | Command | Note |
|---|---|---|
| Facts extraction | `python3 scripts/extract_facts.py` | needs your LLM reachable (e.g. local llama.cpp) |
| Re-extract old sessions | `amh reprocess [how-to\|all]` | one command: resets + loops until drained (dedup keeps it safe). Add `--embed` to also fill session embeddings |
| Defrag / reflection | `python3 scripts/defrag_facts.py` | same; non-destructive |
| Pending embeddings | `python3 scripts/embed_pending.py` | **no LLM** — just calls the Supabase embed function; ideal for an EC2 cron (only needs `EMBED_KEY`) |

**Manual on purpose — human-gated (each one is dry-run by default):**

| What | Command | Why a human gate |
|---|---|---|
| Patterns → rules in `CLAUDE.md` | `amh profile` (approve) then `apply_profile_rules.py --write` | a rule changes how the agent acts everywhere |
| Rules → blocking hook | `enforce_rules.py --write` | one wrong regex blocks a legitimate command |
| Procedures → skills | `amh skills --write` | a skill enters your agent's context |
| Markdown export | `amh export` | on-demand snapshot |

## Requirements and supported tools

The memory itself is just Postgres, so what's tool-specific is only the automatic
capture/recall.

| Tool | Capture | Recall at session start |
|---|---|---|
| [Claude Code](https://claude.com/claude-code) | hooks, every turn | yes |
| Codex CLI | hook, every turn (adapter as backfill) | yes |
| Cursor CLI (`agent`) | hook, every turn (adapter as backfill) | on demand, via MCP |
| Cursor IDE | adapter (nightly or `amh import`) | on demand, via MCP |

- **Read and query the shared memory:** any MCP or REST capable AI tool, for example Cursor,
  Codex CLI, Gemini CLI, or ChatGPT, through the Supabase MCP or the REST API.
- **Capture from another tool:** an **adapter** scans that tool's local transcripts and uploads
  them (`scripts/adapters/`); see
  [Capture from other tools](#capture-from-other-tools-adapters) to add more.

Also needed:

- A free [Supabase](https://supabase.com) project.
- `python3` (hooks and backup are pure stdlib, no pip needed).

## Getting started (also: how to set it up on a machine)

> **Shortcut:** after cloning and filling `.env`, run `./scripts/setup.sh`. It applies the
> SQL migrations, installs the hooks (Claude Code, and Codex and Cursor when present), registers
> the MCP server in Codex and Cursor, and wires the guard, in one idempotent step (it does not
> enable the optional LLM facts layer). Check the result with `amh doctor`. The manual steps below
> explain what it does.

### 1. Clone
```bash
git clone https://github.com/carloshpdoc/agent-memory-hub.git
cd agent-memory-hub
```

### 2. Create a Supabase project
At [supabase.com](https://supabase.com): new project. Enable **Data API** and **RLS**.
Grab from **Settings > API**: Project URL, publishable key, secret key.

### 3. Apply the schema
Open **SQL Editor** in Supabase and run [`sql/01-schema.sql`](sql/01-schema.sql).
It creates the `sessions` table, the full-text index, and RLS.

### 4. Configure `.env`
```bash
cp .env.example .env
# edit .env with your SUPABASE_URL and SUPABASE_SECRET_KEY (and backup vars if used)
```
`.env` is gitignored. The hooks read it directly.

### 5. Wire the hooks into Claude Code
Add to your Claude Code `settings.json` (`~/.claude/settings.json` for user scope), using the
**absolute path** to your clone:

```json
{
  "hooks": {
    "SessionStart": [
      { "matcher": "", "hooks": [
        { "type": "command", "command": "python3 /ABS/PATH/agent-memory-hub/hooks/recall_session.py", "timeout": 15 }
      ]}
    ],
    "Stop": [
      { "matcher": "", "hooks": [
        { "type": "command", "command": "payload=$(cat); printf '%s' \"$payload\" | python3 /ABS/PATH/agent-memory-hub/hooks/capture_session.py >/dev/null 2>&1 &" }
      ]}
    ],
    "SessionEnd": [
      { "matcher": "", "hooks": [
        { "type": "command", "command": "python3 /ABS/PATH/agent-memory-hub/hooks/capture_session.py", "timeout": 20 }
      ]}
    ]
  }
}
```
> If you already have hooks for these events, **add** these entries to the existing arrays.

### 6. (optional) Add the Supabase MCP
Lets the agent query memories interactively:
```bash
claude mcp add --scope user --transport http supabase \
  "https://mcp.supabase.com/mcp?project_ref=<YOUR_PROJECT_REF>"
# then authenticate: /mcp > supabase
```

### 7. (optional) Backup module
On an always-on host with `pg_dump` at or above your Postgres major version, and the repo cloned:
- Put your pooler creds in `~/.pgpass` (chmod 600):
  `HOST:5432:postgres:postgres.<PROJECT_REF>:PASSWORD`
- Fill the `PG_POOLER_*` vars in `.env`.
- Cron: `30 3 * * * /ABS/PATH/agent-memory-hub/scripts/backup.sh >> .../backup.log 2>&1`
- Pull copies locally with `scripts/pull-backups.sh` (set `REMOTE_SSH` and `SSH_KEY` in `.env`).

## Adding another machine

This is the whole point, and it's trivial:

1. Clone the repo on the new machine.
2. Copy the **same `.env`** (same Supabase credentials).
3. Run `./scripts/setup.sh`.

Done. That machine now writes to and reads from the **same shared memory**. The migrations are
idempotent (and skipped if it has no DB creds, since the schema is shared). The optional facts
layer stays off, so a weaker machine just captures and reads, while heavy fact extraction runs
only where you enable it.

To also upload that machine's **prior** Claude Code history (sessions from before the hooks),
run `python3 scripts/backfill_sessions.py --dry-run` to preview, then without the flag to upload.
It is idempotent (skips sessions already in Supabase).

Sessions opened with `AMH_NO_CAPTURE=1` (benchmarks, scheduled runs you don't want as memory) are
never stored. The hooks write their ids to `.capture-exclusions.jsonl` (local, gitignored: ids,
account, reason and time, no content), so the backfill skips them and `amh health` does not count
them as missing. Sessions opened that way **before** this file existed are not in it: review the
dry run and record them with `--exclude-from reviewed.json --apply`. Then set `NIGHTLY_BACKFILL=1`
in `.env` to let the nightly job import what the hooks missed; without it that step only reports.
A session that fails 3 times is parked until `--retry-failed`.

## Capture from other tools (adapters)

The Claude Code hooks are one capture path. Tools without lifecycle hooks are handled by an
**adapter** that scans their local transcripts and uploads new ones (idempotent), the same way
`backfill_sessions.py` works for Claude Code. The nightly job runs them (or put them on a cron) and they write with `tool=<name>`,
so recall, search and facts treat all tools uniformly.

- **Codex CLI** ([`scripts/adapters/codex.py`](scripts/adapters/codex.py)) reads
  `~/.codex/sessions/**/rollout-*.jsonl`. Run with `--dry-run` to preview. Sessions the hub itself opens (prompts starting with `[agent-memory-hub:internal]`) are skipped.
  Codex also gets **native hooks** (`install_hooks.py` writes `~/.codex/hooks.json`): SessionStart
  recall and a per-turn Stop capture ([`hooks/codex_capture.py`](hooks/codex_capture.py)), so
  sessions land as they happen; trust them once in Codex's `/hooks`. The adapter stays as the
  backfill (`amh import` runs it and the Cursor one on demand). Both adapters apply the same
  secret/`<private>` redaction as the Claude Code capture.
- **Cursor** ([`scripts/adapters/cursor.py`](scripts/adapters/cursor.py)) reads Cursor's chat from
  its SQLite store (`.../Cursor/User/globalStorage/state.vscdb`), reconstructing each conversation
  from its message bubbles. A settle guard skips chats still in flight. `--dry-run` to preview;
  override the DB path with `CURSOR_DB=...` on another OS.
- **Cursor CLI** ([`scripts/adapters/cursor_cli.py`](scripts/adapters/cursor_cli.py)), the `agent`
  command (formerly `cursor-agent`), keeps its chats apart from the IDE, in
  `~/.cursor/chats/<md5(workspace)>/<chat>/` (`meta.json` with the cwd, `store.db` with
  content-addressed blobs). The adapter reads the user query (`<user_query>`) and the agent's text
  replies, leaving out the CLI's injected context, reasoning and tool calls. Every turn is captured
  with the git state: the CLI runs the Claude Code hooks of `~/.claude/settings.json`, so the
  Stop capture hands its turns (transcript under `~/.cursor/projects/*/agent-transcripts/`) to this
  adapter; a native `stop` hook ([`hooks/cursor_capture.py`](hooks/cursor_capture.py), wired by
  `install_hooks.py` into `~/.cursor/hooks.json`) does the same. `amh continuar` also re-reads the
  folder's latest chat before looking for one, so Cursor CLI → Claude Code works right away.
  `amh import` and the nightly backfill the rest. Override the dir with `CURSOR_CHATS=...`.
- **Adding a tool:** write a small adapter that maps the tool's transcripts to
  `(session_id, cwd, user/assistant turns)` and upserts with `tool=<name>`. Use `codex.py` (JSONL)
  or `cursor.py` (SQLite) as the template. Gemini CLI is a good first contribution.

## Configuration reference

| Var | Used by | Meaning |
|-----|---------|---------|
| `SUPABASE_URL` | hooks, backup.py | `https://<ref>.supabase.co` |
| `SUPABASE_SECRET_KEY` | hooks | service_role key (writes, bypasses RLS) |
| `PG_POOLER_HOST`, `PG_POOLER_USER` | backup.sh | Session Pooler host, `postgres.<ref>` |
| `BACKUP_DIR`, `KEEP` | backup.sh, backup.py | output dir, how many to keep |
| `REMOTE_SSH`, `SSH_KEY` | pull-backups.sh | always-on host, SSH key |
| `EMBED_KEY` | embed_pending.py, search.py | guard for the embedding function (Phase 2) |
| `CHUNK_MAX_SECONDS` | embed_pending.py | time budget for chunking per run (default 600) |
| `COMMIT_DENYLIST` | .githooks (check_denylist.py) | comma-separated names (employers, clients) that block a commit if they appear in the diff, paths or message; `setup.sh` enables the hooks |
| `WORKSPACE_ROOTS` | hooks, adapters | where projects live, colon-separated (default `~/Development`). A non-git dir under it is keyed by its first segment |
| `PROJECT_ALIASES` | hooks, extraction | `glob=key` pairs, e.g. `shop-app-clone*=shop-app`, for clones that only exist on another machine |
| `EXTRACT_MAX_SESSIONS` | extract_facts.py, nightly.py | sessions per run (nightly default 30; 0 = no cap) |
| `FACTS_LLM`, `FACTS_CHAIN` | facts, `amh ask`, profile | which LLM to use, and the fallback order for `auto` (see [Facts](#facts-and-preferences-optional-phase-4)) |
| `NIGHTLY_BACKFILL` | nightly.py | `1` lets the nightly job import the Claude Code sessions the hooks missed; otherwise it only reports them |
| `CAPTURE_SKIP_PATHS` | Cursor CLI capture | folders whose chats are never captured |
| `ARCHIVE_RAW`, `ARCHIVE_EXCLUDE` | archive_transcripts.py | `1` turns on the raw transcript archive; names it leaves out (default `COMMIT_DENYLIST`) |
| `SNAPSHOT_AGE_RECIPIENT`, `SNAPSHOT_AGE_IDENTITY` | snapshot.py | age public key to export with, private key file to merge with |
| `SSL_CERT_FILE` | every module | CA bundle, for Pythons behind TLS inspection |
| `NIGHTLY_WEEKLY_DAY` | nightly.py | 0=Mon … 6=Sun (default 6) for defrag/profile/digest |
| `AMH_BACKEND` | every module (store) | `supabase` (default) or `sqlite` (experimental, see below); the old `MEM_BACKEND` is still read as a fallback |
| `AMH_DB` | sqlite backend | database file (default `~/.local/share/agent-memory-hub/mem.db`); the old `MEM_DB` is still read as a fallback |

**Local SQLite backend (experimental).** `AMH_BACKEND=sqlite` keeps the memory in one local
file per machine instead of Supabase: same operations, full-text via FTS5 and vector search
via [sqlite-vec](https://github.com/asg017/sqlite-vec) when it loads (otherwise a slower
pure-Python fallback). There is no automatic sync between machines: you carry an encrypted
snapshot (`amh snapshot` / `amh merge`). Query vectors still come from the `embed` Edge Function. To try it on your own data, copy Supabase into a file
(Supabase is only read) and point the evals at it:

```bash
python3 scripts/copy_store.py --db /tmp/mem.db
AMH_BACKEND=sqlite AMH_DB=/tmp/mem.db python3 scripts/eval_recall.py --auto 60 --spread
```

**Project key.** A session's project is the repo name from its git remote, so every clone of
one repo shares memory across folders and machines. Sessions opened outside a project (`/`,
`~`, a workspace root) have no project: nothing is injected as "current project" there, and
their facts get the scope `_none` (searchable, never auto-injected). To re-key an existing
database: `python3 scripts/migrate_project_keys.py` (dry-run), then `--apply` (backs up the old
values; `--restore <file>` undoes it).

## Querying your memory

- **Console:** `python3 scripts/memory.py` opens an interactive prompt, or use it as
  subcommands: `stats`, `recent [N]`, `search [--project P] "<q>"`, `facts [project]`,
  `show <id-prefix>`, `standup [today|yesterday|week]`, `health`, `log [N]`, and more (`amh help`
  lists them all). Pure stdlib,
  no server, no key in a browser. Either alias it
  (`alias amh='python3 /ABS/PATH/agent-memory-hub/scripts/memory.py'`) or install a real
  `amh` command from your clone: `pipx install -e .` (or `pip install -e .`). Editable keeps the files in the clone, so config and `amh health` resolve as usual; config is read from
  `$AGENT_MEMORY_HUB_ENV`, then `~/.config/agent-memory-hub/.env`, then the repo `.env`.
- **MCP server (dedicated):** `scripts/mcp_server.py` exposes `recall_relevant`, `recent_sessions`,
  `get_facts`, `get_handoff`, `get_session` over stdio/JSON-RPC (pure stdlib, no deps), so any agent
  queries the memory **on-demand with the task in context** — not only the passive recall at session
  start. `recall_relevant` returns the excerpt that matched, not the top of the transcript:
  ```bash
  claude mcp add --scope user agent-memory-hub -- python3 /ABS/PATH/agent-memory-hub/scripts/mcp_server.py
  ```
  For Codex and Cursor, `scripts/install_mcp.py` registers it (`--dry-run`, `--uninstall`, `--verify`).
- **Supabase MCP:** ask the agent. It runs SQL via the Supabase MCP.
- **REST full-text:** `GET /rest/v1/sessions?content_tsv=fts(simple).<term>` with the secret key.
- **Filters:** by `project`, `machine`, `started_at`, `session_id`.

## Semantic search (Phase 2)

Optional. Adds meaning-based recall on top of full-text search, using `pgvector` and the
`gte-small` model running inside a Supabase Edge Function (free, no external API).

1. Run [`sql/02-phase2-pgvector.sql`](sql/02-phase2-pgvector.sql). It adds the `embedding`
   column, the HNSW index, and the `match_sessions` RPC. Also run
   [`sql/03-hybrid-search.sql`](sql/03-hybrid-search.sql) for the `hybrid_search` RPC, then
   [`sql/09-session-chunks.sql`](sql/09-session-chunks.sql) so long sessions are searchable
   past their first ~2000 chars (or just run `python3 scripts/migrate.py`).
2. Set a guard secret and deploy the function:
   ```bash
   supabase secrets set EMBED_KEY=$(openssl rand -hex 24)
   supabase functions deploy embed --no-verify-jwt   # new API keys are not JWTs
   ```
   Put the same `EMBED_KEY` in your `.env`.
3. Embed existing rows: `python3 scripts/embed_pending.py`. Run it on a cron to keep new
   sessions embedded (for example `*/15 * * * *` on your always-on host). It also splits each
   session into turn-aware chunks (up to 48 per session, one vector each); a session's
   semantic rank is its best chunk. A run is capped by `CHUNK_MAX_SECONDS` and resumes on the next.
4. Search: `python3 scripts/search.py "how did we set up backups"`. It runs **hybrid search**
   (keyword + semantic, fused with Reciprocal Rank Fusion), so exact terms that pure vector
   search would miss still surface, and vice versa. Add `--rerank` for an optional LLM
   second pass that reorders the top candidates by relevance (needs `FACTS_LLM` set).

The Edge Function returns only vectors and counts, never session content.

## Recall eval (verify recall, don't just trust it)

The same stance the tool takes on capture, applied to recall itself: measure whether it
surfaces the right past context, don't assume it. [`scripts/eval_recall.py`](scripts/eval_recall.py)
runs the real recall path and scores it with **hit@k** and **MRR**.

```bash
python3 scripts/eval_recall.py --auto 30            # retrieval regression check
python3 scripts/eval_recall.py --auto 60 --spread   # representative, corpus-spread sample
python3 scripts/eval_recall.py --gold tests/eval/recall_gold.example.json
```

- **`--auto N`** samples N recent sessions, turns each session's own summary into a query, and
  checks whether that session comes back near the top. It won't prove recall is *smart*, but it
  screams when recall is *broken* (embeddings down, FTS misconfigured) — the silent failure this
  project exists to catch. Add **`--spread`** to sample across the whole corpus instead of the
  most recent (deterministic, reproducible) — that's the representative measurement mode.
  Queries shared by several sessions (scheduled or templated prompts) are left out and counted:
  for them "the right session" is undefined.
- **`--gold FILE`** scores curated `{query, expect:{project?, contains?}}` cases (gold cases are
  your own; the shipped file is a format example).

Measured on the author's real corpus (645 sessions across 70 projects, hybrid recall with
chunked embeddings, `--auto 60 --spread`, Oct 2026):

| metric | score |
|---|---|
| hit@1 | 81.7% |
| hit@3 | 90.0% |
| hit@5 | 93.3% |
| MRR | 0.860 |

i.e. given only a one-line summary of a past session as the query, the exact session comes
back first four times out of five, against 644 distractors. (The Jul 2026 figure, 46.7%
hit@1, came from a sample skewed toward one tool's time-ordered IDs and counted repeated
prompts as misses; see `docs/00-design-decisions.md`.) Your numbers will vary
with your corpus — the point is that you can *measure* yours with one command. (The harness
also killed a plausible "improvement": recency weighting, measured at −27 to −45 pp hit@1,
rejected. See `docs/00-design-decisions.md`.)

## Outcome eval (does the memory make the answer better?)

hit@k says the right session came back; it does not say the answer got better. Recent agent
memory research makes the same point: several memory systems fail to beat a memory-off
baseline on task outcome despite good retrieval numbers. [`scripts/eval_answers.py`](scripts/eval_answers.py)
measures the answer itself, with and without the hub, on the same questions:

```bash
python3 scripts/eval_answers.py --cases 30 --llm claude
```

1. **Cases** (cached in `eval-results/`, gitignored): sessions spread across the corpus; an
   LLM reads the end of each and writes a question you could ask months later, plus the
   reference answer and its key points. Sessions whose project or machine matches
   `COMMIT_DENYLIST` are never sampled, so work transcripts are not sent to the LLM.
2. **Two answers**, same LLM: with the hub (the `amh ask` path) and without (the bare model,
   told to say when it does not know). The `claude` provider runs with no tools and no MCP,
   so the memory-off answer cannot reach the hub through its MCP server.
3. **A blind judge** grades each answer against the reference: correct / partial / wrong /
   abstained ("I don't know").

Measured on the author's corpus (30 personal sessions, Claude as answerer and judge, Oct 2026):

| | score | correct | partial | wrong | abstained |
|---|---|---|---|---|---|
| with the hub | 0.57 | 46.7% | 20.0% | 6.7% | 26.7% |
| without | 0.07 | 0.0% | 13.3% | 0.0% | 86.7% |

Paired: the hub answered better on 18 questions, worse on 1, tied on 11 (sign test
p < 0.001). The source session was in the retrieved context 90% of the time and cited in
the answer 90% of the time. The two wrong answers had the right session in context but
built the answer from other sessions on the same subject, so the next gain is in choosing
the passages, not in finding the session. With 30 cases the rates move by several points
between samples; the direction and the paired result are what to read.

## Facts and preferences (optional, Phase 4)

Everything above needs **no LLM** (the "semantic" part uses the embedded `gte-small`, not a
chat model). This optional layer is the only part that uses an LLM, and it is
**bring-your-own-LLM with free options**, so it never forces a cost or a specific provider.

When enabled, an optional cron distills each session into durable atomic facts (preferences,
decisions, configs) with temporal validity, deduped by meaning. Recall then injects the
relevant facts (current project + global) at the top of the digest.

1. Run [`sql/05-facts.sql`](sql/05-facts.sql) (facts table, validity model, `match_facts` RPC).
2. Pick a provider in `.env` via `FACTS_LLM`:
   - `llamacpp`: local, free, private (needs a `llama-server` running; JSON-schema grammar, OpenAI-compatible API).
   - `ollama`: local, free, private (needs Ollama running).
   - `gemini`: Google AI Studio free tier (`GEMINI_API_KEY`).
   - `openai`: OpenAI or any OpenAI-compatible endpoint (Groq, OpenRouter, local).
   - `llmswitch`: a local gateway, local models only and no fallback
     ([details, in Portuguese](docs/extracao-via-llm-switch.md)).
   - `codex`, `claude`, `cursor`: that CLI, already installed and logged in (uses your plan).
   - `auto`: tries `FACTS_CHAIN` in order (default `llamacpp,codex,claude,cursor`). If the local
     model is down, your session excerpts go to the next one; name a local provider to prevent that.
   - `off` (default): disabled; the rest of the tool is unaffected.
3. Run `python3 scripts/extract_facts.py` (put it on a cron to process new sessions).

**Deduping facts (optional, manual).** Over time, facts can overlap. `sql/06-find-fact-dupes.sql`
plus `scripts/consolidate_facts.py` let an LLM judge near-duplicate pairs and supersede the
redundant one (non-destructively, via `valid_until`). Run it with `--dry-run` and **review**:
this is deliberately not automated, because a weak judge can over-merge useful specifics, so a
human should approve. Some redundancy is fine; only prune what you've checked.

## Developer profile and self-improving rules (optional, Phase 9)

Most memory tools store facts *per project*. Because this hub holds every session across
**all** your projects, it can do something they can't: distill a profile of **how you work**
and turn the high-confidence patterns into rules your agent then follows. The loop is: the
more you use it, the better-tuned the agent's own instructions get, with you as the gate.

![Profile loop: synthesize, review, apply](docs/profile-demo.gif)

> _Illustrative run with generic data. The loop: synthesize a profile, review each pattern,
> approve, and the approved rules land in a file your `CLAUDE.md` imports._

1. Run [`sql/07-profile.sql`](sql/07-profile.sql) (the `profile_patterns` table).
2. With `FACTS_LLM` set (same providers as above), run `python3 scripts/synthesize_profile.py`.
   It reads your durable facts, keeps only patterns with evidence in **2+ different projects**,
   and writes a human-readable `PROFILE.md`. High-confidence patterns get a proposed rule.
3. Review with `python3 scripts/memory.py profile` and approve or reject each
   (`profile approve <id>` / `profile reject <id>`). Curation is deliberately human.
4. Run `python3 scripts/apply_profile_rules.py` (dry-run) then `--write`. It writes the
   approved rules to a **separate** file (`~/.claude/profile-rules.md`), never touching your
   hand-written `CLAUDE.md`. Load them once by adding `@~/.claude/profile-rules.md` to `CLAUDE.md`.
   If Codex is installed, the same rules go into a marked block of `~/.codex/AGENTS.md`
   (text outside the block is kept). Cursor keeps user rules only in its settings UI, so
   `--cursor` copies them to the clipboard to paste in Settings -> Rules.
   - Add `--per-project` to instead write one file per project
     (`~/.claude/profile-rules/<project>.md`), each with the rules whose evidence includes that
     project. Import the relevant one from that repo's `CLAUDE.md`, so project-specific rules
     don't load in unrelated sessions.

Recall also **proactively surfaces** any detected-but-unreviewed patterns at the start of a
session (with their confidence and project count), so the loop closes itself instead of waiting
for you to remember to run the review.

Like the facts layer, this is optional, bring-your-own-LLM, and gated by human review: a weak
judge over-merges, and "newer" is not always "better", so nothing is applied without your sign-off.

## Per-project capabilities

Choose which MCP servers, skills, hooks and plugins each project gets, by combining built-in
profiles (`base`, `web`, `mobile-core`, `database`...) and per-item overrides. Nothing changes in
your global config: each project gets a generated `--settings` file. Measured in this repo with
Claude Code 2.1.352 (medians of 3 runs, default hybrid mode):

| | everything on | selected |
|---|---|---|
| MCP servers / skills | 105 / 654 | 17 / 61 |
| First request (interactive) | 232 KB | 166 KB |
| Time to start (`claude -p`) | 6.7 s | 3.0 s |
| Memory of the process tree (`claude -p`) | 3.0 GiB | 0.35 GiB |

12 of the 17 remaining servers are claude.ai connectors, which hybrid mode keeps; strict mode
drops them. Claude Code only for now: Codex and Cursor have no adapter yet.

```bash
amh capabilities publish            # in the project: inventory for the dashboard (no secrets)
amh project set --profiles base,learning && amh project approve
amh launch claude                   # starts with the approved selection; --resume etc. pass through
amh project verify --bench          # real session (one short model call): desired vs observed
amh capabilities redundancy         # read-only: which skills and servers overlap
```

Or tick them in the dashboard's **Capacidades** tab. No approved config = starts as today;
works offline from a verified cache. Details, compatibility matrix and limits:
[docs/capabilities.md](docs/capabilities.md).

## Agent Console (optional)

A desktop app (Electron, in [`app/`](app)) that drives Claude Code, Codex and Cursor over the
[Agent Client Protocol](https://agentclientprotocol.com), with the shared memory behind it:

![Agent Console: a Claude Code session delegated the tests to Codex, which is waiting for a permission](docs/demo/agent-console.jpg)

> _The real interface with made-up data._

- **Every session in one window,** including Claude Code and Codex sessions opened in a normal
  terminal, and which ones are waiting for a permission. Sessions open in an asking mode.
- **Delegation:** a session hands a task to another agent and is woken with the result. The
  agent can only write to the paths you listed in the project; this is enforced by the macOS
  sandbox, not by the prompt, and it refuses to run without it. `install_mcp.py` lets a terminal
  session delegate too.
- **Continue elsewhere:** move a session to another agent with a handoff pack, or resume one from
  the history of any machine or tool. A task can get its own git worktree.
- **From the terminal:** `amh app` lists sessions, shows what each did and answers permission
  requests, handy over SSH.

```bash
cd app && npm install && npm start    # needs Node; build once and run install_mcp.py to delegate from a terminal
```

Experimental and developed on macOS. The interface is in Portuguese.

## Dashboard (optional)

A web view of the shared memory, installable as a PWA: operation (nightly steps, capture per
machine, extraction queue, installed skills), facts with decayed confidence, session search,
profile review with approve/reject buttons, recall token usage, approval of synced items per
machine, promotion of procedures to skills, and the capabilities of each project. Each machine's local
state reaches it through a throttled `ops_status` row pushed by the capture hook. FastAPI,
same origin, bearer token, deployed behind a Cloudflare Tunnel — see
[`dashboard/README.md`](dashboard/README.md).

## Security

- Secrets live only in `.env` and `~/.pgpass` (gitignored, chmod 600). Never commit them.
- RLS is on. The public (anon) key can't read without a policy. Hooks use the secret key.
- The secret key is powerful. Treat it like a password.

## Files

The main ones; `amh help` maps the commands.

```
scripts/setup.sh            one-shot setup/update: migrations + hooks (idempotent)
scripts/migrate.py          apply sql/*.sql to Supabase
scripts/install_hooks.py    add the hooks to settings.json
scripts/backfill_sessions.py  import Claude Code sessions the hooks missed, and prior history
scripts/nightly.py          the scheduled job (install_nightly.sh); records each step for amh health
scripts/doctor.py           amh doctor: checks the setup for real
scripts/adapters/codex.py   capture adapter for Codex CLI (JSONL template)
scripts/adapters/cursor.py  capture adapter for Cursor (SQLite template)
scripts/adapters/cursor_cli.py  capture adapter for the Cursor CLI (`agent`, ~/.cursor/chats)
scripts/memory.py           memory console: browse/search/inspect/standup/health (Phase 8)
scripts/memory_client.py    shared Supabase access + read queries (used by console + MCP server)
scripts/mcp_server.py       MCP server (stdio/JSON-RPC, pure stdlib): recall_relevant, get_facts, ...
scripts/install_mcp.py      register that MCP server in Codex and Cursor (reversible; run by setup.sh)
scripts/store/              storage backends: Supabase (default) and SQLite
scripts/snapshot.py         encrypted snapshot between machines (amh snapshot / merge / work-export)
scripts/capabilities/       per-project capabilities (amh capabilities / project / launch)
scripts/weekly_digest.py    7-day cross-project digest, LLM-free (Phase 10)
hooks/capture_session.py    capture (Stop + SessionEnd)
hooks/recall_session.py     recall  (SessionStart)
hooks/capture_state.py      local record of saves that failed or were postponed
hooks/exclusions.py         local record of sessions kept out of the memory on purpose
hooks/guard.py              one guard policy for four tools (guard.json)
hooks/console_bridge.py     tells the Agent Console about sessions opened in a terminal
hooks/codex_capture.py      Codex capture (Stop hook, per turn)
hooks/cursor_capture.py     Cursor CLI capture (stop hook, per turn)
hooks/handoff.py            cross-tool handoff: git snapshot at capture, where-it-left-off at recall
sql/01-schema.sql           table + full-text + RLS
sql/02-phase2-pgvector.sql  pgvector + match_sessions RPC (Phase 2)
sql/03-hybrid-search.sql    hybrid_search RPC: keyword + semantic via RRF (Phase 3)
sql/04-summary.sql          summary column (extractive, LLM-free)
sql/05-facts.sql            facts/preferences layer + match_facts RPC (Phase 4, optional)
sql/09-session-chunks.sql   per-chunk session vectors; hybrid_search ranks by best chunk
sql/10-fact-code-check.sql  facts.code_check: result of verifying cited files against the code
sql/17-service-role-timeout.sql  20 s limit for the hub's writes (the API default is 8 s)
scripts/verify_facts.py     nightly: check files cited by facts in the local clone; flag the missing
sql/11-config-sync.sql      config_items + per-machine config_assignments (approved in the dashboard)
scripts/config_sync.py      amh sync: publish local skills, install the approved ones
supabase/functions/embed/   gte-small embedding Edge Function (Phase 2)
scripts/backfill_summaries.py  fill summary for existing rows (one-time)
scripts/extract_facts.py    distill sessions into facts via your LLM (Phase 4, optional)
scripts/consolidate_facts.py  review/merge duplicate facts via LLM (Phase 5, manual)
sql/06-find-fact-dupes.sql  find near-duplicate fact pairs (Phase 5)
sql/07-profile.sql          developer-profile patterns table (Phase 9, optional)
scripts/synthesize_profile.py  distill a cross-project dev profile via LLM (Phase 9, optional)
scripts/apply_profile_rules.py  write approved profile rules for Claude Code, Codex (and Cursor via clipboard) (Phase 9)
scripts/backup.sh           pg_dump backup (cron on an always-on host)
scripts/pull-backups.sh     rsync backups to this machine
scripts/backup.py           portable logical backup (REST/NDJSON, no pg client)
scripts/embed_pending.py    embed sessions missing a vector + chunk sessions (Phase 2)
scripts/search.py           semantic search CLI (Phase 2)
scripts/eval_recall.py      recall eval harness: hit@k / MRR (auto + gold modes)
scripts/eval_answers.py     outcome eval: answers with vs. without the hub, LLM-judged
scripts/ask.py              amh ask: answer from the memory, citing the sessions
scripts/cost.py             amh cost: API-equivalent cost per task (project + branch), all tools
scripts/backfill_usage.py   fills token usage of sessions captured before it was recorded
app/                        Agent Console (Electron, TypeScript)
dashboard/                  web dashboard (FastAPI PWA)
scripts/mem_cli.py          console entry point for the installed `amh` command
tests/                      offline pytest suite + CI
docs/                       architecture and design decisions
```

## License

[MIT](LICENSE)

## Star, share, contribute

If this saved you from re-explaining your project to your agent for the tenth time today,
give the repo a star. It genuinely helps other people find it.

Ideas, rough edges, or a capture adapter for your tool (Gemini CLI, Windsurf, Zed...)? Open an
issue or a pull request — see [CONTRIBUTING.md](CONTRIBUTING.md) for the dev setup and the adapter
guide, and [ROADMAP.md](ROADMAP.md) for what's planned (including some good first issues). If you
build something on top of agent-memory-hub, I would love to see it.

## Built by

Made by **[buildcomcarlos.com](https://buildcomcarlos.com)**: articles and open tools on AI
agents, iOS, and shipping software solo. If this project was useful, the site is where the
deep dives and the next experiments live. Come say hi.
