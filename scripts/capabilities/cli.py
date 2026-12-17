#!/usr/bin/env python3
"""
amh capabilities | profiles | project | resolve | launch  — Agent Capabilities CLI.

  amh capabilities list [--kind mcp|skill|plugin|hook] [--json]
  amh capabilities inspect <id|name>
  amh capabilities publish                  inventory of this machine/account -> store (for the PWA)
  amh profiles list | inspect <name> | create <name> --include P... [--exclude P...] [--description T]
  amh project list
  amh project inspect                       config (draft x approved), source, resolution summary
  amh project set [--profiles a,b] [--mode hybrid|strict]
  amh project enable|disable|unset --mcp N --skill N --hook N --plugin N --id ID   (draft)
  amh project diff | approve | rollback <revision> | revoke
  amh project verify [--bench]              real lab session: desired x observed (+ processes/RSS)
  amh resolve [--json] [--draft] [--enable P] [--disable P] [--tool claude]   (never writes, never starts anything)
  amh launch claude [args...]               resolve -> generated files -> exec claude with them

Every command takes --dir (default: current directory) to pick the project. Account = the
CLAUDE_CONFIG_DIR in effect. Nothing here prints a credential.

`launch` is meant to sit behind the shell's `claude` (docs/capabilities.md): subcommands like
`claude mcp …`, --version and --help go straight to the binary; AMH_LAUNCH=0 skips it; inside a
launched session it does not re-apply (AMH_LAUNCH_DEPTH) and a wrapper loop is stopped. If the approved selection cannot be applied it starts
nothing and says how to start without it — it does not silently start with everything on.
"""
import argparse
import json
import os
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))                         # scripts/
from capabilities import catalog, claude_adapter, identity, model, redundancy, repo, resolver  # noqa: E402

KIND_FLAGS = (("mcp", "mcp"), ("skill", "skill"), ("hook", "hook"), ("plugin", "plugin"))
# `claude <subcomando>` não abre sessão: vai direto ao binário. Lista do `claude --help` medida na
# 2.1.345 (igual à 2.1.341 menos `config` e `migrate-installer`, que viraram texto de prompt).
CLAUDE_SUBCOMMANDS = frozenset({
    "accept-program", "agents", "attach", "auth", "auto-mode", "doctor", "gateway", "import",
    "install", "kill", "logs", "mcp", "plugin", "plugins", "purge", "respawn", "rm",
    "setup-token", "stop", "ultrareview", "update", "upgrade"})
CLAUDE_INFO_FLAGS = frozenset({"-v", "--version", "-h", "--help"})
MAX_LAUNCH_DEPTH = 3       # 1 = dentro de uma sessão lançada (não reaplica); 3 = laço de wrapper: aborta
# skills embutidas no Claude Code, por versão (medido: sessão sem fonte 'user', E5). Fora desta lista e
# fora do catálogo = desconhecida = divergência no verify. Versão nova: medir antes de acrescentar.
_BUILTIN_20 = frozenset({
    "deep-research", "design", "design-sync", "dataviz", "update-config", "verify", "debug", "code-review",
    "simplify", "batch", "fewer-permission-prompts", "doctor", "claude-approvals", "loop", "schedule",
    "claude-api", "workflow-authoring", "run", "run-skill-generator", "plugin-authoring"})
BUILTIN_SKILLS = {"2.1.341": _BUILTIN_20, "2.1.345": _BUILTIN_20}       # 2.1.345: mesmas 20 (medido)


def _store_factory():
    if os.environ.get("AMH_CAPS_OFFLINE") == "1":
        raise repo.OfflineError("AMH_CAPS_OFFLINE=1")
    from store import get_store
    return get_store()


def _load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except (OSError, ValueError) as e:
        raise SystemExit(f"amh: {path} ilegível: {type(e).__name__}: {e}")


