"""
agent-memory-hub — Agent Capabilities: which MCP servers, skills, hooks and plugins each project
gets when an agent starts there. Pure stdlib.

  catalog.py         static inventory of what is installed on this machine/account (no MCP is
                     started to discover it)
  model.py           profile and project documents: draft, approval, revisions, rollback (pure)
  resolver.py        deterministic effective configuration with a reason per decision (pure)
  repo.py            persistence: config_items (kinds cap-*) through the store + local cache
  claude_adapter.py  effective config -> generated, immutable --settings / --mcp-config files
  cli.py             amh capabilities | profiles | project | resolve | launch

Kept free of local imports on purpose: the dashboard bundle imports model and resolver.
See docs/adr/0001-agent-capabilities.md.
"""
