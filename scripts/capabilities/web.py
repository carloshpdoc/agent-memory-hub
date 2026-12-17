"""
Agent Capabilities — what the dashboard (PWA) calls. Thin, testable, no FastAPI here: the
routes in dashboard/app.py only map these to HTTP (ValueError -> 400, ConflictError -> 409).

The PWA never sees a credential (inventories carry key names only) and never applies
anything to a machine: it edits the draft and records an explicit approval. Each machine picks
the approved revision up on its next `amh launch`.
"""
import re

from capabilities import claude_adapter, model, redundancy, repo, resolver

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/@:|-]{0,240}$")
POLICY_NOTE = ("a política local de cada máquina (policy.json) não chega ao dashboard: o que ela bloqueia"
               " aparece aqui como ativo e só é bloqueado no launch daquela máquina")


EST_NOTE = ("estimativa dos tokens das DESCRIÇÕES DE SKILLS: caracteres das descrições das skills que o modelo"
            " pode invocar ÷ 4. Não é o prefixo do modelo (system prompt, ferramentas, CLAUDE.md e memória ficam de"
            " fora) e é um limite superior: o Claude Code omite descrições quando a lista passa do orçamento dele.")
AGENTS_NOTE = ("agentes: só os que vêm de plugins (agents/*.md). Os tipos nativos e os de ~/.claude/agents não são"
               " inventariados nem controlados por projeto; o número real aparece no observado.")
PROVENANCE = {"available": "medido", "selection": "calculado", "resolved": "calculado",
              "skill_desc_tokens_est": "estimado", "observed": "medido", "observed_missing": "não verificado"}


def _counts(items):
    sk = [i for i in items if i["kind"] == "skill"]
    model_sk = [i for i in sk if i.get("model_invocable", True)]
    plugins = [i for i in items if i["kind"] == "plugin"]
    chars = sum(i.get("description_len", len(i.get("description") or "")) for i in model_sk)
    return {"mcp": sum(i["kind"] == "mcp" for i in items), "skills": len(sk), "skills_model": len(model_sk),
            "plugins": len(plugins), "agents_plugin": sum((i.get("components") or {}).get("agents", 0) for i in plugins),
            "hooks": sum(i["kind"] == "hook" for i in items), "skill_desc_chars": chars,
            "skill_desc_tokens_est": round(chars / 4)}


def layers(inv, res, cfg, profiles):
    """As quatro camadas que o PWA mostra (a quarta, observada, vem de cap-observed): disponível (medido no
    disco da máquina), seleção por perfis e overrides, resolvido (calculado pelo resolver). Só contagens."""
    by = {i["id"]: i for i in inv}
    dec = (res or {}).get("decisions") or {}
    out = {"available": _counts(inv), "selection": None, "resolved": None, "provenance": PROVENANCE,
           "estimate_note": EST_NOTE, "agents_note": AGENTS_NOTE,
           # publicado antes da correção do catálogo: nenhuma skill traz o tamanho da descrição
           "legacy_inventory": any(i["kind"] == "skill" for i in inv)
                               and not any("description_len" in i for i in inv if i["kind"] == "skill"),
           "protected": [{"id": c, "state": (dec.get(c) or {}).get("state")} for c in sorted(by)
                         if model.matches(c, list(model.DEFAULT_PROTECTED))]}
    if not res or res.get("effective") is None:
        return out
    allp = {**model.BUILTIN_PROFILES, **(profiles or {})}
    per, owners = {}, {}
    for pname in cfg.get("profiles", []):
        hits = sorted(resolver.profile_hits(by, allp[pname])) if pname in allp else None
        per[pname] = None if hits is None else len(hits)
        for cid in hits or []:
            owners.setdefault(cid, []).append(pname)
    out["selection"] = {
        "profiles": per, "enable": len(cfg.get("enable", [])), "disable": len(cfg.get("disable", [])),
        "shared": {c: ps for c, ps in sorted(owners.items()) if len(ps) > 1},
        "dependencies": [{"id": c, "reason": d["reasons"][0]} for c, d in sorted(dec.items())
                         if d.get("reasons") and d["reasons"][0].startswith("necessário para")],
        "linked": sum(d["state"] == "linked" for d in dec.values())}
    out["resolved"] = _counts([by[c] for c, d in dec.items() if d["state"] in resolver.ON and c in by])
    return out


def _redundancy(inv, res, target):
    found = redundancy.diagnose(inv, (res or {}).get("decisions"), account=target)
    return {"summary": redundancy.summary(found), "findings": found}


def _name(body_or_value):
    v = body_or_value.get("name") if isinstance(body_or_value, dict) else body_or_value
    if not isinstance(v, str) or not NAME_RE.match(v):
        raise ValueError("name inválido")
    return v


def _resolve(rp, inv, cfg, target):
    appr, ameta = rp.approvals(target) if target else (None, {"source": "none"})
    res = resolver.resolve(inv, cfg, profiles=rp.profiles(), approvals=appr or {})
    if ameta.get("source") != "remote" and res["mode"] != "passthrough":
        res["warnings"] = sorted(set(res["warnings"]) | {"aprovações da Sincronização indisponíveis aqui"})
    return res


