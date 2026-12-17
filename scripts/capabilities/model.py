"""
Agent Capabilities — documents (pure, no I/O).

A capability id is "<kind>:<source>:<name>", e.g. mcp:user:godot, mcp:plugin:firebase:firebase,
skill:user:handoff, skill:plugin:frontend-design:frontend-design, plugin:x@market,
hook:optional:swift-lint, hook:global:<event>:<sha8>. Profiles and project selections are lists
of ids or fnmatch patterns over ids ("skill:*:swift-*").

Project document (config_items kind "cap-project", name "<project>@<account>"):
  {"schema": 1, "project": ..., "account": ..., "name": ...,
   "draft":    {"mode", "profiles", "enable", "disable"},
   "approved": {"mode", "profiles", "enable", "disable", "revision", "approved_at"} | None,
   "revisions": [{"revision", "approved_at", "config"}]}       (last MAX_REVISIONS)
Only "approved" is ever resolved. A draft never reaches an agent until a person approves it.
"""
import copy
import fnmatch
import json
import re

SCHEMA = 1
MODES = ("hybrid", "strict")
MAX_REVISIONS = 20
MAX_PATTERNS = 500
CONFIG_KEYS = ("mode", "profiles", "enable", "disable")
PATTERN_RE = re.compile(r"^[A-Za-z0-9*?\[\]@:._/ -]{1,200}$")
PROFILE_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")

# Perfis de partida. Genéricos de propósito: o usuário cria os próprios (cap-profile).
BUILTIN_PROFILES = {
    "base": {"description": "Memória do hub; o mínimo para qualquer projeto.",
             "include": ["mcp:*:agent-memory-hub"]},
    "mobile-core": {"description": "Apple/iOS: build, Swift e SwiftUI.",
                    "include": ["mcp:*:xcodebuild*", "mcp:*:XcodeBuildMCP*", "skill:*:swift*", "skill:*:ios-*",
                                "skill:*:*swiftui*", "skill:*:xcode*", "plugin:ios-swift-skills@*",
                                "skill:plugin:ios-swift-skills:*"]},
    "web": {"description": "Frontend e browser.",
            "include": ["plugin:frontend-design@*", "skill:plugin:frontend-design:*", "mcp:*:*playwright*",
                        "mcp:*:browser*"]},
    "database": {"description": "Postgres/Supabase/Mongo.",
                 "include": ["mcp:*:supabase*", "mcp:*:*mongodb*", "skill:plugin:supabase:*", "plugin:supabase@*"]},
    "analytics": {"description": "Analytics e BI.",
                  "include": ["mcp:*:analytics*", "mcp:*:bigquery*"]},
    "design": {"description": "Design e diagramas.",
               "include": ["mcp:*:excalidraw*", "mcp:*:*figma*", "plugin:figma@*", "skill:plugin:figma:*"]},
    "games": {"description": "Godot/Blender/engines.",
              "include": ["mcp:*:godot*", "mcp:*:*blender*", "plugin:gamedev@*", "skill:plugin:gamedev:*"]},
    "media": {"description": "Vídeo e áudio.",
              "include": ["mcp:*:video-review*", "mcp:*:obs*"]},
    "maker": {"description": "Impressão 3D/OpenSCAD.",
              "include": ["mcp:*:openscad*"]},
    "learning": {"description": "Estudo; as skills do próprio repo já vêm por projeto.",
                 "include": ["skill:project:*"]},
    "infrastructure": {"description": "AWS/Terraform.",
                       "include": ["plugin:aws-*@*", "plugin:terraform@*", "mcp:plugin:aws-*", "mcp:plugin:terraform:*"]},
    # Ligar um plugin traz as skills dele, não os MCPs: MCP de plugin entra pelo id. Onde o mesmo plugin
    # existe em dois marketplaces, o perfil aponta um só (senão os dois ligam, com hooks em dobro).
    "engineering-core": {"description": "Fluxo de engenharia enxuto: Superpowers, docs de bibliotecas (Context7) e as"
                                        " suas skills de processo. engineering e skills-for-real-engineers ficam de fora"
                                        " (repetem debug, TDD e code review); ligue à mão se quiser.",
                         "include": ["plugin:superpowers@claude-plugins-official", "plugin:context7-plugin@*",
                                     "mcp:plugin:context7-plugin:context7", "skill:user:verifica-nao-infere",
                                     "skill:user:peca-pequena", "skill:user:stacked-pr", "skill:user:handoff",
                                     "skill:user:continuar"]},
    "documentation": {"description": "Documentos (docx, pdf, pptx, xlsx), CLAUDE.md, revisão de texto e o acervo .md.",
                      "include": ["skill:synced:docx", "skill:synced:pdf", "skill:synced:pptx", "skill:synced:xlsx",
                                  "skill:synced:docs", "plugin:claude-md-management@*", "plugin:humanizer-blader@*",
                                  "skill:user:knowledge"]},
    "automation": {"description": "Automação do próprio Claude Code, relatório de sessão e controle de navegador/desktop.",
                   "include": ["plugin:claude-code-setup@*", "plugin:session-report@*", "skill:user:computer-use",
                               "mcp:user:browser-mcp"]},
    "mobile-testing": {"description": "Teste e diagnóstico de app Apple: memória, build do Xcode, evidência em vídeo.",
                       "include": ["plugin:memorydetective@*", "mcp:plugin:memorydetective:memorydetective",
                                   "plugin:xcode-build-suite@*", "mcp:user:video-review", "skill:user:video-evidencia"]},
    "ai-research": {"description": "Hugging Face: modelos, datasets, papers, treino e avaliação. Para busca de papers"
                                   " e fontes, combine com research.",
                    "include": ["plugin:huggingface-skills@*", "mcp:plugin:huggingface-skills:huggingface-skills"]},
    "vector-search": {"description": "Busca vetorial com Qdrant.", "include": ["plugin:qdrant-skills@*"]},
    "ml-cloud": {"description": "Treino e deploy de modelos na nuvem (SageMaker).",
                 "include": ["plugin:sagemaker-ai@*", "mcp:plugin:sagemaker-ai:aws-mcp"]},
    "ai-agents": {"description": "Orquestração e delegação entre agentes (Claude, Codex, modelos locais). AWS Agents"
                                 " fica opcional: ligue o plugin à mão no projeto.",
                  "include": ["skill:user:orchestration", "skill:user:parceiro", "skill:user:local-fast",
                              "skill:user:local-smart", "plugin:codex@*"]},
    "security": {"description": "Pesquisa de segurança (MCP research). Os plugins de segurança protegidos já vêm em"
                                " todo projeto.",
                 "include": ["mcp:user:research"]},
    "reverse-engineering": {"description": "Engenharia reversa: o plugin e o MCP research.",
                            "include": ["plugin:reverse-engineering@*", "mcp:user:research"]},
    "observability": {"description": "Alertas, incidentes e saúde de rollout. Os MCPs vêm do plugin engineering, que"
                                     " liga junto com as 10 skills dele.",
                      "include": ["mcp:plugin:engineering:datadog", "mcp:plugin:engineering:pagerduty",
                                  "skill:user:rollout-health"]},
    "data-engineering": {"description": "Pipelines de dados (Airflow, dbt) e BigQuery. AWS Data Analytics e Snowflake"
                                        " ficam opcionais: ligue à mão no projeto que usa.",
                         "include": ["plugin:data-engineering@*", "mcp:user:bigquery"]},
    "product": {"description": "Gestão de produto: Linear, Notion e Amplitude. O plugin product-management liga junto"
                               " com as skills dele.",
                "include": ["mcp:plugin:product-management:linear", "mcp:plugin:product-management:notion",
                            "mcp:plugin:product-management:amplitude"]},
    "research": {"description": "Pesquisa na web e em fontes técnicas: MCP research, You.com e deep research.",
                 "include": ["mcp:user:research", "plugin:youdotcom-agent-skills@*",
                             "mcp:plugin:youdotcom-agent-skills:you-research", "skill:synced:deep-research"]},
}


