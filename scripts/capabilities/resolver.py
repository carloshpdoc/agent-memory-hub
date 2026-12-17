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


def _selectable(cid, pattern):
    """Um MCP de projeto (.mcp.json do repositório — conteúdo de terceiros num clone) só entra por id
    exato, nunca por perfil ou curinga."""
    return not cid.startswith("mcp:project:") or pattern == cid


def profile_hits(ids, prof):
    """{id: padrão} do que o perfil seleciona entre `ids` (include menos exclude, MCP de projeto só por id)."""
    out = {}
    for cid in ids:
        p = model.matches(cid, prof.get("include", []))
        if p and _selectable(cid, p) and not model.matches(cid, prof.get("exclude", [])):
            out[cid] = p
    return out


def _want(items, cfg, profiles, local, run, warnings):
    """id -> (bool, reason): o desejo de cada camada, na ordem."""
    want = {}
    for pname in cfg["profiles"]:
        prof = profiles.get(pname)
        if prof is None:
            warnings.append(f"perfil desconhecido: {pname}")
            continue
        hits = profile_hits(items, prof)
        for cid, p in hits.items():
            want[cid] = (True, f"perfil {pname} ({p})")
        if not hits:
            warnings.append(f"perfil {pname}: nada instalado aqui corresponde aos padrões")
    for label, layer in (("projeto", cfg), ("override local", local or {}), ("override da execução", run or {})):
        for key in ("enable", "disable"):
            for pat in layer.get(key, []):
                if not any(model.matches(cid, [pat]) for cid in items):
                    warnings.append(f"{label}: '{pat}' não corresponde a nada instalado aqui")
        for cid in items:
            p = model.matches(cid, layer.get("enable", []))
            if p and _selectable(cid, p):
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
    unprotect = (policy or {}).get("unprotect", [])
    protected_pats = [p for p in model.DEFAULT_PROTECTED if p not in unprotect]

    dec = {}
    for cid, it in items.items():
        w = want.get(cid)
        bp = model.matches(cid, blocked_pats)
        rejected = (approvals or {}).get(cid) == "rejected"
        if not it.get("controllable", True):
            d = {"state": "always-on", "reasons": ["hook global: roda em todo projeto (o Claude Code não tem"
                                                   " desligamento individual de hook)"]}
        elif model.matches(cid, protected_pats) and not bp and not rejected:
            on = it.get("enabled_globally", True)
            d = {"state": "enabled" if on else "disabled",
                 "reasons": [f"protegido (hooks de segurança): segue a config global — {'ligado' if on else 'desligado'} lá;"
                             " projeto não desliga"]}
            if w and w[0] != on:
                d["reasons"].append(f"ignorado ({w[1]}): capacidade protegida")
        elif _is_mandatory(it, cid, mandatory_pats):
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

    _dependencies(items, dec, want, warnings)
    # disponibilidade: só o que ficaria ligado
    for cid, it in items.items():
        if dec[cid]["state"] in ("enabled", "linked") and it.get("available") is False:
            dec[cid] = {"state": "unavailable",
                        "reasons": dec[cid]["reasons"] + [f"falta: {', '.join(it.get('missing') or ['?'])}"]}
    _consistency(items, dec)

    eff = effective(items, dec)
    for n in eff["name_collisions"]:
        warnings.append(f"'{n}' existe em mais de um escopo e um deles está selecionado: o Claude Code decide"
                        " por nome, então todos com esse nome ficam ligados")
    return {"mode": cfg["mode"], "warnings": sorted(set(warnings)), "decisions": dec, "effective": eff}


def _is_mandatory(it, cid, pats):
    return bool(it.get("mandatory") or model.matches(cid, pats))


def _owners(it):
    return [p for p in [it.get("plugin"), *it.get("also_plugins", [])] if p]


