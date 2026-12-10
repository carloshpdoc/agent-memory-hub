"""
Agent Capabilities — deterministic resolution (pure, no I/O, no network, no LLM).

Input: the inventory of one target (machine + account, from catalog.py), the APPROVED project
config, profiles, and optional local/run overrides. Output: one decision per capability with
the reasons behind it, plus the effective sets an adapter turns into tool flags.

Order (later layers change earlier ones, but never the first three):
  1. mandatory capabilities (the hub's own MCP) — cannot be disabled
  2. blocked: local policy patterns and items rejected for this target in the sync approvals
     — cannot be enabled by any layer
  3. global hooks — always on: Claude Code has no per-hook switch (only disableAllHooks,
     which would also kill the mandatory memory/security hooks)
  4. profiles -> project enable/disable -> local overrides -> run overrides
Then plugin dependencies (a plugin skill/MCP needs its plugin on; a plugin's skills come with
it) and availability (missing executable or credential -> unavailable).

No project config = "passthrough": the agent starts exactly as it does today. Nothing unknown
is ever switched on because a config is missing or a server is offline.
"""
from capabilities import model

STATES = ("enabled", "linked", "always-on", "disabled", "blocked", "unavailable", "inherit")
ON = ("enabled", "linked", "always-on")


def _want(items, cfg, profiles, local, run, warnings):
    """id -> (bool, reason): o desejo de cada camada, na ordem."""
    want = {}
    for pname in cfg["profiles"]:
        prof = profiles.get(pname)
        if prof is None:
            warnings.append(f"perfil desconhecido: {pname}")
            continue
        hit = False
        for cid in items:
            p = model.matches(cid, prof.get("include", []))
            if p and not model.matches(cid, prof.get("exclude", [])):
                want[cid] = (True, f"perfil {pname} ({p})")
                hit = True
        if not hit:
            warnings.append(f"perfil {pname}: nada instalado aqui corresponde aos padrões")
    for label, layer in (("projeto", cfg), ("override local", local or {}), ("override da execução", run or {})):
        for key in ("enable", "disable"):
            for pat in layer.get(key, []):
                if not any(model.matches(cid, [pat]) for cid in items):
                    warnings.append(f"{label}: '{pat}' não corresponde a nada instalado aqui")
        for cid in items:
            p = model.matches(cid, layer.get("enable", []))
            if p:
                want[cid] = (True, f"{label}: habilitado ({p})")
            q = model.matches(cid, layer.get("disable", []))
            if q:   # na mesma camada, desabilitar vence
                want[cid] = (False, f"{label}: desabilitado ({q})")
    return want