class Ctx:
    """Projeto, conta, alvo, inventário e repositório para o diretório pedido."""

    def __init__(self, directory, env=os.environ, store_factory=_store_factory):
        self.env = env
        self.home = repo.caps_home(env)
        self.dir = os.path.abspath(directory or os.getcwd())
        self.project, self.how, self.root = identity.project_id(self.dir, env, identity.load_local_map(self.home))
        self.account, self.target = identity.account(env), identity.target(env)
        self.name = model.item_name(self.project, self.account)
        self.config_dir = env.get("CLAUDE_CONFIG_DIR")
        self.hook_defs = _load(os.path.join(self.home, "hooks.json"), {})
        self.policy = _load(os.path.join(self.home, "policy.json"), {})
        self.local = _load(os.path.join(self.home, "local", identity.safe_name(self.name) + ".json"), {})
        self.observed_path = os.path.join(self.home, "observed", identity.safe_name(self.target) + ".json")
        self.skipped = []
        self.inventory = catalog.inventory(self.config_dir, self.root, self.hook_defs,
                                           _load(self.observed_path, {}), skipped=self.skipped)
        self.repo = repo.Repo(store_factory=store_factory, home=self.home, env=env)

    def find(self, kind, name):
        """id de uma capacidade pelo nome; nome ambíguo (mesmo nome em fontes diferentes) = erro."""
        hits = [i for i in self.inventory if (kind is None or i["kind"] == kind)
                and (name in (i["id"], i["name"]) or i["id"].endswith(":" + name))]
        if not hits:
            raise SystemExit(f"amh: nenhum(a) {kind or 'capacidade'} '{name}' nesta máquina/conta"
                             " (veja `amh capabilities list`)")
        if len(hits) > 1:
            raise SystemExit(f"amh: '{name}' é ambíguo — use o id: " + ", ".join(h["id"] for h in hits))
        return hits[0]["id"]


def _bounded(fn, timeout):
    """(valor, motivo, exceção). Lento: (None, 'store lento', None) — a thread fica para trás e o
    chamador fecha o repo, então ela não muda mais nada que importe."""
    box = {}

    def run():
        try:
            box["v"] = fn()
        except Exception as e:   # registrado, não engolido: o chamador decide
            box["exc"] = e
    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        return None, f"store lento (> {timeout}s)", None
    if "exc" in box:
        return None, f"{type(box['exc']).__name__}: {box['exc']}", box["exc"]
    return box.get("v"), None, None


class Fetched:
    """O que vem do store para resolver um projeto — sempre obtido junto, sob o mesmo teto de tempo."""

    def __init__(self, doc, meta, profiles, approvals, approvals_meta, draft=False):
        self.doc, self.meta, self.profiles = doc, meta, profiles
        self.approvals, self.approvals_meta = approvals, approvals_meta
        self.cfg = (doc["draft"] if draft else doc.get("approved")) if doc else None


def fetch(ctx, timeout=None, draft=False):
    """Config do projeto e — só se houver config a aplicar — perfis e rejeições da Sincronização (em
    paralelo), tudo sob o mesmo teto. Lento/fora: fecha o repo e lê tudo do cache. Documento inválido
    no store é erro, nunca 'offline'."""
    def work():
        doc, meta = ctx.repo.project(ctx.name)
        cfg = (doc["draft"] if draft else doc.get("approved")) if doc else None
        if not cfg:
            return doc, meta, None, None, {"source": "not-needed"}
        box = {}
        th = threading.Thread(target=lambda: box.update(appr=ctx.repo.approvals(ctx.target)), daemon=True)
        th.start()
        profs = ctx.repo.profiles()
        th.join()
        appr, ameta = box.get("appr", (None, {"source": "none", "reason": "consulta de aprovações falhou"}))
        return doc, meta, profs, appr, ameta
    if timeout is None:
        v = work()
    else:
        v, why, exc = _bounded(work, timeout)
        if isinstance(exc, (model.ModelError, catalog.InventoryError, claude_adapter.AdapterError)):
            raise exc
        if v is None:
            ctx.repo.close(why or "store indisponível")
            v = work()
    return Fetched(*v, draft=draft)


def approvals_warning(f):
    m = f.approvals_meta or {}
    if m.get("source") in ("remote", "not-needed"):
        return None
    if m.get("source") == "cache":
        return f"aprovações da Sincronização do cache local (há {m.get('age_hours')} h)"
    return ("aprovações da Sincronização INDISPONÍVEIS: itens rejeitados lá não estão bloqueados nesta"
            f" execução ({m.get('reason')})")


def do_resolve(ctx, f, run=None):
    res = resolver.resolve(ctx.inventory, f.cfg, profiles=f.profiles, policy=ctx.policy,
                           approvals=f.approvals or {}, local=ctx.local, run=run)
    w = approvals_warning(f)
    if w and res["mode"] != "passthrough":
        res["warnings"] = sorted(set(res["warnings"]) | {w})
    if ctx.skipped and res["mode"] != "passthrough":
        res["warnings"] = sorted(set(res["warnings"]) | {f"{len(ctx.skipped)} item(ns) do catálogo ignorados"
                                                         " (amh capabilities list mostra quais)"})
    return res


