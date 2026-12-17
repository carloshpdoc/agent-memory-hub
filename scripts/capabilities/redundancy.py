"""
Agent Capabilities — read-only redundancy diagnosis (pure, no I/O).

Finds what is installed more than once or overlaps, and never changes anything: no removal, no
uninstall, no disabling, no merging of ids. Saved configs keep using the same ids.

Two levels, never mixed:
  proven   the same thing reached from more than one place — same plugin name from two
           marketplaces, the same MCP endpoint (hash of url or command+args) under two ids,
           byte-identical SKILL.md under two ids
  possible looks alike, not shown to be the same — same MCP server name with a different
           endpoint, a claude.ai connector named like a plugin MCP, a skill whose last name
           segment repeats in another source (including Claude Code's built-in skills)
Name collisions (different ids, same runtime name) are reported on their own: Claude Code
decides by name, so they matter even when the components differ — and they are never deduplicated.
"""
import re

_NORM = re.compile(r"[^a-z0-9]+")


def _norm(s):
    return _NORM.sub("", (s or "").lower())


def _leaf(name):
    return (name or "").rsplit(":", 1)[-1]


def _member(it, account, dec):
    d = (dec or {}).get(it["id"])
    return {"id": it["id"], "name": it.get("name"), "source": it.get("source"), "plugin": it.get("plugin"),
            "also_plugins": it.get("also_plugins") or [], "origin": it.get("origin"),
            "version": it.get("version"), "account": account, "state": d["state"] if d else None}


def _group(items, key):
    out = {}
    for it in items:
        k = key(it)
        if k:
            out.setdefault(k, []).append(it)
    return {k: v for k, v in out.items() if len(v) > 1}


def diagnose(inventory, decisions=None, account=None, builtin_skills=()):
    """[{level, kind, key, why, members:[{id, name, source, plugin, origin, version, account, state}]}].
    `decisions` (resolver) adds the effective state of each member; without it, state is None."""
    inv = list(inventory)
    out = []

    def add(level, kind, key, why, members):
        out.append({"level": level, "kind": kind, "key": key, "why": why,
                    "members": [_member(m, account, decisions) for m in sorted(members, key=lambda m: m["id"])]})

    plugins = [i for i in inv if i["kind"] == "plugin"]
    for name, ms in sorted(_group(plugins, lambda p: p.get("runtime_name") or p["name"].split("@", 1)[0]).items()):
        add("proven", "plugin-multi-origin", name,
            f"o plugin '{name}' está instalado de {len(ms)} origens: skills e MCPs com o mesmo nome chegam pelos dois",
            ms)
    # skill/MCP com dois donos (o catálogo já juntou num id só): a duplicação é a do plugin, mostrada acima

    mcps = [i for i in inv if i["kind"] == "mcp"]
    same_ep = _group(mcps, lambda m: m.get("endpoint_sha"))
    for sha, ms in sorted(same_ep.items(), key=lambda kv: kv[1][0]["id"]):
        add("proven", "mcp-same-endpoint", sha,
            f"{len(ms)} MCPs apontam para o mesmo servidor (mesma url/comando)", ms)
    proven_ids = {m["id"] for ms in same_ep.values() for m in ms}
    for server, ms in sorted(_group(mcps, lambda m: _norm(_leaf(re.sub(r"(?i)^claude\.ai ", "", m["name"])))).items()):
        eps = {m.get("endpoint_sha") for m in ms}
        if {m["id"] for m in ms} <= proven_ids and len(eps) == 1:
            continue
        add("possible", "mcp-same-name", server,
            f"MCP '{server}' oferecido por {len(ms)} origens com alvos diferentes: pode ser o mesmo serviço", ms)

    skills = [i for i in inv if i["kind"] == "skill"]
    same_body = _group(skills, lambda s: s.get("content_sha"))
    for sha, ms in sorted(same_body.items(), key=lambda kv: kv[1][0]["id"]):
        add("proven", "skill-same-content", sha, f"{len(ms)} skills com o SKILL.md idêntico", ms)
    body_ids = {m["id"] for ms in same_body.values() for m in ms}
    for leaf, ms in sorted(_group(skills, lambda s: _norm(_leaf(s["name"]))).items()):
        if {m["id"] for m in ms} <= body_ids:
            continue
        add("possible", "skill-same-name", leaf, f"skill '{leaf}' existe em {len(ms)} origens com conteúdo diferente", ms)
    builtin = {_norm(b) for b in builtin_skills}
    for s in skills:
        if _norm(_leaf(s["name"])) in builtin:
            add("possible", "skill-vs-builtin", _norm(_leaf(s["name"])),
                f"'{s['name']}' tem o mesmo nome de uma skill nativa do Claude Code", [s])

    by_name = _group([i for i in inv if i["kind"] in ("mcp", "skill")], lambda i: (i["kind"], i["name"]))
    for (kind, name), ms in sorted(by_name.items()):
        add("collision", "name-collision", f"{kind}:{name}",
            f"ids diferentes com o mesmo nome '{name}': o Claude Code liga e desliga por nome", ms)
    return out


def summary(findings):
    out = {"proven": 0, "possible": 0, "collision": 0}
    for f in findings:
        out[f["level"]] += 1
    return out
