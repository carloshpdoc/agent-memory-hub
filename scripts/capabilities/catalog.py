"""
Agent Capabilities — static inventory of what one Claude Code account has on this machine.

Reads files only: <config>/.claude.json (user and local-scope MCP servers), <repo>/.mcp.json,
<config>/settings.json (enabledPlugins, hooks), <config>/plugins/installed_plugins.json and each
plugin's folder (skills, .mcp.json / plugin.json mcpServers, hooks, agents, commands),
<config>/skills and <repo>/.claude/skills. Never starts an MCP server (`claude mcp list` would,
to health-check stdio servers) and never copies a credential: only the NAMES of env/header keys
that look secret are recorded, and whether a value is present.

Synced from the claude.ai account (validated on 2.1.341): plugins in <config>/plugins/synced/<acct>/
(manifest.json; runtime id "<name>@synced", switched off with enabledPlugins like any plugin) and
skills in <config>/skills/synced/<acct>/ (runtime "anthropic-skills:<name>", switched off one by one
with skillOverrides). claude.ai connectors cannot be listed statically; they come from the last
observed session (cli `project verify`), cached in observed/<target>.json.
"""
import glob
import hashlib
import json
import os
import re
import shutil

HOME = os.path.expanduser("~")
HUB_MCP = "agent-memory-hub"
SECRET_KEY_RE = re.compile(r"(?i)(key|token|secret|password|passwd|auth|bearer|cookie|credential)")
MANDATORY_HOOK_RE = re.compile(r"agent-memory-hub/hooks/|file-protection|guard")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._:@/-]{0,127}$")
MAX_DESC = 200


def config_paths(config_dir=None):
    """(pasta de config, .claude.json) da conta: sem CLAUDE_CONFIG_DIR, ~/.claude e ~/.claude.json."""
    if config_dir:
        d = os.path.expanduser(config_dir)
        return d, os.path.join(d, ".claude.json")
    return os.path.join(HOME, ".claude"), os.path.join(HOME, ".claude.json")