# ---- saída ---------------------------------------------------------------------------------
def _src(meta):
    if not meta:
        return "?"
    if meta.get("revoked"):
        return f"revogada (marcador local há {meta.get('age_hours')} h)"
    if meta["source"] == "cache":
        return f"cache local há {meta.get('age_hours')} h (DESATUALIZADO: {meta.get('reason')})"
    if meta["source"] == "none":
        return f"nenhuma (sem rede e sem cache válido: {meta.get('reason')})"
    return "store"


def print_resolution(ctx, res, meta, show_all=False):
    print(f"projeto  {ctx.project}  ({ctx.how})\nconta    {ctx.account}   alvo {ctx.target}\nfonte    {_src(meta)}")
    print(f"modo     {res['mode']}")
    for w in res["warnings"]:
        print(f"  ! {w}")
    if res["mode"] == "passthrough":
        print("sem configuração aprovada: o agente inicia exatamente como hoje")
        return
    for kind, counts in sorted(resolver.summary(res).items()):
        print(f"  {kind:7} " + "  ".join(f"{s}={n}" for s, n in sorted(counts.items())))
    for cid, d in sorted(res["decisions"].items()):
        if show_all or d["state"] in ("enabled", "blocked", "unavailable") and not cid.startswith("hook:global"):
            print(f"  {d['state']:11} {cid}  — {'; '.join(d['reasons'])}")


# ---- comandos ------------------------------------------------------------------------------
def cmd_capabilities(a):
    ctx = Ctx(a.dir)
    if a.action == "publish":
        # conta e projeto em itens separados: skills do repo e .mcp.json não podem vazar para outro projeto
        account = catalog.inventory(ctx.config_dir, None, ctx.hook_defs, _load(ctx.observed_path, {}))
        acc_ids = {i["id"] for i in account}
        proj = [i for i in ctx.inventory if i["id"] not in acc_ids]
        ctx.repo.publish_inventory(ctx.target, account)
        ctx.repo.publish_inventory(f"{ctx.target}|{ctx.project}", proj)
        doc, meta = ctx.repo.project(ctx.name)
        if doc is None and meta["source"] == "remote":     # aparece no PWA; nada é aprovado aqui
            ctx.repo.save_project(ctx.name, model.new_project(ctx.project, ctx.account, os.path.basename(ctx.root)), None)
        print(f"publicado para o PWA: {ctx.target} ({len(account)} da conta) + {ctx.project} ({len(proj)} do projeto)"
              + (f"; {len(ctx.skipped)} ignorado(s)" if ctx.skipped else ""))
        return 0
    if a.action == "redundancy":     # só leitura: nada é removido, desligado nem passa por merge
        found = redundancy.diagnose(ctx.inventory, account=ctx.account, builtin_skills=_BUILTIN_20)
        if a.json:
            print(json.dumps({"summary": redundancy.summary(found), "findings": found}, indent=2, ensure_ascii=False))
            return 0
        for f in found:
            print(f"{f['level']:9} {f['kind']:20} {f['why']}")
            for m in f["members"]:
                print(f"    {m['id']}  [{m['source']}{' · ' + m['plugin'] if m['plugin'] else ''}"
                      f"{' · v' + str(m['version']) if m['version'] else ''}]")
        s = redundancy.summary(found)
        print(f"{s['proven']} duplicação(ões) comprovada(s), {s['possible']} sobreposição(ões) possível(is),"
              f" {s['collision']} colisão(ões) de nome ({ctx.target}) — nada foi alterado")
        return 0
    items = [i for i in ctx.inventory if not a.kind or i["kind"] == a.kind]
    if a.action == "inspect":
        cid = ctx.find(None, a.name)
        print(json.dumps(next(i for i in ctx.inventory if i["id"] == cid), indent=2, ensure_ascii=False))
        return 0
    if a.json:
        print(json.dumps({"items": items, "skipped": ctx.skipped}, indent=2, ensure_ascii=False))
        return 0
    for i in items:
        flags = ("obrig " if i["mandatory"] else "") + ("" if i["available"] else "INDISP ")
        print(f"{i['id']:60} {flags}{i.get('description', '')[:60]}")
    for s in ctx.skipped:
        print(f"IGNORADO  {s['what']}  — {s['why']}")
    print(f"{len(items)} capacidades, {len(ctx.skipped)} ignoradas ({ctx.target})")
    return 0


