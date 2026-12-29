#!/usr/bin/env python3
"""
agent-memory-hub — sync skills across machines, installing only what the dashboard approved.

Phase 1 of config sync (sql/11-config-sync.sql). A target is one Claude Code account on one
machine: the default config (~/.claude) is "<hostname>"; every other config dir
(CLAUDE_CONFIG_DIR, e.g. ~/.claude-work) is "<hostname>:<profile>", approved separately.
Each run, for every target on this machine:
  1. publish: every skill in ~/.claude/skills goes to config_items (new or changed). Having
     a skill locally counts as approval for this machine.
  2. register: items this machine has never seen get a 'pending' assignment, so they show
     up in the dashboard's Sync tab for approval.
  3. install: items 'approved' for the target are written to its skills folder; for the
     default account also linked from ~/.agents/skills/<name> (Codex; Cursor reads both
     ~/.claude/skills and ~/.agents/skills). Anything overwritten is backed up first.
  4. reject: an item turned 'rejected' after the sync installed it is moved to backups.

Edited on two machines since the last sync: the newer one wins and the other version is
backed up, never lost. A skill that is a symlink (managed by its own git repo) is
published but never overwritten. Names and file paths from the database are validated
so nothing can be written outside the skills folder.

Usage:  python3 scripts/config_sync.py [--dry-run]     (also: amh sync, nightly, amh import)
Config (env or ../.env): SUPABASE_URL, SUPABASE_SECRET_KEY, SKILLS_DIR, AGENTS_SKILLS_DIR.
"""
import hashlib
import json
import os
import re
import shutil
import socket
import sys
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)
from memory_client import ENV  # noqa: E402
from store import get_store, missing_config  # noqa: E402
from store.timefmt import parse_ts  # noqa: E402

BACKUP_DIR = os.path.join(REPO, "backups", "skills")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
SKIP = {"synced"}                    # skills sincronizadas pelo claude.ai: geridas por ele
MAX_FILE = 256 * 1024


def _env(k, default):
    return os.path.expanduser(os.environ.get(k) or ENV.get(k) or default)


SKILLS_DIR = _env("SKILLS_DIR", "~/.claude/skills")
AGENTS_DIR = _env("AGENTS_SKILLS_DIR", "~/.agents/skills")


def extra_claude_dirs():
    """Pastas de skills de OUTRAS configs do Claude Code (CLAUDE_CONFIG_DIR, ex. ~/.claude-work
    de uma 2a conta). Cada config lê só a própria pasta, então a skill instalada também
    precisa de um link lá. CLAUDE_EXTRA_SKILL_DIRS (separadas por ':') sobrepõe a detecção."""
    raw = os.environ.get("CLAUDE_EXTRA_SKILL_DIRS")
    if raw is None:
        raw = ENV.get("CLAUDE_EXTRA_SKILL_DIRS")
    if raw is not None:                     # "" desliga: nenhuma pasta extra
        dirs = [os.path.expanduser(d) for d in raw.split(":") if d.strip()]
    else:
        home = os.path.expanduser("~")
        dirs = [os.path.join(home, d, "skills") for d in sorted(os.listdir(home))
                if d.startswith(".claude-") and os.path.isfile(os.path.join(home, d, "settings.json"))]
    primary = os.path.realpath(SKILLS_DIR)
    return [d for d in dirs if os.path.realpath(d) != primary]


# ---- arquivos de uma skill -------------------------------------------------------------
def read_skill(path):
    """{relpath: texto} da skill (só texto, sem .git), ou None se não for skill válida."""
    root = os.path.realpath(path)
    if not os.path.isfile(os.path.join(root, "SKILL.md")):
        return None
    files = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        for fn in filenames:
            if fn.startswith("."):
                continue
            full = os.path.join(dirpath, fn)
            data = open(full, "rb").read()
            if b"\0" in data[:4096] or len(data) > MAX_FILE:
                continue                       # binário/grande: fase 1 só sincroniza texto
            files[os.path.relpath(full, root)] = data.decode("utf-8", errors="replace")
    return files