def _load(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _frontmatter_desc(skill_dir):
    try:
        with open(os.path.join(skill_dir, "SKILL.md"), encoding="utf-8") as f:
            head = f.read(4000)
    except OSError:
        return ""
    m = re.search(r"^description:\s*(.+)$", head, re.MULTILINE)
    return (m.group(1).strip().strip("\"'") if m else "")[:MAX_DESC]


def _mcp_requirements(cfg, which=shutil.which):
    """(transport, faltando, chaves secretas). Valores nunca saem daqui."""
    missing, secrets = [], []
    transport = cfg.get("type") or ("stdio" if cfg.get("command") else ("http?" if cfg.get("url") else "?"))
    if transport in ("stdio",):
        cmd = cfg.get("command") or ""
        if cmd and not (os.path.isabs(cmd) and os.access(cmd, os.X_OK)) and not which(cmd):
            missing.append(f"executável {cmd}")
    if transport == "http?":
        missing.append("entrada url sem \"type\": o Claude Code trata como stdio e descarta")
    for section in ("env", "headers"):
        for k, v in (cfg.get(section) or {}).items():
            if SECRET_KEY_RE.search(k):
                secrets.append(k)
                if not v or "__LOCAL__" in str(v):
                    missing.append(f"credencial {k}")
    return transport, missing, sorted(secrets)


def _item(cid, kind, source, name, **kw):
    out = {"id": cid, "kind": kind, "source": source, "name": name, "plugin": None, "description": "",
           "available": True, "missing": [], "mandatory": False, "controllable": True}
    out.update(kw)
    out["available"] = not out["missing"]
    return out


def _mcp_items(servers, source, which):
    out = []
    for name, cfg in sorted((servers or {}).items()):
        if not isinstance(cfg, dict) or not NAME_RE.match(name):
            continue
        transport, missing, secrets = _mcp_requirements(cfg, which)
        out.append(_item(f"mcp:{source}:{name}", "mcp", source, name, transport=transport,
                         missing=missing, secret_keys=secrets, mandatory=(name == HUB_MCP)))
    return out


def _skills_in(base, source, plugin=None, prefix=""):
    out = []
    for d in sorted(glob.glob(os.path.join(base, "*"))):
        name = os.path.basename(d)
        if not os.path.isfile(os.path.join(d, "SKILL.md")) or not NAME_RE.match(name):
            continue
        rt = f"{prefix}{name}"
        cid = f"skill:plugin:{prefix}{name}" if plugin else f"skill:{source}:{name}"
        out.append(_item(cid, "skill", source, rt, plugin=plugin, description=_frontmatter_desc(d),
                         symlink=os.path.islink(d)))
    return out


def _plugin_mcp(path):
    raw = _load(os.path.join(path, ".mcp.json"))
    if raw is None:
        pj = _load(os.path.join(path, ".claude-plugin", "plugin.json"), {}) or {}
        raw = pj.get("mcpServers") if isinstance(pj.get("mcpServers"), dict) else None
    if not isinstance(raw, dict):
        return {}
    return raw.get("mcpServers", raw) if isinstance(raw.get("mcpServers", raw), dict) else {}


def _plugins(config_dir, settings, project_dir, which):
    reg = (_load(os.path.join(config_dir, "plugins", "installed_plugins.json"), {}) or {}).get("plugins", {})
    enabled = settings.get("enabledPlugins") or {}
    items = []
    for pid, installs in sorted(reg.items()):
        installs = installs if isinstance(installs, list) else [installs]
        inst = None
        for x in installs:
            if x.get("scope") == "user" or (project_dir and x.get("projectPath")
                                            and os.path.realpath(x["projectPath"]) == os.path.realpath(project_dir)):
                inst = x
                break
        if not inst or "@" not in pid:
            continue
        path, pname = inst.get("installPath", ""), pid.split("@", 1)[0]
        comps = {"skills": [], "mcp": [], "hooks": os.path.isfile(os.path.join(path, "hooks", "hooks.json")),
                 "agents": len(glob.glob(os.path.join(path, "agents", "*.md"))),
                 "commands": len(glob.glob(os.path.join(path, "commands", "*.md")))}
        sk = _skills_in(os.path.join(path, "skills"), "plugin", plugin=pid, prefix=f"{pname}:")
        mc = []
        for sname, cfg in sorted(_plugin_mcp(path).items()):
            if not isinstance(cfg, dict):
                continue
            transport, missing, secrets = _mcp_requirements(cfg, which)
            rt = f"plugin:{pname}:{sname}"
            mc.append(_item(f"mcp:plugin:{pname}:{sname}", "mcp", "plugin", rt, plugin=pid,
                            transport=transport, missing=missing, secret_keys=secrets))
        comps["skills"] = [s["name"] for s in sk]
        comps["mcp"] = [m["name"] for m in mc]
        items.append(_item(f"plugin:{pid}", "plugin", inst.get("scope", "user"), pid,
                           version=inst.get("version"), enabled_globally=bool(enabled.get(pid)),
                           components=comps))
        items += sk + mc
    return items


def _plugin_items(pid, scope, path, version, enabled, which, source="plugin"):
    pname = pid.split("@", 1)[0]
    sk = _skills_in(os.path.join(path, "skills"), "plugin", plugin=pid, prefix=f"{pname}:")
    mc = []
    for sname, cfg in sorted(_plugin_mcp(path).items()):
        if not isinstance(cfg, dict):
            continue
        transport, missing, secrets = _mcp_requirements(cfg, which)
        mc.append(_item(f"mcp:plugin:{pname}:{sname}", "mcp", "plugin", f"plugin:{pname}:{sname}", plugin=pid,
                        transport=transport, missing=missing, secret_keys=secrets))
    comps = {"skills": [x["name"] for x in sk], "mcp": [x["name"] for x in mc],
             "hooks": os.path.isfile(os.path.join(path, "hooks", "hooks.json")),
             "agents": len(glob.glob(os.path.join(path, "agents", "*.md"))),
             "commands": len(glob.glob(os.path.join(path, "commands", "*.md")))}
    return [_item(f"plugin:{pid}", "plugin", scope, pid, version=version, enabled_globally=enabled,
                  components=comps, origin=source)] + sk + mc


def _synced(config_dir, which):
    """Plugins e skills que a conta do claude.ai sincroniza nesta máquina."""
    out = []
    for acct in sorted(glob.glob(os.path.join(config_dir, "plugins", "synced", "*"))):
        man = _load(os.path.join(acct, "manifest.json"), {}) or {}
        for p in man.get("plugins") or []:
            name, gen = p.get("name"), p.get("generation")
            if not isinstance(name, str) or not NAME_RE.match(name):
                continue
            path = os.path.join(acct, f"{name}~g{gen}") if gen else os.path.join(acct, name)
            if not os.path.isdir(path):
                path = os.path.join(acct, name)
            if not os.path.isdir(path):
                continue
            pj = _load(os.path.join(path, ".claude-plugin", "plugin.json"), {}) or {}
            rt = pj.get("name") if isinstance(pj.get("name"), str) and NAME_RE.match(pj["name"]) else name
            out += _plugin_items(f"{rt}@synced", "synced", path, p.get("version"), True, which, source="claude.ai")
    for acct in sorted(glob.glob(os.path.join(config_dir, "skills", "synced", "*"))):
        for it in _skills_in(acct, "synced"):
            out.append({**it, "name": f"anthropic-skills:{it['name']}",
                        "id": f"skill:synced:{it['name']}"})
    return out


def _global_hooks(settings):
    out = []
    for event, groups in sorted((settings.get("hooks") or {}).items()):
        for g in groups or []:
            for h in g.get("hooks") or []:
                cmd = h.get("command") or ""
                key = hashlib.sha256(f"{event}|{g.get('matcher', '')}|{cmd}".encode()).hexdigest()[:8]
                label = os.path.basename(cmd.split()[0]) if cmd.split() else "?"
                out.append(_item(f"hook:global:{event}:{key}", "hook", "global", f"{event}:{label}",
                                 controllable=False, mandatory=bool(MANDATORY_HOOK_RE.search(cmd)),
                                 description=f"{event} {g.get('matcher', '')}".strip()[:MAX_DESC]))
    return out


def _optional_hooks(defs, which):
    out = []
    for name, h in sorted((defs or {}).items()):
        if not isinstance(h, dict) or not NAME_RE.match(name):
            continue
        cmd = (h.get("command") or "").split()
        missing = []
        if cmd and not which(cmd[0]) and not (os.path.isabs(os.path.expanduser(cmd[0]))
                                             and os.path.exists(os.path.expanduser(cmd[0]))):
            missing.append(f"executável {cmd[0]}")
        out.append(_item(f"hook:optional:{name}", "hook", "optional", name, missing=missing,
                         description=str(h.get("description") or f"{h.get('event')} {h.get('matcher', '')}")[:MAX_DESC]))
    return out


def inventory(config_dir=None, project_dir=None, optional_hooks=None, observed=None, which=shutil.which):
    """Lista de capacidades (dicts) desta conta, vista de project_dir (ou de lugar nenhum)."""
    cdir, cjson = config_paths(config_dir)
    cj = _load(cjson, {}) or {}
    settings = _load(os.path.join(cdir, "settings.json"), {}) or {}
    items = _mcp_items(cj.get("mcpServers"), "user", which)
    if project_dir:
        proj = (cj.get("projects") or {}).get(os.path.realpath(project_dir)) or \
               (cj.get("projects") or {}).get(project_dir) or {}
        items += _mcp_items(proj.get("mcpServers"), "local", which)
        items += _mcp_items((_load(os.path.join(project_dir, ".mcp.json"), {}) or {}).get("mcpServers"),
                            "project", which)
        items += _skills_in(os.path.join(project_dir, ".claude", "skills"), "project")
    items += _skills_in(os.path.join(cdir, "skills"), "user")
    items += _plugins(cdir, settings, project_dir, which)
    items += _synced(cdir, which)
    items += _global_hooks(settings)
    items += _optional_hooks(optional_hooks, which)
    for name in sorted(set((observed or {}).get("claudeai", []))):
        if NAME_RE.match(name):
            items.append(_item(f"mcp:claudeai:{name}", "mcp", "claudeai", name, transport="remote",
                               description="conector do claude.ai (observado na última verificação)"))
    seen, out = set(), []
    for it in items:          # o mesmo id duas vezes = mesma capacidade; fica a primeira
        if it["id"] not in seen:
            seen.add(it["id"])
            out.append(it)
    return out


def local_mcp_config(config_dir, project_dir, name, source):
    """Config de UM servidor como está nesta máquina (com segredos) — só para o modo estrito
    gerar o --mcp-config. Nunca vai para inventário, manifest ou rede."""
    cdir, cjson = config_paths(config_dir)
    cj = _load(cjson, {}) or {}
    if source == "user":
        return (cj.get("mcpServers") or {}).get(name)
    if source == "local" and project_dir:
        proj = (cj.get("projects") or {}).get(os.path.realpath(project_dir)) or {}
        return (proj.get("mcpServers") or {}).get(name)
    if source == "project" and project_dir:
        return ((_load(os.path.join(project_dir, ".mcp.json"), {}) or {}).get("mcpServers") or {}).get(name)
    return None