def cmd_profiles(a):
    ctx = Ctx(a.dir)
    profs = ctx.repo.profiles()
    if a.action == "list":
        for n, p in sorted(profs.items()):
            src = "embutido" if n in model.BUILTIN_PROFILES and profs[n] is model.BUILTIN_PROFILES[n] else "usuário"
            print(f"{n:16} {src:9} {p.get('description', '')}")
        for n, why in ctx.repo.invalid_profiles.items():
            print(f"{n:16} INVÁLIDO  {why}")
        return 0
    if a.action == "inspect":
        p = profs.get(a.name)
        if not p:
            raise SystemExit(f"amh: perfil {a.name} não existe")
        hits = [i["id"] for i in ctx.inventory if model.matches(i["id"], p.get("include", []))
                and not model.matches(i["id"], p.get("exclude", []))]
        print(json.dumps({**p, "matches_here": hits}, indent=2, ensure_ascii=False))
        return 0
    h = ctx.repo.save_profile(a.name, {"description": a.description or "", "include": a.include or [],
                                       "exclude": a.exclude or []})
    print(f"perfil {a.name} salvo (hash {h[:12]})")
    return 0


def _ids_from(ctx, a):
    ids = list(a.id or [])
    for flag, kind in KIND_FLAGS:
        ids += [ctx.find(kind, n) for n in getattr(a, flag) or []]
    if not ids:
        raise SystemExit("amh: diga o quê: --mcp/--skill/--hook/--plugin <nome> ou --id <id|padrão>")
    return ids


def cmd_project(a):
    ctx = Ctx(a.dir)
    if a.action == "list":
        for n in ctx.repo.projects():
            print(n)
        return 0
    if a.action == "verify":
        return verify(ctx, bench=a.bench)
    doc, meta = ctx.repo.project(ctx.name)
    if a.action == "inspect":
        print(json.dumps({"project": ctx.project, "identity": ctx.how, "account": ctx.account,
                          "target": ctx.target, "source": _src(meta),
                          "draft": doc and doc["draft"], "approved": doc and doc["approved"],
                          "pending_changes": doc and model.diff(doc.get("approved"), doc["draft"]),
                          "revisions": [r["revision"] for r in (doc or {}).get("revisions", [])]},
                         indent=2, ensure_ascii=False))
        return 0
    if meta["source"] != "remote":
        raise SystemExit(f"amh: editar precisa do store ({_src(meta)})")
    base = meta.get("item_hash")
    doc = doc or model.new_project(ctx.project, ctx.account, os.path.basename(ctx.root))
    now = repo.now_iso()
    if a.action == "diff":
        print(json.dumps(model.diff(doc.get("approved"), doc["draft"]), indent=2, ensure_ascii=False))
        return 0
    if a.action == "set":
        change = {}
        if a.profiles is not None:
            change["profiles"] = [p for p in a.profiles.split(",") if p]
        if a.mode:
            change["mode"] = a.mode
        doc = model.set_draft(doc, change)
    elif a.action in ("enable", "disable", "unset"):
        doc = model.set_draft(doc, {a.action: _ids_from(ctx, a)})
    elif a.action == "approve":
        if doc.get("approved") and not model.diff(doc.get("approved"), doc["draft"]):
            print("nada a aprovar: o rascunho é igual à configuração aprovada")
            return 0
        doc = model.approve(doc, now)
    elif a.action == "rollback":
        doc = model.rollback(doc, int(a.revision), now)
    elif a.action == "revoke":
        doc = model.revoke(doc, now)
    ctx.repo.save_project(ctx.name, doc, base)
    if a.action in ("approve", "rollback"):
        print(f"{ctx.name}: aprovada rev {doc['approved']['revision']}")
    elif a.action == "revoke":
        print(f"{ctx.name}: revogada (rev {doc['last_revision']}) — o projeto volta a iniciar como hoje")
    else:
        print(f"{ctx.name}: rascunho salvo")
        print("  pendente de aprovação:", json.dumps(model.diff(doc.get("approved"), doc["draft"]), ensure_ascii=False))
    return 0


def cmd_resolve(a):
    ctx = Ctx(a.dir)
    f = fetch(ctx, timeout=float(os.environ.get("AMH_CAPS_TIMEOUT", "10")), draft=a.draft)
    run = {"enable": a.enable or [], "disable": a.disable or []} if (a.enable or a.disable) else None
    res = do_resolve(ctx, f, run=run)
    if a.json:
        out = {"project": ctx.project, "account": ctx.account, "target": ctx.target, "tool": a.tool,
               "config_source": f.meta, "approvals_source": f.approvals_meta,
               "revision": (f.cfg or {}).get("revision"), "skipped": ctx.skipped, **res}
        if res["mode"] != "passthrough":
            built = claude_adapter.build(res, ctx.inventory, ctx.hook_defs)   # sem segredos (local_mcp=None)
            out["claude"] = {"settings": built["settings"], "warnings": built["warnings"],
                             "argv_preview": claude_adapter.argv("<gen>", res["mode"], [])}
        print(json.dumps(out, indent=2, ensure_ascii=False))
    else:
        print_resolution(ctx, res, f.meta, show_all=a.all)
    return 0