def resolve(inventory, config, profiles=None, policy=None, approvals=None, local=None, run=None):
    items = {i["id"]: i for i in sorted(inventory, key=lambda i: i["id"])}
    if config is None:
        return {"mode": "passthrough", "warnings": [],
                "decisions": {cid: {"state": "inherit", "reasons": ["projeto sem configuração aprovada:"
                                                                     " o agente inicia como hoje"]}
                              for cid in items},
                "effective": None}
    cfg = model.validate_config(config)
    for layer in (local, run):
        if layer:
            model.validate_config({"enable": layer.get("enable", []), "disable": layer.get("disable", [])})
    allp = {**model.BUILTIN_PROFILES, **(profiles or {})}
    warnings = []
    want = _want(items, cfg, allp, local, run, warnings)
    blocked_pats = (policy or {}).get("blocked", [])
    mandatory_pats = (policy or {}).get("mandatory", [])

    dec = {}
    for cid, it in items.items():
        w = want.get(cid)
        bp = model.matches(cid, blocked_pats)
        rejected = (approvals or {}).get(cid) == "rejected"
        if not it.get("controllable", True):
            d = {"state": "always-on", "reasons": ["hook global: roda em todo projeto (o Claude Code não tem"
                                                   " desligamento individual de hook)"]}
        elif it.get("mandatory") or model.matches(cid, mandatory_pats):
            d = {"state": "enabled", "reasons": ["obrigatório"]}
            if w and not w[0]:
                d["reasons"].append(f"ignorado ({w[1]}): capacidade obrigatória")
        elif bp or rejected:
            d = {"state": "blocked", "reasons": [f"política local ({bp})" if bp else
                                                 "rejeitado para esta máquina/conta na Sincronização"]}
            if w and w[0]:
                d["reasons"].append(f"ignorado ({w[1]}): bloqueado tem precedência")
        elif w and w[0]:
            d = {"state": "enabled", "reasons": [w[1]]}
        else:
            d = {"state": "disabled", "reasons": [w[1] if w else "não selecionado"]}
        dec[cid] = d

    # dependências de plugin
    for cid, it in items.items():
        pid = it.get("plugin")
        if not pid or dec[cid]["state"] != "enabled":
            continue
        pkey = f"plugin:{pid}"
        pd = dec.get(pkey)
        if pd is None:
            dec[cid] = {"state": "unavailable", "reasons": dec[cid]["reasons"] + [f"plugin {pid} não instalado"]}
        elif pd["state"] == "blocked":
            dec[cid] = {"state": "blocked", "reasons": dec[cid]["reasons"] + [f"plugin {pid} bloqueado"]}
        elif pd["state"] == "disabled" and want.get(pkey, (True,))[0] is False:
            dec[cid] = {"state": "disabled", "reasons": dec[cid]["reasons"] + [
                f"conflito: o plugin {pid} foi desabilitado explicitamente"]}
            warnings.append(f"{cid} pede o plugin {pid}, que está desabilitado explicitamente")
        elif pd["state"] == "disabled":
            dec[pkey] = {"state": "enabled", "reasons": [f"necessário para {cid}"]}
    for cid, it in items.items():
        pid = it.get("plugin")
        if not pid:
            continue
        pstate = dec.get(f"plugin:{pid}", {}).get("state")
        if it["kind"] == "skill" and pstate == "enabled" and dec[cid]["state"] == "disabled":
            dec[cid] = {"state": "linked", "reasons": [f"vem com o plugin {pid}: skill de plugin não tem"
                                                       " desligamento individual"]}
        elif pstate != "enabled" and dec[cid]["state"] == "disabled":
            dec[cid]["reasons"] = dec[cid]["reasons"] + [f"plugin {pid} desabilitado"]

    # disponibilidade: só o que ficaria ligado
    for cid, it in items.items():
        if dec[cid]["state"] in ("enabled", "linked") and it.get("available") is False:
            dec[cid] = {"state": "unavailable",
                        "reasons": dec[cid]["reasons"] + [f"falta: {', '.join(it.get('missing') or ['?'])}"]}

    return {"mode": cfg["mode"], "warnings": sorted(set(warnings)), "decisions": dec,
            "effective": effective(items, dec)}


def effective(items, dec):
    on = lambda cid: dec[cid]["state"] in ON  # noqa: E731
    out = {"mcp": [], "mcp_denied": [], "skills": [], "skills_off": [], "plugins": {}, "hooks": []}
    for cid, it in items.items():
        k, name = it["kind"], it.get("name")
        if k == "mcp":
            (out["mcp"] if on(cid) else out["mcp_denied"]).append(name)
        elif k == "skill":
            if on(cid):
                out["skills"].append(name)
            elif it.get("source") in ("user", "project", "synced"):   # as que skillOverrides desliga (validado)
                out["skills_off"].append(name)
        elif k == "plugin":
            out["plugins"][name] = on(cid)
        elif k == "hook" and it.get("source") == "optional" and on(cid):
            out["hooks"].append(name)
    for k in ("mcp", "mcp_denied", "skills", "skills_off", "hooks"):
        out[k] = sorted(set(out[k]))
    return out


def summary(res):
    """Contagem por estado e tipo (para CLI e dashboard)."""
    out = {}
    for cid, d in res["decisions"].items():
        kind = cid.split(":", 1)[0]
        out.setdefault(kind, {}).setdefault(d["state"], 0)
        out[kind][d["state"]] += 1
    return out
