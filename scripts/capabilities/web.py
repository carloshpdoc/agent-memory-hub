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
    found = redundancy.diagnose(inv, (res["draft"] or {}).get("decisions"), account=target)
    return {"doc": doc, "item_hash": meta.get("item_hash"), "targets": targets, "target": target,
            "inventory_updated": (inv_meta or {}).get("source"), "inventory": inv,
            "resolution": res, "diff": model.diff(doc.get("approved"), doc["draft"]), "observed": observed,
            "redundancy": {"summary": redundancy.summary(found), "findings": found}, "notes": [POLICY_NOTE]}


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
    res = _resolve(rp, inv, model.validate_config(body.get("draft") or {}), target)
    settings = claude_adapter.build(res, inv)["settings"] if res["effective"] else None   # sem segredos
    return {"resolution": res, "summary": resolver.summary(res), "settings": settings,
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