def account_label(ctx):
    """Qual conta do Claude Code esta sessão usa — a primeira coisa da linha de status."""
    if ctx.account == "default":
        return "conta padrão: ~/.claude"
    cdir = os.path.expanduser(ctx.config_dir or "")
    home = os.path.expanduser("~")
    shown = "~" + cdir[len(home):] if cdir.startswith(home + os.sep) else cdir
    return f"conta {ctx.account}: {shown}"


def prepare_launch(ctx, timeout):
    """Resolve e gera. -> dict com gen (dir|None = passthrough), mode, env, line, res, cfg, meta."""
    f = fetch(ctx, timeout=timeout)
    if not f.cfg:
        return {"gen": None, "mode": "passthrough", "env": {}, "res": None, "cfg": None, "meta": f.meta,
                "line": f"amh [{account_label(ctx)}] {ctx.project} sem configuração aprovada ({_src(f.meta)})"
                        " — iniciando como hoje"}
    res = do_resolve(ctx, f)
    built = claude_adapter.build(res, ctx.inventory, ctx.hook_defs,
                                 local_mcp=lambda n, s: catalog.local_mcp_config(ctx.config_dir, ctx.root, n, s),
                                 key=claude_adapter.digest_key(ctx.home) if res["mode"] == "strict" else b"")
    path, man, _reused = claude_adapter.generate(built, ctx.project, ctx.account, {
        "target": ctx.target, "revision": f.cfg.get("revision"), "config_source": f.meta["source"],
        "stale": f.meta.get("stale", False)})
    c = man["counts"]
    line = (f"amh [{account_label(ctx)}] {ctx.project} rev {f.cfg.get('revision')} [{res['mode']}] fonte={_src(f.meta)} — "
            f"plugins {c['enabledPlugins']}, skills off {c['skillOverrides_off']}, "
            f"MCP negados {c['deniedMcpServers']}, hooks opcionais {c['optional_hooks']} → {path}")
    for w in sorted(set(res["warnings"] + man["warnings"])):
        line += f"\n  ! {w}"
    return {"gen": path, "mode": res["mode"], "env": {"AMH_CAPS_DIR": path, "AMH_CAPS_PROJECT": ctx.project},
            "res": res, "cfg": f.cfg, "meta": f.meta, "line": line}


def launch_argv(args):
    """(aplica capacidades?, args). Subcomando/info do claude vai direto; o resto abre sessão."""
    args = list(args)
    if args[:1] == ["--"]:
        args = args[1:]
    first = args[0] if args else ""
    return not (first in CLAUDE_SUBCOMMANDS or first in CLAUDE_INFO_FLAGS), args


def cmd_launch(a):
    if a.tool != "claude":
        raise SystemExit(f"amh: launch {a.tool}: adaptador ainda não implementado (só claude; veja a matriz)")
    binary = os.environ.get("AMH_CLAUDE_BIN", "claude")
    apply, args = launch_argv(a.args)
    depth = int(os.environ.get("AMH_LAUNCH_DEPTH") or 0)
    if depth >= MAX_LAUNCH_DEPTH:
        print(f"amh: recursão detectada (profundidade {depth}): AMH_CLAUDE_BIN aponta para algo que chama"
              " `amh launch` de novo? Nada foi iniciado.", file=sys.stderr)
        return 2
    if depth >= 1:
        print("amh: launch chamado de dentro de uma sessão já lançada — iniciando direto, sem reaplicar",
              file=sys.stderr)
        apply = False
    if os.environ.get("AMH_LAUNCH") == "0":
        apply = False
    child_env = {**os.environ, "AMH_LAUNCH_DEPTH": str(depth + 1)}
    if not apply:
        os.execvpe(binary, [binary, *args], child_env)
        return 0          # só alcançado se exec retornar (testes): nunca seguir para o fluxo abaixo
    try:
        ctx = Ctx(a.dir)
        L = prepare_launch(ctx, float(os.environ.get("AMH_CAPS_TIMEOUT", "3")))
    except (catalog.InventoryError, claude_adapter.AdapterError, model.ModelError, OSError) as e:
        print(f"amh: não foi possível aplicar as capacidades aprovadas deste projeto: {e}\n"
              "  nada foi iniciado. Para iniciar sem elas: `command claude …` ou AMH_LAUNCH=0", file=sys.stderr)
        return 2
    print(L["line"], file=sys.stderr)
    cmd = [binary, *args] if L["gen"] is None else claude_adapter.argv(L["gen"], L["mode"], args, binary)
    os.execvpe(binary, cmd, {**child_env, **L["env"]})
    return 0