# Plugins que trazem hooks de segurança: nenhuma config de projeto (CLI ou dashboard) os desliga.
# "Protegido" = segue a config GLOBAL do usuário (não força ligar). Só o dono da máquina libera, no
# policy.json local: {"unprotect": ["plugin:hookify@*"]}.
DEFAULT_PROTECTED = ("plugin:security-guidance@*", "plugin:claude-security@*", "plugin:hookify@*")


class ModelError(ValueError):
    """Documento ou alteração inválida — a mensagem diz o quê."""


def canonical(obj):
    """JSON canônico: mesma entrada, mesmos bytes (hash e diff determinísticos)."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def empty_config():
    return {"mode": "hybrid", "profiles": [], "enable": [], "disable": []}


def validate_config(cfg):
    if not isinstance(cfg, dict):
        raise ModelError("config deve ser um objeto")
    extra = set(cfg) - set(CONFIG_KEYS) - {"revision", "approved_at"}
    if extra:
        raise ModelError(f"chaves desconhecidas: {sorted(extra)}")
    if cfg.get("mode", "hybrid") not in MODES:
        raise ModelError(f"mode deve ser um de {MODES}")
    for key in ("profiles", "enable", "disable"):
        vals = cfg.get(key, [])
        if not isinstance(vals, list) or len(vals) > MAX_PATTERNS:
            raise ModelError(f"{key} deve ser uma lista (até {MAX_PATTERNS})")
        rx = PROFILE_RE if key == "profiles" else PATTERN_RE
        bad = [v for v in vals if not isinstance(v, str) or not rx.match(v)]
        if bad:
            raise ModelError(f"{key}: valores inválidos {bad[:3]}")
    return {"mode": cfg.get("mode", "hybrid"), "profiles": sorted(set(cfg.get("profiles", []))),
            "enable": sorted(set(cfg.get("enable", []))), "disable": sorted(set(cfg.get("disable", [])))}


def validate_profile(name, prof):
    if not PROFILE_RE.match(name or ""):
        raise ModelError(f"nome de perfil inválido: {name!r}")
    if not isinstance(prof, dict):
        raise ModelError("perfil deve ser um objeto")
    out = {"description": str(prof.get("description", ""))[:300]}
    for key in ("include", "exclude"):
        vals = prof.get(key) or []          # ausente ou null (corpo JSON do PWA) = lista vazia
        if not isinstance(vals, list) or len(vals) > MAX_PATTERNS or \
                any(not isinstance(v, str) or not PATTERN_RE.match(v) for v in vals):
            raise ModelError(f"perfil {name}: {key} inválido")
        out[key] = sorted(set(vals))
    return out


def new_project(project, account, name=None):
    return {"schema": SCHEMA, "project": project, "account": account, "name": name or project,
            "draft": empty_config(), "approved": None, "revisions": []}


def validate_doc(doc):
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
        raise ModelError("documento de projeto com schema desconhecido")
    for k in ("project", "account"):
        if not isinstance(doc.get(k), str) or not doc[k]:
            raise ModelError(f"documento sem {k}")
    validate_config(doc.get("draft") or {})
    if doc.get("approved") is not None:
        validate_config(doc["approved"])
    return doc


def set_draft(doc, change):
    """Mescla `change` no rascunho. enable/disable de um mesmo id se anulam (o último vence)."""
    out = copy.deepcopy(doc)
    draft = dict(out.get("draft") or empty_config())
    for key in ("mode", "profiles"):
        if key in change:
            draft[key] = change[key]
    for key, other in (("enable", "disable"), ("disable", "enable")):
        for v in change.get(key, []):
            draft[other] = [x for x in draft.get(other, []) if x != v]
            draft[key] = list(draft.get(key, [])) + [v]
    for key in ("unset",):
        for v in change.get(key, []):
            draft["enable"] = [x for x in draft.get("enable", []) if x != v]
            draft["disable"] = [x for x in draft.get("disable", []) if x != v]
    out["draft"] = validate_config(draft)
    return out


def approve(doc, now_iso):
    """O rascunho vira a configuração aprovada, numa revisão nova. Intenção explícita da pessoa."""
    out = copy.deepcopy(doc)
    cfg = validate_config(out.get("draft") or empty_config())
    rev = max((out["approved"] or {}).get("revision", 0), out.get("last_revision", 0)) + 1
    out["approved"] = {**cfg, "revision": rev, "approved_at": now_iso}
    out["revisions"] = (out.get("revisions") or [])[-(MAX_REVISIONS - 1):] + [
        {"revision": rev, "approved_at": now_iso, "config": cfg}]
    out["last_revision"] = rev
    return out


def revoke(doc, now_iso):
    """Revoga a configuração aprovada: o projeto volta a iniciar como hoje (passthrough). Fica no
    histórico como uma revisão sem config; offline, o cache local guarda o marcador de revogação."""
    if not doc.get("approved"):
        raise ModelError("nada a revogar: não há configuração aprovada")
    out = copy.deepcopy(doc)
    rev = out["approved"].get("revision", 0) + 1
    out["approved"] = None
    out["revisions"] = (out.get("revisions") or [])[-(MAX_REVISIONS - 1):] + [
        {"revision": rev, "approved_at": now_iso, "config": None, "revoked": True}]
    out["last_revision"] = rev
    return out


def rollback(doc, revision, now_iso):
    """Volta a uma revisão anterior criando uma revisão NOVA (o histórico nunca é reescrito)."""
    hit = next((r for r in doc.get("revisions") or [] if r.get("revision") == revision), None)
    if hit and hit.get("revoked"):
        raise ModelError(f"a revisão {revision} é uma revogação: escolha uma revisão com configuração")
    if not hit:
        raise ModelError(f"revisão {revision} não está no histórico")
    staged = copy.deepcopy(doc)
    staged["draft"] = validate_config(hit["config"])
    return approve(staged, now_iso)


def diff(old, new):
    """{campo: {"added": [...], "removed": [...]}} + mudança de modo, entre duas configs."""
    old, new = old or empty_config(), new or empty_config()
    out = {}
    for key in ("profiles", "enable", "disable"):
        a, b = set(old.get(key, [])), set(new.get(key, []))
        if a != b:
            out[key] = {"added": sorted(b - a), "removed": sorted(a - b)}
    if old.get("mode", "hybrid") != new.get("mode", "hybrid"):
        out["mode"] = {"from": old.get("mode", "hybrid"), "to": new.get("mode", "hybrid")}
    return out


def matches(cap_id, patterns):
    """Primeiro padrão que casa com o id (para explicar a decisão), ou None."""
    for p in patterns:
        if p == cap_id or fnmatch.fnmatchcase(cap_id, p):
            return p
    return None


def item_name(project, account):
    return f"{project}@{account}"