def _account_of(target):
    return target.split(":", 1)[1] if ":" in target.split("|", 1)[0] else "default"


def overview(rp):
    targets = [t for t in rp.inventories() if "|" not in t]
    projects = []
    for name in rp.projects():
        doc, _meta = rp.project(name)
        if not doc:
            continue
        projects.append({"name": name, "project": doc["project"], "account": doc["account"],
                         "label": doc.get("name") or doc["project"],
                         "approved_revision": (doc.get("approved") or {}).get("revision"),
                         "pending": bool(model.diff(doc.get("approved"), doc["draft"])) or not doc.get("approved")})
    profiles = {n: {**p, "builtin": n in model.BUILTIN_PROFILES and p is model.BUILTIN_PROFILES[n]}
                for n, p in rp.profiles().items()}
    return {"targets": targets, "projects": projects, "profiles": profiles}


def inventory_for(rp, target, project):
    acc, meta = rp.inventory(target)
    proj, _ = rp.inventory(f"{target}|{project}")
    return (acc or []) + (proj or []), meta


def project_view(rp, name, target=None):
    name = _name(name)
    doc, meta = rp.project(name)
    if not doc:
        raise ValueError(f"projeto {name} não existe (rode `amh capabilities publish` dentro dele)")
    targets = [t for t in rp.inventories() if "|" not in t and _account_of(t) == doc["account"]]
    target = target if target in targets else (targets[0] if targets else None)
    inv, inv_meta = inventory_for(rp, target, doc["project"]) if target else ([], None)
    res = {k: _resolve(rp, inv, doc.get(k), target) if doc.get(k) else None for k in ("draft", "approved")}
    observed = rp.observed(f"{target}|{doc['project']}")[0] if target else None
    if observed is not None:
        approved_rev = (doc.get("approved") or {}).get("revision")
        observed = {**observed, "current": observed.get("revision") == approved_rev, "approved_revision": approved_rev}
    lay = layers(inv, res["draft"], doc.get("draft") or {}, rp.profiles())
    return {"doc": doc, "item_hash": meta.get("item_hash"), "targets": targets, "target": target,
            "inventory_updated": (inv_meta or {}).get("source"), "inventory": inv,
            "resolution": res, "diff": model.diff(doc.get("approved"), doc["draft"]), "observed": observed,
            "redundancy": _redundancy(inv, res["draft"], target), "layers": lay,
            "notes": [POLICY_NOTE]}


def preview(rp, body):
    """Resolve um rascunho NÃO salvo (o PWA chama a cada marcação). Não grava nada."""
    name = _name(body)
    doc, _ = rp.project(name)
    if not doc:
        raise ValueError(f"projeto {name} não existe")
    target = body.get("target")
    if target is not None and (not isinstance(target, str) or not NAME_RE.match(target)):
        raise ValueError("target inválido")
    inv, _ = inventory_for(rp, target, doc["project"]) if target else ([], None)
    draft = model.validate_config(body.get("draft") or {})
    res = _resolve(rp, inv, draft, target)
    settings = claude_adapter.build(res, inv)["settings"] if res["effective"] else None   # sem segredos
    return {"resolution": res, "summary": resolver.summary(res), "settings": settings,
            "layers": layers(inv, res, draft, rp.profiles()),
            "redundancy": _redundancy(inv, res, target),
            "diff": model.diff(doc.get("approved"), model.validate_config(body.get("draft") or {}))}


def save_draft(rp, body):
    name, base = _name(body), body.get("base_hash")
    doc, meta = rp.project(name)
    if not doc:
        raise ValueError(f"projeto {name} não existe")
    draft = model.validate_config(body.get("draft") or {})
    new = {**doc, "draft": draft}
    h = rp.save_project(name, new, base)
    return {"item_hash": h, "diff": model.diff(new.get("approved"), draft)}


def approve(rp, body):
    name, base = _name(body), body.get("base_hash")
    doc, _ = rp.project(name)
    if not doc:
        raise ValueError(f"projeto {name} não existe")
    if doc.get("approved") and not model.diff(doc["approved"], doc["draft"]):
        raise ValueError("nada a aprovar: o rascunho é igual à configuração aprovada")
    new = model.approve(doc, repo.now_iso())
    return {"item_hash": rp.save_project(name, new, base), "revision": new["approved"]["revision"]}


def rollback(rp, body):
    name, base = _name(body), body.get("base_hash")
    doc, _ = rp.project(name)
    if not doc:
        raise ValueError(f"projeto {name} não existe")
    rev = body.get("revision")
    if not isinstance(rev, int):
        raise ValueError("revision deve ser um número")
    new = model.rollback(doc, rev, repo.now_iso())
    return {"item_hash": rp.save_project(name, new, base), "revision": new["approved"]["revision"]}


def save_profile(rp, body):
    name = body.get("name")
    if not isinstance(name, str):
        raise ValueError("name inválido")
    if name in model.BUILTIN_PROFILES and not body.get("override_builtin"):
        raise ValueError(f"{name} é um perfil embutido: salve com outro nome (ou confirme a sobreposição)")
    return {"hash": rp.save_profile(name, {k: body.get(k) for k in ("description", "include", "exclude")})}