# ---- verificação real ----------------------------------------------------------------------
PROBE = ["-p", "reply with just: ok", "--model", "haiku", "--max-turns", "1",
         "--output-format", "stream-json", "--verbose", "--include-hook-events"]
PROBE_TIMEOUT_S = 300


def _tree_usage(root_pid):
    """(descendentes, RSS dos descendentes em MiB) pelo ps — RSS somado NÃO é memória exclusiva, e
    processo que se desanexa (reparent para o launchd) não entra."""
    out = subprocess.run(["ps", "-axo", "pid=,ppid=,rss="], capture_output=True, text=True, check=True).stdout
    kids, rss = {}, {}
    for ln in out.splitlines():
        p = ln.split()
        if len(p) == 3:
            kids.setdefault(int(p[1]), []).append(int(p[0]))
            rss[int(p[0])] = int(p[2])
    seen, stack = [], list(kids.get(root_pid, []))
    while stack:
        x = stack.pop()
        seen.append(x)
        stack += kids.get(x, [])
    return len(seen), round(sum(rss.get(x, 0) for x in seen) / 1024, 1)


def _rss(pid):
    out = subprocess.run(["ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return round(int(out) / 1024, 1) if out.isdigit() else None


def probe(cmd, cwd, bench=False, interval=0.25, timeout=PROBE_TIMEOUT_S):
    """Sessão real de laboratório (não capturada pela memória) -> (init, usage, result, diag).
    diag conta linhas não-JSON, hooks por evento, returncode, cauda do stderr e se o watchdog matou.
    Com bench, amostra a árvore de processos do início ao fim e guarda o PICO; sem amostras o
    benchmark é declarado inválido, sem números."""
    env = {**os.environ, "AMH_NO_CAPTURE": "1"}
    t0 = time.time()
    p = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    stop = threading.Event()
    peak = {"descendants": 0, "descendants_rss_mib": 0.0, "self_rss_mib": 0.0, "samples": 0, "sample_errors": 0}
    killed = {"v": False}

    def watchdog():
        if not stop.wait(timeout) and p.poll() is None:
            killed["v"] = True
            p.kill()

    def sample():
        while not stop.is_set() and p.poll() is None:
            try:
                n, rss = _tree_usage(p.pid)
                me = _rss(p.pid) or 0.0
            except Exception:                 # contado: um pico parcial não vira número válido calado
                peak["sample_errors"] += 1
            else:
                peak["samples"] += 1
                peak["descendants"] = max(peak["descendants"], n)
                peak["descendants_rss_mib"] = max(peak["descendants_rss_mib"], rss)
                peak["self_rss_mib"] = max(peak["self_rss_mib"], me)
            stop.wait(interval)
    err_tail = []
    errt = threading.Thread(target=lambda: err_tail.extend(p.stderr.read().splitlines()[-20:]), daemon=True)
    errt.start()
    threading.Thread(target=watchdog, daemon=True).start()
    th = threading.Thread(target=sample, daemon=True)
    if bench:
        th.start()
    init, result, init_s, non_json = None, None, None, 0
    hooks = {}
    for line in p.stdout:
        try:
            e = json.loads(line)
        except ValueError:
            non_json += 1
            continue
        if init is None and e.get("type") == "system" and e.get("subtype") == "init":
            init, init_s = e, round(time.time() - t0, 1)
        st = e.get("subtype") or ""
        if e.get("type") == "system" and st in ("hook_started", "hook_response"):
            h = hooks.setdefault(e.get("hook_event") or "?", {"started": 0, "ok": 0, "failed": 0})
            if st == "hook_started":
                h["started"] += 1
            elif str(e.get("exit_code")) == "0" and e.get("outcome") in (None, "success"):
                h["ok"] += 1
            else:
                h["failed"] += 1
        if e.get("type") == "result":
            result = e.get("subtype")
    p.wait()
    total_s = round(time.time() - t0, 1)
    stop.set()
    errt.join(2)
    diag = {"returncode": p.returncode, "non_json_lines": non_json, "watchdog_killed": killed["v"],
            "stderr_tail": err_tail[-5:], "hooks": hooks}
    usage = None
    if bench:
        th.join(2)
        if not peak["samples"]:
            usage = {"invalid": f"nenhuma amostra ({peak['sample_errors']} erros de amostragem): benchmark inválido"}
        else:
            usage = {"init_s": init_s, "total_s": total_s, **peak,
                     "expected_samples": int(total_s / interval),
                     "note": "pico durante a sessão; RSS somado não é memória exclusiva; processos que se"
                             " desanexam da árvore não entram"}
    return init, usage, result, diag


def compare(res, init, inventory=()):
    """desejado x observado, só pelo que o init da sessão diz. Divergência: o que carregou sem ser
    selecionado (conhecido ou desconhecido do catálogo), o que foi selecionado e não carregou, e MCP
    selecionado que não está 'connected'. Skills embutidas só são aceitas pela lista da versão."""
    eff = res["effective"]
    known = {i["name"] for i in inventory}
    version = init.get("claude_code_version")
    builtin_names = BUILTIN_SKILLS.get(version)
    obs_mcp = {s["name"]: s.get("status") for s in init.get("mcp_servers", [])}
    obs_sk = set(init.get("skills", []))
    obs_pl = {p.get("source") or p.get("name") for p in init.get("plugins", [])}
    on_pl = {k for k, v in eff["plugins"].items() if v}
    builtin_pl = {x for x in obs_pl if str(x).endswith("@builtin")}
    want_mcp, want_sk = set(eff["mcp"]), set(eff["skills"])
    builtin_sk = {x for x in obs_sk if builtin_names is not None and x in builtin_names}
    split = lambda xs: {"known": sorted(x for x in xs if x in known),           # noqa: E731
                        "unknown": sorted(x for x in xs if x not in known)}
    return {"claude_code_version": version, "builtin_list_known": builtin_names is not None,
            "mcp_selected_missing": sorted(want_mcp - set(obs_mcp)),
            "mcp_selected_not_connected": {n: obs_mcp[n] for n in sorted(want_mcp & set(obs_mcp))
                                           if obs_mcp[n] != "connected"},
            "plugins_on_missing": sorted(on_pl - obs_pl),
            "mcp_not_selected_but_loaded": split(set(obs_mcp) - want_mcp),
            "plugins_not_selected_but_loaded": split(obs_pl - on_pl - builtin_pl),
            "skills_not_selected_but_listed": split(obs_sk - want_sk - builtin_sk),
            "builtin": {"plugins": len(builtin_pl), "skills": len(builtin_sk)},
            "counts": {k: len(init.get(k, [])) for k in ("mcp_servers", "plugins", "skills", "slash_commands",
                                                          "agents", "tools")}}


def problems(cmp_, result):
    """Lista do que impede dizer 'bate com o desejado'."""
    out = []
    for k in ("mcp_not_selected_but_loaded", "plugins_not_selected_but_loaded", "skills_not_selected_but_listed"):
        out += [f"{k}: {x}" for part in ("known", "unknown") for x in cmp_[k][part]]
    out += [f"mcp_selected_missing: {x}" for x in cmp_["mcp_selected_missing"]]
    out += [f"plugins_on_missing: {x}" for x in cmp_["plugins_on_missing"]]
    out += [f"mcp_selected_not_connected: {n}={s}" for n, s in cmp_["mcp_selected_not_connected"].items()]
    if result != "success":
        out.append(f"sessão terminou com result={result}")
    return out


def verify(ctx, bench=False):
    try:
        L = prepare_launch(ctx, float(os.environ.get("AMH_CAPS_TIMEOUT", "5")))
    except (catalog.InventoryError, claude_adapter.AdapterError, model.ModelError) as e:
        print(f"amh: não dá para verificar: {e}")
        return 2
    print(L["line"])
    binary = os.environ.get("AMH_CLAUDE_BIN", "claude")
    cmd = [binary, *PROBE] if L["gen"] is None else claude_adapter.argv(L["gen"], L["mode"], PROBE, binary)
    init, usage, result, diag = probe(cmd, ctx.root, bench=bench)
    if not init:
        print(json.dumps({"erro": "a sessão não emitiu init — nada verificado", "result": result, **diag},
                         indent=2, ensure_ascii=False))
        return 1
    # conectores do claude.ai: UNIÃO com o que já se sabia (um conector negado não aparece no init,
    # e esquecê-lo faria a próxima sessão carregá-lo)
    prev = _load(ctx.observed_path, {}) or {}
    seen = {s["name"] for s in init.get("mcp_servers", []) if s.get("source") == "claudeai"}
    known = {i["name"] for i in ctx.inventory}           # no estrito, os selecionados também chegam como dynamic
    dynamic = {s["name"] for s in init.get("mcp_servers", []) if s.get("source") == "dynamic"} - known
    observed = {"at": repo.now_iso(), "claude_code_version": init.get("claude_code_version"),
                "claudeai": sorted(set(prev.get("claudeai", [])) | seen),
                "dynamic": sorted(set(prev.get("dynamic", [])) | dynamic)}
    repo.atomic_write(ctx.observed_path, model.canonical(observed))
    hooks_note = ("hooks: rodaram por evento " + json.dumps(diag["hooks"], ensure_ascii=False)
                  + " — o stream não diz qual comando, então hooks NÃO entram no 'bate com o desejado'")
    if L["gen"] is None:
        print(json.dumps({"passthrough": True, "counts": compare({"effective": {
            "mcp": [], "mcp_denied": [], "skills_off": [], "skills": [], "plugins": {}}}, init)["counts"],
            "result": result, "usage": usage, "diag": diag}, indent=2, ensure_ascii=False))
        print(hooks_note)
        return 0
    cmp_ = compare(L["res"], init, ctx.inventory)                 # a MESMA resolução que foi lançada
    probs = problems(cmp_, result)
    report = {**cmp_, "result": result, "usage": usage, "diag": {k: v for k, v in diag.items() if k != "hooks"},
              "hooks_by_event": diag["hooks"], "at": observed["at"], "revision": L["cfg"].get("revision"),
              "config_source": L["meta"].get("source"), "problems": probs, "leaks": len(probs)}
    print(json.dumps(report, indent=2, ensure_ascii=False))
    print(hooks_note)
    if not cmp_["builtin_list_known"]:
        print(f"! lista de skills embutidas não conhecida para {cmp_['claude_code_version']}: skills sem"
              " namespace fora do catálogo contam como desconhecidas")
    try:
        ctx.repo.publish_observed(f"{ctx.target}|{ctx.project}", report)   # o PWA mostra desejado x observado
    except (repo.OfflineError, OSError) as e:
        print(f"amh: observado não publicado ({e}); fica só o relatório acima")
    print("OK: MCPs, plugins e skills observados batem com o desejado" if not probs
          else f"DIVERGÊNCIA: {len(probs)} problema(s): " + "; ".join(probs[:8]))
    return 0 if not probs else 1


def parser():
    ap = argparse.ArgumentParser(prog="amh")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--dir", help="diretório do projeto (padrão: o atual)")
        return p
    c = common(sub.add_parser("capabilities"))
    c.add_argument("action", choices=("list", "inspect", "publish", "redundancy"))
    c.add_argument("name", nargs="?")
    c.add_argument("--kind", choices=("mcp", "skill", "plugin", "hook"))
    c.add_argument("--json", action="store_true")
    p = common(sub.add_parser("profiles"))
    p.add_argument("action", choices=("list", "inspect", "create"))
    p.add_argument("name", nargs="?")
    p.add_argument("--include", nargs="*")
    p.add_argument("--exclude", nargs="*")
    p.add_argument("--description")
    pr = common(sub.add_parser("project"))
    pr.add_argument("action", choices=("list", "inspect", "set", "enable", "disable", "unset", "diff",
                                       "approve", "rollback", "revoke", "verify"))
    pr.add_argument("revision", nargs="?")
    pr.add_argument("--profiles")
    pr.add_argument("--mode", choices=model.MODES)
    pr.add_argument("--bench", action="store_true")
    for flag, _kind in KIND_FLAGS:
        pr.add_argument(f"--{flag}", action="append")
    pr.add_argument("--id", action="append")
    r = common(sub.add_parser("resolve"))
    r.add_argument("--tool", default="claude", choices=("claude",))
    r.add_argument("--json", action="store_true")
    r.add_argument("--draft", action="store_true", help="resolve o rascunho (prévia antes de aprovar)")
    r.add_argument("--dry-run", action="store_true", help="(padrão) resolve nunca grava nem inicia nada")
    r.add_argument("--all", action="store_true")
    r.add_argument("--enable", action="append")
    r.add_argument("--disable", action="append")
    la = common(sub.add_parser("launch"))
    la.add_argument("tool")
    la.add_argument("args", nargs=argparse.REMAINDER)
    return ap


def main(argv=None):
    a = parser().parse_args(argv)
    if a.cmd == "profiles" and a.action in ("inspect", "create") and not a.name:
        raise SystemExit("amh: profiles inspect|create <nome>")
    if a.cmd == "capabilities" and a.action == "inspect" and not a.name:
        raise SystemExit("amh: capabilities inspect <id|nome>")
    if a.cmd == "project" and a.action == "rollback" and not (a.revision or "").isdigit():
        raise SystemExit("amh: project rollback <revisão>")
    try:
        return {"capabilities": cmd_capabilities, "profiles": cmd_profiles, "project": cmd_project,
                "resolve": cmd_resolve, "launch": cmd_launch}[a.cmd](a)
    except (model.ModelError, repo.ConflictError, repo.OfflineError, claude_adapter.AdapterError,
            catalog.InventoryError) as e:
        print(f"amh: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