def _dependencies(items, dec, want, warnings):
    """Componente ligado puxa o plugin (o primeiro dono); skill/hook de plugin BLOQUEADO desliga TODOS
    os donos (não há como bloquear só ele — fail-closed); skills e hooks de plugin ligado vêm junto."""
    for cid, it in items.items():
        owners = _owners(it)
        if not owners:
            continue
        st = dec[cid]["state"]
        if st == "blocked" and it["kind"] in ("skill", "hook"):
            for pid in owners:
                pkey, pd = f"plugin:{pid}", dec.get(f"plugin:{pid}")
                if not pd or pd["state"] == "blocked":
                    continue
                if pd["reasons"][:1] == ["obrigatório"]:
                    warnings.append(f"{cid} está bloqueado mas o plugin {pid} é obrigatório: o bloqueio NÃO vale")
                    dec[cid] = {"state": "linked", "reasons": [f"bloqueio ineficaz: plugin {pid} obrigatório"]}
                else:
                    dec[pkey] = {"state": "blocked", "reasons": [f"bloqueado porque {cid} está bloqueado e skill/hook"
                                                                 " de plugin só desliga com o plugin"]}
                    warnings.append(f"plugin {pid} desligado: {cid} está bloqueado")
            continue
        if st != "enabled":
            continue
        if any(dec.get(f"plugin:{p}", {}).get("state") in ON for p in owners):
            continue                                   # já vem por um dono ligado
        pid = owners[0]
        pkey, pd = f"plugin:{pid}", dec.get(f"plugin:{pid}")
        mandatory = dec[cid]["reasons"][:1] == ["obrigatório"]
        if pd is None:
            dec[cid] = {"state": "unavailable", "reasons": dec[cid]["reasons"] + [f"plugin {pid} não instalado"]}
        elif pd["state"] == "blocked":
            dec[cid] = {"state": "blocked", "reasons": dec[cid]["reasons"] + [f"plugin {pid} bloqueado"]}
        elif pd["state"] == "disabled" and want.get(pkey, (True,))[0] is False and not mandatory:
            dec[cid] = {"state": "disabled", "reasons": dec[cid]["reasons"] + [
                f"conflito: o plugin {pid} foi desabilitado explicitamente"]}
            warnings.append(f"{cid} pede o plugin {pid}, que está desabilitado explicitamente")
        elif pd["state"] == "disabled" and pd["reasons"][0].startswith("protegido") and not mandatory:
            dec[cid] = {"state": "disabled", "reasons": dec[cid]["reasons"] + [
                f"o plugin {pid} é protegido e está desligado na config global"]}
            warnings.append(f"{cid} pede o plugin protegido {pid}, desligado na config global: segue desligado")
        elif pd["state"] in ("disabled",):
            dec[pkey] = {"state": "enabled", "reasons": [f"necessário para {cid}"]}
    for cid, it in items.items():
        on_owner = next((p for p in _owners(it) if dec.get(f"plugin:{p}", {}).get("state") in ON), None)
        if on_owner and it["kind"] in ("skill", "hook") and dec[cid]["state"] == "disabled":
            extra = " (também instalado por outro dono)" if len(_owners(it)) > 1 else ""
            dec[cid] = {"state": "linked", "reasons": [f"vem com o plugin {on_owner}{extra}: {it['kind']} de plugin"
                                                       " não tem desligamento individual"]}


def _consistency(items, dec):
    """Ponto fixo: nada fica ligado se NENHUM dono dele está ligado (o Claude Code não carrega)."""
    for _ in range(len(items) + 1):
        changed = False
        for cid, it in items.items():
            owners = _owners(it)
            if not owners or dec[cid]["state"] not in ON:
                continue
            states = [dec.get(f"plugin:{p}", {}).get("state") for p in owners]
            if any(s in ON for s in states):
                continue
            worst = "blocked" if "blocked" in states else ("unavailable" if "unavailable" in states else "disabled")
            dec[cid] = {"state": worst, "reasons": dec[cid]["reasons"] + [f"nenhum plugin dono ligado ({', '.join(owners)})"]}
            changed = True
        if not changed:
            return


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
    # O Claude Code nega/desliga por NOME: o mesmo nome em dois escopos não pode estar nos dois lados.
    # Se um deles está selecionado, o nome fica ligado (a lista de colisões vai nos avisos).
    out["name_collisions"] = sorted((set(out["mcp"]) & set(out["mcp_denied"])) | (set(out["skills"]) & set(out["skills_off"])))
    out["mcp_denied"] = [n for n in out["mcp_denied"] if n not in set(out["mcp"])]
    out["skills_off"] = [n for n in out["skills_off"] if n not in set(out["skills"])]
    return out


def summary(res):
    """Contagem por estado e tipo (para CLI e dashboard)."""
    out = {}
    for cid, d in res["decisions"].items():
        kind = cid.split(":", 1)[0]
        out.setdefault(kind, {}).setdefault(d["state"], 0)
        out[kind][d["state"]] += 1
    return out