def files_hash(files):
    return hashlib.sha256(json.dumps(files, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def safe_relpath(rel):
    """Caminho relativo seguro (sem absoluto, sem '..')."""
    norm = os.path.normpath(rel)
    return not (os.path.isabs(rel) or norm.startswith("..") or "/../" in f"/{norm}/")


def targets(machine):
    """[(id, pasta, padrão?)]: a conta padrão (~/.claude) usa o hostname; cada outra config do
    Claude Code (ex. ~/.claude-work) é o alvo '<host>:<perfil>', aprovado à parte no dashboard."""
    out = [(machine, SKILLS_DIR, True)]
    for d in extra_claude_dirs():
        profile = os.path.basename(os.path.dirname(os.path.normpath(d))).lstrip(".")
        profile = profile[len("claude-"):] if profile.startswith("claude-") else profile
        out.append((f"{machine}:{profile}", d, False))
    return out


def managed_link(base, name):
    """Link deixado pelo sync anterior (aponta para dentro de SKILLS_DIR) na pasta de outra conta."""
    p = os.path.join(base, name)
    return os.path.islink(p) and os.path.realpath(p).startswith(os.path.realpath(SKILLS_DIR) + os.sep)


def local_skills(base=None):
    """Skills em base (padrão: SKILLS_DIR). Na pasta de outra conta, um link do sync anterior
    não conta como presença: a aprovação é por conta, não herdada da conta padrão."""
    base = base or SKILLS_DIR
    out = {}
    if not os.path.isdir(base):
        return out
    primary = os.path.realpath(base) == os.path.realpath(SKILLS_DIR)
    for name in sorted(os.listdir(base)):
        path = os.path.join(base, name)
        if name in SKIP or name.startswith(".") or not NAME_RE.match(name) or not os.path.isdir(path):
            continue
        if not primary and managed_link(base, name):
            continue
        files = read_skill(path)
        if files:
            out[name] = {"files": files, "hash": files_hash(files), "link": os.path.islink(path),
                         "mtime": max(os.path.getmtime(os.path.join(os.path.realpath(path), f)) for f in files)}
    return out


# ---- instalação ------------------------------------------------------------------------
def _stamp():
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def backup(path, label):
    os.makedirs(BACKUP_DIR, exist_ok=True)
    dest = os.path.join(BACKUP_DIR, f"{os.path.basename(path)}-{label}-{_stamp()}")
    shutil.move(path, dest)
    return dest


def write_skill(name, files, dry=False, base=None):
    """Instala em base/name (padrão SKILLS_DIR; backup do que existir). Na conta padrão, liga
    também ~/.agents/skills/name (Codex)."""
    base = base or SKILLS_DIR
    if not NAME_RE.match(name) or not all(safe_relpath(r) for r in files):
        raise ValueError(f"nome ou caminho inseguro em {name!r}")
    target = os.path.join(base, name)
    primary = os.path.realpath(base) == os.path.realpath(SKILLS_DIR)
    if os.path.islink(target) and (primary or not managed_link(base, name)):
        return "link (gerida por repo; não sobrescrita)"
    if dry:
        return "instalaria"
    if os.path.islink(target):
        os.unlink(target)                  # link do sync anterior: vira cópia própria da conta
    tmp = f"{target}.sync-tmp"
    if os.path.exists(tmp):
        shutil.rmtree(tmp)
    for rel, text in files.items():
        full = os.path.join(tmp, rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w") as f:
            f.write(text)
    if os.path.exists(target):
        backup(target, "antes-do-sync")
    os.makedirs(base, exist_ok=True)
    os.rename(tmp, target)
    if primary:
        link_into(AGENTS_DIR, name)
    return "instalada"


def link_into(base, name):
    """base/<name> -> SKILLS_DIR/<name>. Uma cópia solta antiga ali vai para backup e vira link
    (senão o Codex usaria uma versão defasada). Links existentes ficam."""
    link = os.path.join(base, name)
    if os.path.islink(link):
        return None
    src = os.path.join(SKILLS_DIR, name)
    if os.path.islink(src) and os.path.realpath(src) == os.path.realpath(link):
        return None                        # a skill mora aqui (ex. Orca) e ~/.claude só aponta: não é cópia
    replaced = None
    if os.path.isdir(link):
        replaced = backup(link, "copia-antiga")
    elif os.path.lexists(link):
        return None
    os.makedirs(base, exist_ok=True)
    os.symlink(os.path.join(SKILLS_DIR, name), link)
    return replaced


# ---- hub (store) -----------------------------------------------------------------------
def _store():
    return get_store()


def set_assignment(item_id, machine, **fields):
    _store().set_assignment(item_id, machine, **fields)


def now_iso():
    return datetime.now(timezone.utc).isoformat()


# ---- decisão por skill (puro, testável) ------------------------------------------------
def decide(local, item, assignment):
    """O que fazer com uma skill. local/item/assignment podem ser None.
    Retorna 'publish' | 'update' | 'install' | 'conflict-local' | 'conflict-remote' |
    'uninstall' | 'noop'."""
    status = (assignment or {}).get("status")
    base = (assignment or {}).get("installed_hash")
    if status == "rejected":
        return "uninstall" if (base and local and not local.get("link")) else "noop"
    if item is None:
        return "publish" if local else "noop"
    if local is None:
        return "install" if status == "approved" else "noop"
    if local["hash"] == item["hash"]:
        return "noop"
    local_changed, remote_changed = local["hash"] != base, item["hash"] != base
    if local_changed and not remote_changed:
        return "update"
    if remote_changed and not local_changed:
        return "install" if status == "approved" else "noop"
    # as duas mudaram (ou nunca sincronizou): a mais recente vence
    remote_ts = parse_ts(item["updated_at"]).timestamp()
    return "conflict-local" if local["mtime"] >= remote_ts else "conflict-remote"


def sync_target(target, base, primary, dry, note):
    """Um alvo (conta): publica o que existe ali e instala o que está aprovado PARA ELE."""
    items = {i["name"]: i for i in _store().config_items(["skill"])}
    mine = _store().assignments(target)
    if not primary and not dry and os.path.isdir(base):
        for name in sorted(os.listdir(base)):     # links do sync anterior sem aprovação desta conta
            item = items.get(name)
            approved = item and (mine.get(item["id"]) or {}).get("status") == "approved"
            if managed_link(base, name) and not approved:
                os.unlink(os.path.join(base, name))
                note("link removido (aprove por conta)", name)
    local = local_skills(base)
    for name in sorted(set(local) | set(items)):
        loc, item = local.get(name), items.get(name)
        a = mine.get(item["id"]) if item else None
        action = decide(loc, item, a)
        if action in ("publish", "update", "conflict-local"):
            if action == "conflict-local" and not dry:
                os.makedirs(BACKUP_DIR, exist_ok=True)
                with open(os.path.join(BACKUP_DIR, f"{name}-remota-{_stamp()}.json"), "w") as f:
                    json.dump(item["files"], f, ensure_ascii=False, indent=1)
            if not dry:
                body = {"kind": "skill", "name": name, "files": loc["files"], "hash": loc["hash"],
                        "source_machine": target, "updated_at": now_iso()}
                if item:
                    _store().update_config_item(item["id"], body)
                    item_id = item["id"]
                else:
                    item_id = _store().create_config_item(body)
                set_assignment(item_id, target, status="approved", installed_hash=loc["hash"],
                               decided_at=now_iso(), installed_at=now_iso())
            note({"publish": "publicada", "update": "atualizada no hub",
                  "conflict-local": "conflito: local venceu (remota em backup)"}[action], name)
        elif action in ("install", "conflict-remote"):
            result = write_skill(name, item["files"], dry, base)
            if not dry and not result.startswith("link"):
                set_assignment(item["id"], target, status="approved", installed_hash=item["hash"],
                               installed_at=now_iso())
            note("conflito: hub venceu (local em backup)" if action == "conflict-remote" else result, name)
        elif action == "uninstall":
            if not dry:
                path = os.path.join(base, name)
                if os.path.isdir(path) and not os.path.islink(path):
                    backup(path, "rejeitada")
                link = os.path.join(AGENTS_DIR, name)
                if primary and os.path.islink(link):
                    os.unlink(link)
                set_assignment(item["id"], target, installed_hash=None)
            note("removida (rejeitada; em backup)", name)
        else:   # noop: registra o alvo e, na conta padrão, garante o link do Codex
            if item and a is None:
                if not dry:
                    if loc:   # mesma versão já existe aqui: estar aqui é a aprovação
                        set_assignment(item["id"], target, status="approved", installed_hash=loc["hash"],
                                       decided_at=now_iso(), installed_at=now_iso())
                    else:
                        set_assignment(item["id"], target, status="pending")
                note("registrada (já existia aqui)" if loc else "pendente de aprovação", name)
            if primary and loc and (not a or a.get("status") != "rejected") and not dry:
                if link_into(AGENTS_DIR, name):
                    note("cópia antiga no ~/.agents trocada por link (backup)", name)
    return len(local), len(items)


LOCK_PATH = os.path.join(REPO, ".sync.lock")
GUARD_PATH = os.path.join(REPO, "guard.json")


def _reset_others(item_id, target):
    """Mudança de conteúdo em MCP/guard: quem tinha aprovado volta a 'pending' (mantém o que
    instalou até aprovar de novo)."""
    _store().reset_other_approvals(item_id, target, "mudou na origem: aprove de novo")


def _publish(kind, name, files, target, item):
    """Cria ou atualiza o item a partir deste alvo (origem) e marca o alvo como instalado."""
    import settings_sync as ss
    h = ss.item_hash(files)
    body = {"kind": kind, "name": name, "files": files, "hash": h, "source_machine": target,
            "updated_at": now_iso(), "retired_at": None}
    if item:
        _store().update_config_item(item["id"], body)
        _reset_others(item["id"], target)
        item_id = item["id"]
    else:
        item_id = _store().create_config_item(body)
    set_assignment(item_id, target, status="approved", installed_hash=h,
                   decided_at=now_iso(), installed_at=now_iso(), note=None)


def sync_mcp_target(target, tool, path, env, dry, note):
    """Fase 3: servidores MCP de uma ferramenta/conta (ver mcp_sync.py)."""
    import mcp_sync as ms
    import settings_sync as ss
    try:
        servers = ms.read_servers(tool, path)
    except Exception as e:
        note("config ilegível; não mexi", f"{path}: {e}")
        return 0
    local = {}
    for name, cfg in servers.items():
        if isinstance(cfg, dict) and ms.syncable(name, cfg):
            iname, files = ms.to_item(tool, name, cfg)
            local[iname] = (name, files)
    items = {i["name"]: i for i in _store().config_items(["mcp"], name_prefix=tool + ":")}
    mine = _store().assignments(target)
    for iname, (name, files) in local.items():
        item, h = items.get(iname), ss.item_hash(files)
        a = mine.get(item["id"]) if item else None
        if item is None or (item["hash"] != h and item["source_machine"] == target):
            if not dry:
                _publish("mcp", iname, files, target, item)
            note("mcp publicado" if item is None else "mcp atualizado (outros voltam a pendente)", name)
        elif a is None and item["hash"] == h:
            if not dry:                       # mesma config já existe aqui: é a aprovação
                set_assignment(item["id"], target, status="approved", installed_hash=h,
                               decided_at=now_iso(), installed_at=now_iso())
        elif a is None:                       # versão própria diferente: nunca sobrescreve sozinho
            if not dry:
                set_assignment(item["id"], target, status="pending",
                               note="esta conta/máquina tem versão própria; aprovar substitui")
            note("mcp com versão própria (pendente)", name)
    for iname, item in items.items():
        a = mine.get(item["id"])
        name = item["files"]["name"]
        present, status = iname in local, (a or {}).get("status")
        if item["source_machine"] == target and not present and not item.get("retired_at"):
            if not dry:
                _store().update_config_item(item["id"], {"retired_at": now_iso()})
            note("removido na origem", name)
        if status == "approved" and (a or {}).get("installed_hash") != item["hash"] and item["source_machine"] != target:
            cfg, why = ms.resolve_for_target(item["files"], servers.get(name))
            if why:
                if not dry:
                    set_assignment(item["id"], target, note=why)
                note("mcp não instalado", f"{name} ({why})")
                continue
            if not dry:
                try:
                    if present:
                        ms.uninstall(tool, path, env, name, SETTINGS_BACKUP_DIR)
                    ms.install(tool, path, env, name, cfg, SETTINGS_BACKUP_DIR)
                    set_assignment(item["id"], target, installed_hash=item["hash"], installed_at=now_iso(), note=None)
                except Exception as e:
                    set_assignment(item["id"], target, note=f"falhou ao instalar: {e}"[:300])
                    note("mcp falhou", f"{name}: {e}")
                    continue
            note("mcp instalado", name)
        elif status == "rejected" and present and (a or {}).get("installed_hash"):
            if not dry:
                ms.uninstall(tool, path, env, name, SETTINGS_BACKUP_DIR)
                set_assignment(item["id"], target, installed_hash=None, note=None)
            note("mcp removido (rejeitado)", name)
        elif a is None and not present:
            if not dry:
                set_assignment(item["id"], target, status="pending")
            note("mcp pendente de aprovação", name)
    return len(local)


def sync_plugin_target(target, config_dir, cli_dir, dry, note):
    """Plugins do Claude Code de uma conta (ver plugin_sync.py). Instalado aqui = aprovado aqui;
    nas outras contas fica pendente até aprovar no dashboard."""
    import plugin_sync as ps
    import settings_sync as ss
    try:
        installed = ps.list_installed(cli_dir)
        markets = ps.known_marketplaces(config_dir)
    except Exception as e:
        note("lista de plugins ilegível; não mexi", f"{target}: {e}"[:300])
        return 0
    local = dict(ps.to_item(pid, markets) for pid in installed)
    items = {i["name"]: i for i in _store().config_items(["plugin"], name_prefix=ps.TOOL + ":")}
    mine = _store().assignments(target)
    for iname, files in local.items():
        item, h = items.get(iname), ss.item_hash(files)
        if item is None or (item["hash"] != h and item["source_machine"] == target):
            if not dry:
                _publish("plugin", iname, files, target, item)
            note("plugin publicado" if item is None else "plugin atualizado (outros voltam a pendente)", files["id"])
            continue
        if item.get("retired_at") and item["source_machine"] == target and not dry:
            _store().update_config_item(item["id"], {"retired_at": None})
        if mine.get(item["id"]) is None and not dry:     # já instalado aqui: é a aprovação
            set_assignment(item["id"], target, status="approved", installed_hash=item["hash"],
                           decided_at=now_iso(), installed_at=now_iso())
    for iname, item in items.items():
        a = mine.get(item["id"])
        pid = item["files"]["id"]
        present, status = iname in local, (a or {}).get("status")
        if item["source_machine"] == target and not present and not item.get("retired_at"):
            if not dry:
                _store().update_config_item(item["id"], {"retired_at": now_iso()})
            note("removido na origem", pid)
        if status == "approved" and not present:
            add_arg, why = ps.resolve_for_target(item["files"], markets)
            if why:
                if not dry:
                    set_assignment(item["id"], target, note=why)
                note("plugin não instalado", f"{pid} ({why})")
                continue
            if not dry:
                try:
                    ps.install(cli_dir, item["files"], add_arg)
                except Exception as e:
                    set_assignment(item["id"], target, note=f"falhou ao instalar: {e}"[:300])
                    note("plugin falhou", f"{pid}: {e}"[:300])
                    continue
                set_assignment(item["id"], target, installed_hash=item["hash"], installed_at=now_iso(), note=None)
            note("plugin instalado", pid)
        elif status == "rejected" and present and (a or {}).get("installed_hash"):
            if not dry:
                try:
                    ps.uninstall(cli_dir, pid)
                except Exception as e:
                    set_assignment(item["id"], target, note=f"falhou ao remover: {e}"[:300])
                    note("plugin falhou", f"{pid}: {e}"[:300])
                    continue
                set_assignment(item["id"], target, installed_hash=None, note=None)
            note("plugin removido (rejeitado)", pid)
        elif a is None and not present and not item.get("retired_at"):
            if not dry:
                set_assignment(item["id"], target, status="pending")
            note("plugin pendente de aprovação", pid)
    return len(local)


def sync_guard(machine, dry, note):
    """Fase 3: a política do guard (guard.json, fora do git). Publica a desta máquina como
    'guard:<host>'; instala a política de outra máquina quando aprovada para esta."""
    import settings_sync as ss
    items = {i["name"]: i for i in _store().config_items(["guard"])}
    mine = _store().assignments(machine)
    local = open(GUARD_PATH).read() if os.path.exists(GUARD_PATH) else None
    local_files = {"guard.json": local} if local is not None else None
    local_h = ss.item_hash(local_files) if local_files else None
    adopted = [i for i in items.values() if i["source_machine"] != machine
               and (mine.get(i["id"]) or {}).get("status") == "approved"]
    own_name = f"guard:{machine}"
    # a política daqui só é "própria" se não for cópia de uma adotada
    if local_files and not any(i["hash"] == local_h for i in adopted):
        own = items.get(own_name)
        if not own or own["hash"] != local_h:
            if not dry:
                _publish("guard", own_name, local_files, machine, own)
            note("política publicada" if not own else "política atualizada (outros voltam a pendente)", own_name)
    for i in items.values():
        if i["source_machine"] != machine and i["id"] not in mine and not dry:
            set_assignment(i["id"], machine, status="pending")
            note("política pendente de aprovação", i["name"])
    if adopted:
        chosen = max(adopted, key=lambda i: (mine[i["id"]].get("decided_at") or ""))
        if mine[chosen["id"]].get("installed_hash") != chosen["hash"] or local_h != chosen["hash"]:
            if not dry:
                ss.backup_and_write_text(GUARD_PATH, chosen["files"]["guard.json"], SETTINGS_BACKUP_DIR)
                set_assignment(chosen["id"], machine, installed_hash=chosen["hash"], installed_at=now_iso(), note=None)
            note("política instalada", chosen["name"])
SETTINGS_BACKUP_DIR = os.path.join(REPO, "backups", "settings")


def _short(name, files):
    if files.get("rule"):
        return files["rule"]
    return f"{files.get('event')}: {' '.join(files.get('command', '').split())[:50]}"


def _republish_hook(item, files, h, target):
    """A origem tem outra versão dos scripts do hook (o comando é o mesmo: o nome o fixa).
    Item antigo, de antes dos scripts viajarem: só ganha os scripts, e quem já tinha o hook
    instalado continua alinhado (sem re-aprovação). Script editado: as outras máquinas voltam
    a 'pending' e só recebem a versão nova quando aprovarem de novo."""
    if "scripts" not in item["files"]:
        _store().update_config_item(item["id"], {"files": files, "hash": h, "updated_at": now_iso()})
        for a in _store().all_assignments():
            if a["item_id"] == item["id"] and a.get("installed_hash") == item["hash"]:
                set_assignment(item["id"], a["machine"], installed_hash=h)
    else:
        _publish("hook", item["name"], files, target, item)


def _install_scripts(item, target, dry, note):
    """Grava os scripts que vêm com o hook. False (com nota) se algum caminho for inválido."""
    import settings_sync as ss
    try:
        written = ss.write_scripts(item["files"].get("scripts"), SETTINGS_BACKUP_DIR, dry=dry)
    except (ValueError, OSError) as e:
        if not dry:
            set_assignment(item["id"], target, note=f"script não gravado: {e}")
        note("não instalado (script inválido)", _short(item["name"], item["files"]))
        return False
    for ref in written:
        note("script gravado", ref.replace(ss.HOME_TOKEN, "~"))
    return True


def sync_settings_target(target, tool, path, shape, dry, note):
    """Fase 2: hooks e permissões de UM arquivo de configuração (ver settings_sync.py)."""
    import settings_sync as ss
    try:
        cfg = json.load(open(path)) if os.path.exists(path) else {}
    except ValueError:
        note("arquivo inválido; não mexi", path)
        return 0
    local = ss.local_items(cfg, tool, shape)
    items = {i["name"]: i for i in _store().config_items(["hook", "permission"], name_prefix=tool + ":")}
    mine = _store().assignments(target)
    dirty = False
    for name, (kind, files) in local.items():               # o que existe aqui
        item, h = items.get(name), ss.item_hash(files)
        if item is None:
            if not dry:
                body = {"kind": kind, "name": name, "files": files, "hash": h,
                        "source_machine": target, "updated_at": now_iso()}
                new_id = _store().create_config_item(body)
                set_assignment(new_id, target, status="approved", installed_hash=h,
                               decided_at=now_iso(), installed_at=now_iso())
            note(f"{kind} publicado", _short(name, files))
            continue
        if item.get("retired_at") and item["source_machine"] == target and not dry:
            _store().update_config_item(item["id"], {"retired_at": None})
        if item["source_machine"] == target and h != item["hash"]:   # script do hook mudou aqui
            if not dry:
                _republish_hook(item, files, h, target)
            note("script do hook atualizado", _short(name, files))
        if mine.get(item["id"]) is None and not dry:          # já existia aqui: é a aprovação
            set_assignment(item["id"], target, status="approved", installed_hash=item["hash"],
                           decided_at=now_iso(), installed_at=now_iso())
    for name, item in items.items():
        a, files, kind = mine.get(item["id"]), item["files"], item["kind"]
        present, status = name in local, (mine.get(item["id"]) or {}).get("status")
        retired = bool(item.get("retired_at"))
        if item["source_machine"] == target and not present and not retired:
            if not dry:
                _store().update_config_item(item["id"], {"retired_at": now_iso()})
            note("removido na origem", _short(name, files))
            retired = True
        if retired and not present:
            continue          # removido na origem: não reinstala nem pede aprovação
        if status == "approved" and not present:
            if kind == "hook" and not shape:
                continue
            scripts = files.get("scripts") or {}
            miss = ss.missing_deps(files["command"], provided=scripts) if kind == "hook" else []
            if miss:
                if not dry:
                    set_assignment(item["id"], target, note=f"falta dependência: {', '.join(miss)}")
                note("não instalado (falta dependência)", _short(name, files))
                continue
            if not _install_scripts(item, target, dry, note):
                continue
            dirty |= ss.apply_item(cfg, shape, kind, files, install=True)
            if not dry:
                set_assignment(item["id"], target, installed_hash=item["hash"], installed_at=now_iso(),
                               note="Codex: aprovar em /hooks" if tool == "codex" and kind == "hook" else None)
            note(f"{kind} instalado", _short(name, files))
        elif (status == "approved" and present and kind == "hook" and files.get("scripts")
              and item["source_machine"] != target and (a or {}).get("installed_hash")
              and a["installed_hash"] != item["hash"]):
            # a origem mudou o script e esta máquina aprovou de novo: grava a versão nova
            if _install_scripts(item, target, dry, note) and not dry:
                set_assignment(item["id"], target, installed_hash=item["hash"], installed_at=now_iso())
        elif status == "rejected" and present and (a or {}).get("installed_hash"):
            dirty |= ss.apply_item(cfg, shape, kind, files, install=False)
            if not dry:
                set_assignment(item["id"], target, installed_hash=None, note=None)
            note(f"{kind} removido (rejeitado)", _short(name, files))
        elif a is None and not present:
            if not dry:
                set_assignment(item["id"], target, status="pending")
            note(f"{kind} pendente de aprovação", _short(name, files))
    if dirty and not dry:
        ss.backup_and_write(path, cfg, SETTINGS_BACKUP_DIR)
    return len(local)


def main(argv):
    dry = "--dry-run" in argv
    if not _store().configured:
        print(f"ERRO: faltam no .env: {', '.join(missing_config())}", file=sys.stderr)
        return 1
    import fcntl
    lock = open(LOCK_PATH, "w")
    try:   # nightly, amh sync e abertura de sessão podem coincidir: só um mexe nas pastas
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("outro sync já está rodando; nada a fazer")
        return 0
    if not sys.stdout.isatty():   # no hooks/sync.log, separa as execuções
        print(f"--- {now_iso()[:19]} ---")
    for target, base, primary in targets(socket.gethostname()):
        report = {}
        n_local, n_hub = sync_target(target, base, primary, dry,
                                     lambda action, name: report.setdefault(action, []).append(name))
        for action, names in report.items():
            print(f"  {action}: {', '.join(names)}")
        print(f"{'(dry-run) ' if dry else ''}skills [{target}]: {n_local} local, {n_hub} no hub")
    import settings_sync as ss
    for target, tool, path, shape in ss.settings_targets(socket.gethostname(), targets(socket.gethostname())):
        report = {}

        def note(action, name, report=report):
            report.setdefault(action, []).append(name)

        n_local = sync_settings_target(target, tool, path, shape, dry, note)
        for action, names in report.items():
            shown = names if len(names) <= 6 else names[:6] + [f"… +{len(names) - 6}"]
            print(f"  {action}: {' | '.join(shown)}")
        print(f"{'(dry-run) ' if dry else ''}{tool} [{target}]: {n_local} hook(s)/permissão(ões) locais")
    import mcp_sync as ms
    host = socket.gethostname()
    for target, tool, path, env in ms.mcp_targets(host, targets(host)):
        report = {}

        def note(action, name, report=report):
            report.setdefault(action, []).append(name)

        n_local = sync_mcp_target(target, tool, path, env, dry, note)
        for action, names in report.items():
            print(f"  {action}: {' | '.join(names)}")
        print(f"{'(dry-run) ' if dry else ''}mcp {tool} [{target}]: {n_local} servidor(es) locais")
    import plugin_sync as ps
    for target, config_dir, cli_dir in ps.plugin_targets(targets(host)):
        report = {}

        def note(action, name, report=report):
            report.setdefault(action, []).append(name)

        n_local = sync_plugin_target(target, config_dir, cli_dir, dry, note)
        for action, names in report.items():
            shown = names if len(names) <= 6 else names[:6] + [f"… +{len(names) - 6}"]
            print(f"  {action}: {' | '.join(shown)}")
        print(f"{'(dry-run) ' if dry else ''}plugins [{target}]: {n_local} instalado(s)")
    report = {}
    sync_guard(host, dry, lambda action, name: report.setdefault(action, []).append(name))
    for action, names in report.items():
        print(f"  {action}: {' | '.join(names)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
