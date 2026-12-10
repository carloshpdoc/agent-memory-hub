"""
Agent Capabilities — what the dashboard (PWA) calls. Thin, testable, no FastAPI here: the
routes in dashboard/app.py only map these to HTTP (ValueError -> 400, ConflictError -> 409).

The PWA never sees a credential (inventories carry key names only) and never applies
anything to a machine: it edits the draft and records an explicit approval. Each machine picks
the approved revision up on its next `amh launch`.
"""
from capabilities import claude_adapter, model, repo, resolver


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
    doc, meta = rp.project(name)
    if not doc:
        raise ValueError(f"projeto {name} não existe (rode `amh capabilities publish` dentro dele)")
    targets = [t for t in rp.inventories() if "|" not in t and _account_of(t) == doc["account"]]
    target = target if target in targets else (targets[0] if targets else None)
    inv, inv_meta = inventory_for(rp, target, doc["project"]) if target else ([], None)
    profs = rp.profiles()
    res = {k: resolver.resolve(inv, doc.get(k), profiles=profs) if doc.get(k) else None
           for k in ("draft", "approved")}
    observed = None
    if target:
        try:
            observed, _ = rp.observed(f"{target}|{doc['project']}")
        except repo.OfflineError:
            observed = None
    return {"doc": doc, "item_hash": meta.get("item_hash"), "targets": targets, "target": target,
            "inventory_updated": (inv_meta or {}).get("source"), "inventory": inv,
            "resolution": res, "diff": model.diff(doc.get("approved"), doc["draft"]), "observed": observed}


def preview(rp, body):
    """Resolve um rascunho NÃO salvo (o PWA chama a cada marcação). Não grava nada."""
    doc, _ = rp.project(body.get("name"))
    if not doc:
        raise ValueError(f"projeto {body.get('name')} não existe")
    target = body.get("target")
    inv, _ = inventory_for(rp, target, doc["project"]) if target else ([], None)
    res = resolver.resolve(inv, model.validate_config(body.get("draft") or {}), profiles=rp.profiles())
    settings = claude_adapter.build(res, inv)["settings"] if res["effective"] else None   # sem segredos
    return {"resolution": res, "summary": resolver.summary(res), "settings": settings,
            "diff": model.diff(doc.get("approved"), model.validate_config(body.get("draft") or {}))}


def save_draft(rp, body):
    name, base = body.get("name"), body.get("base_hash")
    doc, meta = rp.project(name)
    if not doc:
        raise ValueError(f"projeto {name} não existe")
    draft = model.validate_config(body.get("draft") or {})
    new = {**doc, "draft": draft}
    h = rp.save_project(name, new, base)
    return {"item_hash": h, "diff": model.diff(new.get("approved"), draft)}


def approve(rp, body):
    name, base = body.get("name"), body.get("base_hash")
    doc, _ = rp.project(name)
    if not doc:
        raise ValueError(f"projeto {name} não existe")
    if doc.get("approved") and not model.diff(doc["approved"], doc["draft"]):
        raise ValueError("nada a aprovar: o rascunho é igual à configuração aprovada")
    new = model.approve(doc, repo.now_iso())
    return {"item_hash": rp.save_project(name, new, base), "revision": new["approved"]["revision"]}


def rollback(rp, body):
    name, base = body.get("name"), body.get("base_hash")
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
    if name in model.BUILTIN_PROFILES and not body.get("override_builtin"):
        raise ValueError(f"{name} é um perfil embutido: salve com outro nome (ou confirme a sobreposição)")
    return {"hash": rp.save_profile(name, {k: body.get(k) for k in ("description", "include", "exclude")})}
