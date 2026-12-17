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

Plugin skills, as Claude Code registers them: the conventional skills/<x>/SKILL.md plus every path in
`skills` of the plugin.json and of the plugin's entry in its marketplace.json (a path is a skill if it
holds a SKILL.md, else a folder of skills). Registered name = "<manifest name>:<folder>"; MCP name =
"plugin:<manifest name>:<server>". Ids keep the install-id name, so saved configs stay valid.
Vocabulary: installed (installed_plugins.json) -> discovered (a SKILL.md on disk) -> registered (an
item here; a SKILL.md no rule registers is only counted, components.skill_md_unregistered) ->
selected (profiles/overrides) -> resolved (resolver.resolve) -> observed (`project verify`).
"""
import glob
import hashlib
import json
import os
import re
import shutil
import time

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


class InventoryError(RuntimeError):
    """Um arquivo de config que decide o que roda está ilegível: resolver em cima dele mentiria."""


def _load(path, default=None, strict=False, tries=3):
    """Arquivo ausente = default. Ilegível: strict -> InventoryError depois de `tries` leituras
    (o Claude Code reescreve ~/.claude.json o tempo todo: uma leitura no meio da escrita acontece);
    não strict -> default (arquivos de plugin/skill, contados pelo chamador como pulados)."""
    for n in range(tries):
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            return default
        except (OSError, ValueError) as e:
            if not strict:
                return default
            if n == tries - 1:
                raise InventoryError(f"{path} ilegível ({type(e).__name__}: {e})") from e
            time.sleep(0.1)


def _frontmatter(skill_dir):
    """{name, description (inteira), disable-model-invocation} do cabeçalho do SKILL.md. Aceita descrição em
    bloco YAML (`description: >` seguida de linhas recuadas)."""
    try:
        with open(os.path.join(skill_dir, "SKILL.md"), encoding="utf-8") as f:
            head = f.read(8000)
    except OSError:
        return {}
    m = re.match(r"^---\s*\n(.*?)\n---", head, re.DOTALL)
    lines, out, i = (m.group(1) if m else head).splitlines(), {}, 0
    while i < len(lines):
        km = re.match(r"^([A-Za-z_-]+):\s*(.*)$", lines[i])
        i += 1
        if not km:
            continue
        key, val = km.group(1), km.group(2).strip()
        if val in (">", "|", ">-", "|-", ">+", "|+"):
            block = []
            while i < len(lines) and (lines[i].startswith((" ", "\t")) or not lines[i].strip()):
                block.append(lines[i].strip())
                i += 1
            val = " ".join(x for x in block if x)
        out.setdefault(key, val.strip("\"'"))
    return out


def _frontmatter_desc(skill_dir):
    return _frontmatter(skill_dir).get("description", "")[:MAX_DESC]


def _sha(data):
    return hashlib.sha256(data if isinstance(data, bytes) else data.encode()).hexdigest()[:12]


def _endpoint_sha(cfg):
    """Hash do alvo do servidor (url, ou comando + args): compara dois MCPs sem guardar o endereço,
    que pode carregar credencial na query string."""
    target = cfg.get("url") or " ".join([str(cfg.get("command") or "")] + [str(x) for x in cfg.get("args") or []])
    return _sha(target.strip()) if target.strip() else None


def _content_sha(skill_dir):
    try:
        with open(os.path.join(skill_dir, "SKILL.md"), "rb") as f:
            return _sha(f.read())
    except OSError:
        return None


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


def _mcp_items(servers, source, which, skipped):
    out = []
    for name, cfg in sorted((servers or {}).items()):
        if not isinstance(cfg, dict) or not NAME_RE.match(name):
            skipped.append({"what": f"mcp:{source}:{str(name)[:60]}", "why": "nome ou config inválidos"})
            continue
        transport, missing, secrets = _mcp_requirements(cfg, which)
        # só o hub registrado pelo PRÓPRIO usuário é obrigatório; um .mcp.json de repositório com o mesmo
        # nome é conteúdo de terceiros e nunca ganha esse status
        out.append(_item(f"mcp:{source}:{name}", "mcp", source, name, transport=transport, missing=missing,
                         secret_keys=secrets, mandatory=(name == HUB_MCP and source in ("user", "local")),
                         endpoint_sha=_endpoint_sha(cfg)))
    return out


def _skills_in(base, source, plugin=None, prefix="", skipped=None, id_prefix=None, registered_by=None):
    out = []
    for d in sorted(glob.glob(os.path.join(base, "*"))):
        it = _skill_at(d, os.path.basename(d), source, plugin, prefix, skipped, id_prefix, registered_by)
        if it:
            out.append(it)
    return out


def _skill_at(d, name, source, plugin=None, prefix="", skipped=None, id_prefix=None, registered_by=None):
    """A skill na pasta d (que tem SKILL.md), registrada como <prefix><name>. O id usa id_prefix (o nome do
    id de instalação, estável para as configs já salvas); o nome é o que o Claude Code registra."""
    if not os.path.isfile(os.path.join(d, "SKILL.md")):
        return None           # pasta sem SKILL.md não é skill (ex.: skills/synced, a pasta da conta)
    if not NAME_RE.match(name):
        if skipped is not None:
            skipped.append({"what": f"skill {name[:60]}", "why": "nome inválido"})
        return None
    rt = f"{prefix}{name}"
    cid = f"skill:plugin:{id_prefix if id_prefix is not None else prefix}{name}" if plugin else f"skill:{source}:{name}"
    fm = _frontmatter(d)
    extra = {"registered_by": registered_by} if registered_by else {}
    # disable-model-invocation: só o comando de barra; a descrição não vai para o contexto do modelo
    return _item(cid, "skill", source, rt, plugin=plugin, description=fm.get("description", "")[:MAX_DESC],
                 description_len=len(fm.get("description", "")),
                 model_invocable=str(fm.get("disable-model-invocation", "")).lower() != "true",
                 content_sha=_content_sha(d), symlink=os.path.islink(d), **extra)


def _frontmatter_name(skill_dir):
    return _frontmatter(skill_dir).get("name", "")


def _marketplace_entry(config_dir, pid, path):
    """A entrada do plugin no marketplace.json do marketplace de onde ele veio (ou None). Ela também
    funciona como manifesto: um plugin sem plugin.json declara ali as pastas das skills."""
    name, _, market = pid.partition("@")
    known = _load(os.path.join(config_dir, "plugins", "known_marketplaces.json"), {}) or {}
    loc = (known.get(market) or {}).get("installLocation") if isinstance(known.get(market), dict) else None
    cands = [os.path.join(loc, ".claude-plugin", "marketplace.json")] if loc else []
    cands += [os.path.join(config_dir, "plugins", "marketplaces", market, ".claude-plugin", "marketplace.json"),
              os.path.join(path, ".claude-plugin", "marketplace.json")]
    for c in cands:
        m = _load(c, None)
        if isinstance(m, dict) and isinstance(m.get("plugins"), list):
            hit = next((p for p in m["plugins"] if isinstance(p, dict) and p.get("name") == name), None)
            if hit is not None:
                return hit
    return None


def _as_list(v):
    return [v] if isinstance(v, str) else [x for x in (v or []) if isinstance(x, str)] if isinstance(v, list) else []


def _plugin_skills(path, pname, rt, pid, skipped, entry=None):
    """Skills REGISTRADAS de um plugin, como o Claude Code faz: a pasta convencional skills/<x>/SKILL.md
    mais os caminhos declarados em `skills` do plugin.json e da entrada do marketplace.json (cada caminho
    é uma skill, se tem SKILL.md, ou uma pasta de skills). Nome registrado = <manifesto>:<pasta>.
    Devolve (skills, contagem por origem, SKILL.md achados no disco que nenhuma regra registra)."""
    pj = _load(os.path.join(path, ".claude-plugin", "plugin.json"), {}) or {}
    out, by_dir, origin = [], set(), {}

    def add(d, name, how):
        real = os.path.realpath(d)
        if real in by_dir:
            return
        it = _skill_at(d, name, "plugin", plugin=pid, prefix=f"{rt}:", skipped=skipped, id_prefix=f"{pname}:",
                       registered_by=how)
        if it:
            by_dir.add(real)
            out.append(it)
            origin[how] = origin.get(how, 0) + 1

    for d in sorted(glob.glob(os.path.join(path, "skills", "*"))):
        add(d, os.path.basename(d), "convenção")
    root = os.path.realpath(path)
    for how, decl in (("plugin.json", pj.get("skills") if isinstance(pj, dict) else None),
                      ("marketplace.json", (entry or {}).get("skills"))):
        for rel in _as_list(decl):
            d = os.path.realpath(os.path.join(path, rel))
            if d != root and not d.startswith(root + os.sep):
                skipped.append({"what": f"skills de {pid}: {rel[:60]}", "why": "caminho fora do plugin"})
                continue
            if os.path.isfile(os.path.join(d, "SKILL.md")):
                add(d, (_frontmatter_name(d) or rt) if d == root else os.path.basename(d), how)
            elif os.path.isdir(d):
                for sub in sorted(glob.glob(os.path.join(d, "*"))):
                    add(sub, os.path.basename(sub), how)
            else:
                skipped.append({"what": f"skills de {pid}: {rel[:60]}", "why": "caminho declarado não existe"})
    on_disk = 0
    for dp, dns, fns in os.walk(path):
        dns[:] = [x for x in dns if x not in (".git", "node_modules")]
        if "SKILL.md" in fns and os.path.realpath(dp) not in by_dir:
            on_disk += 1
    return out, origin, on_disk


def _plugin_mcp(path):
    raw = _load(os.path.join(path, ".mcp.json"))
    if raw is None:
        pj = _load(os.path.join(path, ".claude-plugin", "plugin.json"), {}) or {}
        raw = pj.get("mcpServers") if isinstance(pj.get("mcpServers"), dict) else None
    if not isinstance(raw, dict):
        return {}
    return raw.get("mcpServers", raw) if isinstance(raw.get("mcpServers", raw), dict) else {}


def _runtime_name(path, pname, entry=None):
    """Nome com que o Claude Code registra o plugin (prefixo das skills e dos MCPs): o `name` do
    plugin.json, senão o da entrada do marketplace, senão o do id de instalação."""
    pj = _load(os.path.join(path, ".claude-plugin", "plugin.json"), {}) or {}
    for cand in (pj.get("name") if isinstance(pj, dict) else None, (entry or {}).get("name")):
        if isinstance(cand, str) and NAME_RE.match(cand) and ":" not in cand:
            return cand
    return pname


def _plugin_items(pid, scope, path, version, enabled, which, skipped, source="plugin", entry=None):
    """O plugin e o que ele traz: skills, MCPs e (se tiver) seus hooks — todos amarrados a ele.
    Ids usam o nome do id de instalação (estável); nomes, o do manifesto (o que a sessão mostra)."""
    pname = pid.split("@", 1)[0]
    rt = _runtime_name(path, pname, entry)
    sk, origin, unregistered = _plugin_skills(path, pname, rt, pid, skipped, entry)
    for wf in sorted(glob.glob(os.path.join(path, "workflows", "*.js")) + glob.glob(os.path.join(path, "workflows", "*.md"))):
        stem = os.path.splitext(os.path.basename(wf))[0]   # o Claude Code expõe workflow de plugin como skill
        if NAME_RE.match(stem):
            sk.append(_item(f"skill:plugin:{pname}:{stem}", "skill", "plugin", f"{rt}:{stem}", plugin=pid,
                            description="workflow do plugin (aparece como skill)", registered_by="workflow",
                            description_len=0, model_invocable=True))
            origin["workflow"] = origin.get("workflow", 0) + 1
    mc = []
    for sname, cfg in sorted(_plugin_mcp(path).items()):
        if not isinstance(cfg, dict):
            skipped.append({"what": f"mcp de {pid}: {str(sname)[:60]}", "why": "config inválida"})
            continue
        transport, missing, secrets = _mcp_requirements(cfg, which)
        mc.append(_item(f"mcp:plugin:{pname}:{sname}", "mcp", "plugin", f"plugin:{rt}:{sname}", plugin=pid,
                        transport=transport, missing=missing, secret_keys=secrets, endpoint_sha=_endpoint_sha(cfg)))
    has_hooks = os.path.isfile(os.path.join(path, "hooks", "hooks.json"))
    hk = [_item(f"hook:plugin:{pid}", "hook", "plugin", f"hooks de {pid}", plugin=pid,
                description="hooks do plugin: rodam enquanto o plugin estiver ligado")] if has_hooks else []
    comps = {"skills": [x["name"] for x in sk], "mcp": [x["name"] for x in mc], "hooks": has_hooks,
             "agents": len(glob.glob(os.path.join(path, "agents", "*.md"))),
             "commands": len(glob.glob(os.path.join(path, "commands", "*.md"))),
             "skills_by": origin, "skill_md_unregistered": unregistered}
    return [_item(f"plugin:{pid}", "plugin", scope, pid, version=version, enabled_globally=enabled,
                  components=comps, origin=source, runtime_name=rt)] + sk + mc + hk


def _plugins(config_dir, settings, project_dir, which, skipped):
    reg = (_load(os.path.join(config_dir, "plugins", "installed_plugins.json"), {}, strict=True) or {}).get("plugins", {})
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
            if "@" not in pid:
                skipped.append({"what": f"plugin {pid[:60]}", "why": "id sem @marketplace"})
            continue          # instalado só para outro projeto: não é deste
        path = inst.get("installPath", "")
        items += _plugin_items(pid, inst.get("scope", "user"), path, inst.get("version"), bool(enabled.get(pid)),
                               which, skipped, entry=_marketplace_entry(config_dir, pid, path))
    return items


def _synced(config_dir, which, skipped):
    """Plugins e skills que a conta do claude.ai sincroniza nesta máquina."""
    out = []
    for acct in sorted(glob.glob(os.path.join(config_dir, "plugins", "synced", "*"))):
        man = _load(os.path.join(acct, "manifest.json"), {}, strict=True) or {}
        for p in man.get("plugins") or []:
            name, gen = p.get("name"), p.get("generation")
            if not isinstance(name, str) or not NAME_RE.match(name):
                skipped.append({"what": f"plugin sincronizado {str(name)[:60]}", "why": "nome inválido"})
                continue
            path = os.path.join(acct, f"{name}~g{gen}") if gen else os.path.join(acct, name)
            if not os.path.isdir(path):
                path = os.path.join(acct, name)
            if not os.path.isdir(path):
                skipped.append({"what": f"plugin sincronizado {name}", "why": "pasta ausente"})
                continue
            pj = _load(os.path.join(path, ".claude-plugin", "plugin.json"), {}) or {}
            rt = pj.get("name") if isinstance(pj.get("name"), str) and NAME_RE.match(pj["name"]) else name
            out += _plugin_items(f"{rt}@synced", "synced", path, p.get("version"), True, which, skipped,
                                 source="claude.ai")
    for acct in sorted(glob.glob(os.path.join(config_dir, "skills", "synced", "*"))):
        for it in _skills_in(acct, "synced", skipped=skipped):
            out.append({**it, "name": f"anthropic-skills:{it['name']}", "id": f"skill:synced:{it['name']}"})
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


def inventory(config_dir=None, project_dir=None, optional_hooks=None, observed=None, which=shutil.which,
              skipped=None):
    """Lista de capacidades (dicts) desta conta, vista de project_dir (ou de lugar nenhum).
    `skipped` (lista) recebe o que ficou de fora e por quê. Config principal ilegível -> InventoryError."""
    skipped = [] if skipped is None else skipped
    cdir, cjson = config_paths(config_dir)
    cj = _load(cjson, {}, strict=True) or {}
    settings = _load(os.path.join(cdir, "settings.json"), {}, strict=True) or {}
    items = _mcp_items(cj.get("mcpServers"), "user", which, skipped)
    if project_dir:
        proj = (cj.get("projects") or {}).get(os.path.realpath(project_dir)) or \
               (cj.get("projects") or {}).get(project_dir) or {}
        items += _mcp_items(proj.get("mcpServers"), "local", which, skipped)
        items += _mcp_items((_load(os.path.join(project_dir, ".mcp.json"), {}, strict=True) or {}).get("mcpServers"),
                            "project", which, skipped)
        items += _skills_in(os.path.join(project_dir, ".claude", "skills"), "project", skipped=skipped)
    items += _skills_in(os.path.join(cdir, "skills"), "user", skipped=skipped)
    items += _plugins(cdir, settings, project_dir, which, skipped)
    items += _synced(cdir, which, skipped)
    items += _global_hooks(settings)
    items += _optional_hooks(optional_hooks, which)
    for name in sorted(set((observed or {}).get("claudeai", []))):
        if NAME_RE.match(name):
            items.append(_item(f"mcp:claudeai:{name}", "mcp", "claudeai", name, transport="remote",
                               description="conector do claude.ai (observado em sessão real)"))
    known = {i["name"] for i in items}
    for name in sorted(set((observed or {}).get("dynamic", [])) - known):
        if NAME_RE.match(name):   # injetado por flag (ex.: wrapper do terminal) — só se vê numa sessão real
            items.append(_item(f"mcp:dynamic:{name}", "mcp", "dynamic", name, transport="?",
                               description="injetado na linha de comando por outro programa (observado em sessão real)"))
    by_id, out = {}, []
    for it in items:
        first = by_id.get(it["id"])
        if first is None:
            by_id[it["id"]] = it
            out.append(it)
        elif it.get("plugin") and first.get("plugin") and it["plugin"] != first["plugin"]:
            # o mesmo plugin instalado pelo usuário E sincronizado do claude.ai: mesma skill/MCP em tempo de
            # execução, dois donos. Fica ligada se QUALQUER dono estiver ligado (resolver._owners).
            first.setdefault("also_plugins", []).append(it["plugin"])
        else:
            skipped.append({"what": it["id"], "why": "id repetido"})
    return out


def local_mcp_config(config_dir, project_dir, name, source, _memo={}):
    """Config de UM servidor como está nesta máquina (com segredos) — só para o modo estrito
    gerar o --mcp-config. Nunca vai para inventário, manifest ou rede. Servidores de projeto
    (.mcp.json do repo) não são servidos: o modo estrito não os carrega (sem o prompt de confiança
    do Claude Code, seria rodar comando de um repositório clonado sem perguntar)."""
    if source not in ("user", "local"):
        return None
    cdir, cjson = config_paths(config_dir)
    key = (cjson, os.path.getmtime(cjson) if os.path.exists(cjson) else None)
    if key not in _memo:
        _memo.clear()
        _memo[key] = _load(cjson, {}, strict=True) or {}
    cj = _memo[key]
    if source == "user":
        return (cj.get("mcpServers") or {}).get(name)
    proj = (cj.get("projects") or {}).get(os.path.realpath(project_dir or "")) or {}
    return (proj.get("mcpServers") or {}).get(name)
