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
  amh project diff | approve | rollback <revision>
  amh project verify [--bench]              real lab session: desired x observed (+ processes/RSS)
  amh resolve [--json] [--draft] [--enable P] [--disable P] [--tool claude]   (never writes, never starts anything)
  amh launch claude [args...]               resolve -> generated files -> exec claude with them

Every command takes --dir (default: current directory) to pick the project. Account = the
CLAUDE_CONFIG_DIR in effect. Nothing here prints a credential.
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
from capabilities import catalog, claude_adapter, identity, model, repo, resolver  # noqa: E402

KIND_FLAGS = (("mcp", "mcp"), ("skill", "skill"), ("hook", "hook"), ("plugin", "plugin"))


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
        self.inventory = catalog.inventory(self.config_dir, self.root, self.hook_defs, _load(self.observed_path, {}))
        self.repo = repo.Repo(store_factory=store_factory, home=self.home)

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


def approvals_for(ctx, timeout):
    """{capability id: status} das aprovações da Sincronização para este alvo (rejeitado = bloqueado)."""
    out = {}

    def work():
        st = ctx.repo.store()
        if st is None:
            return
        names = {"skill": "skill:user:{}", "mcp": "mcp:user:{}", "plugin": "plugin:{}"}
        items = {i["id"]: i for i in st.config_items(["skill", "mcp", "plugin"])}
        for a in st.all_assignments():
            it = items.get(a["item_id"])
            if not it or a["machine"] != ctx.target:
                continue
            nm = it["name"].split(":", 1)[1] if it["kind"] in ("mcp", "plugin") else it["name"]
            out[names[it["kind"]].format(nm)] = a["status"]
    _bounded(work, timeout)
    return out


def _bounded(fn, timeout):
    """Roda fn com teto de tempo. Lento/offline = segue sem (o chamador usa cache)."""
    box = {}

    def run():
        try:
            box["v"] = fn()
        except Exception as e:   # registrado, não engolido: o chamador olha box
            box["err"] = f"{type(e).__name__}: {e}"
    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        return None, f"store lento (> {timeout}s)"
    return box.get("v"), box.get("err")


def load_config(ctx, draft=False, timeout=None):
    """(config aprovada|rascunho|None, doc, meta). Com timeout: nunca espera a rede além dele."""
    if timeout is None:
        doc, meta = ctx.repo.project(ctx.name)
    else:
        got, err = _bounded(lambda: ctx.repo.project(ctx.name), timeout)
        if got is None:
            ctx.repo._st, ctx.repo._factory = None, None          # daqui em diante: só cache
            ctx.repo.offline_reason = err or "store indisponível"
            doc, meta = ctx.repo.project(ctx.name)
        else:
            doc, meta = got
    if not doc:
        return None, None, meta
    return (doc["draft"] if draft else doc.get("approved")), doc, meta


def do_resolve(ctx, cfg, run=None, approvals=None):
    return resolver.resolve(ctx.inventory, cfg, profiles=ctx.repo.profiles(), policy=ctx.policy,
                            approvals=approvals, local=ctx.local, run=run)


# ---- saída ---------------------------------------------------------------------------------
def _src(meta):
    if not meta:
        return "?"
    if meta["source"] == "cache":
        return f"cache local há {meta.get('age_hours')} h (DESATUALIZADO: {meta.get('reason')})"
    if meta["source"] == "none":
        return f"nenhuma (sem rede e sem cache: {meta.get('reason')})"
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
        print(f"publicado para o PWA: {ctx.target} ({len(account)} da conta) + {ctx.project} ({len(proj)} do projeto)")
        return 0
    items = [i for i in ctx.inventory if not a.kind or i["kind"] == a.kind]
    if a.action == "inspect":
        cid = ctx.find(None, a.name)
        print(json.dumps(next(i for i in items if i["id"] == cid), indent=2, ensure_ascii=False))
        return 0
    if a.json:
        print(json.dumps(items, indent=2, ensure_ascii=False))
        return 0
    for i in items:
        flags = ("obrig " if i["mandatory"] else "") + ("" if i["available"] else "INDISP ")
        print(f"{i['id']:60} {flags}{i.get('description', '')[:60]}")
    print(f"{len(items)} capacidades ({ctx.target})")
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
    doc, meta = ctx.repo.project(ctx.name)
    if a.action == "inspect":
        print(json.dumps({"project": ctx.project, "identity": ctx.how, "account": ctx.account,
                          "target": ctx.target, "source": _src(meta),
                          "draft": doc and doc["draft"], "approved": doc and doc["approved"],
                          "pending_changes": doc and model.diff(doc.get("approved"), doc["draft"]),
                          "revisions": [r["revision"] for r in (doc or {}).get("revisions", [])]},
                         indent=2, ensure_ascii=False))
        return 0
    if a.action == "verify":
        return verify(ctx, bench=a.bench)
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
        pending = model.diff(doc.get("approved"), doc["draft"])
        if doc.get("approved") and not pending:
            print("nada a aprovar: o rascunho é igual à configuração aprovada")
            return 0
        doc = model.approve(doc, now)
    elif a.action == "rollback":
        doc = model.rollback(doc, int(a.revision), now)
    ctx.repo.save_project(ctx.name, doc, base)
    state = f"aprovada rev {doc['approved']['revision']}" if a.action in ("approve", "rollback") else "rascunho salvo"
    print(f"{ctx.name}: {state}")
    if a.action not in ("approve", "rollback"):
        print("  pendente de aprovação:", json.dumps(model.diff(doc.get("approved"), doc["draft"]), ensure_ascii=False))
    return 0


def cmd_resolve(a):
    ctx = Ctx(a.dir)
    cfg, _doc, meta = load_config(ctx, draft=a.draft)
    run = {"enable": a.enable or [], "disable": a.disable or []} if (a.enable or a.disable) else None
    res = do_resolve(ctx, cfg, run=run, approvals=approvals_for(ctx, 5))
    if a.json:
        out = {"project": ctx.project, "account": ctx.account, "target": ctx.target, "tool": a.tool,
               "config_source": meta, "revision": (cfg or {}).get("revision"), **res}
        if res["mode"] != "passthrough":
            built = claude_adapter.build(res, ctx.inventory, ctx.hook_defs)   # sem segredos (local_mcp=None)
            out["claude"] = {"settings": built["settings"], "warnings": built["warnings"],
                             "argv_preview": claude_adapter.argv("<gen>", res["mode"], [])}
        print(json.dumps(out, indent=2, ensure_ascii=False))
    else:
        print_resolution(ctx, res, meta, show_all=a.all)
    return 0


def prepare_launch(ctx, timeout):
    """(argv extra do claude, env extra, linha de status) — ou (None, {}, motivo) para passthrough."""
    cfg, _doc, meta = load_config(ctx, timeout=timeout)
    if not cfg:
        return None, {}, f"amh: {ctx.project} sem configuração aprovada ({_src(meta)}) — iniciando como hoje"
    approvals = approvals_for(ctx, timeout) if meta["source"] == "remote" else {}
    res = do_resolve(ctx, cfg, approvals=approvals)
    built = claude_adapter.build(res, ctx.inventory, ctx.hook_defs,
                                 local_mcp=lambda n, s: catalog.local_mcp_config(ctx.config_dir, ctx.root, n, s),
                                 key=claude_adapter.digest_key(ctx.home) if res["mode"] == "strict" else b"")
    path, man, reused = claude_adapter.generate(built, ctx.project, ctx.account, {
        "target": ctx.target, "revision": cfg.get("revision"), "config_source": meta["source"],
        "stale": meta.get("stale", False)})
    c = man["counts"]
    line = (f"amh: {ctx.project} rev {cfg.get('revision')} [{res['mode']}] fonte={_src(meta)} — "
            f"plugins {c['enabledPlugins']}, skills off {c['skillOverrides_off']}, "
            f"MCP negados {c['deniedMcpServers']}, hooks opcionais {c['optional_hooks']} → {path}")
    for w in res["warnings"] + built["warnings"]:
        line += f"\n  ! {w}"
    return (path, res["mode"]), {"AMH_CAPS_DIR": path, "AMH_CAPS_PROJECT": ctx.project}, line


def cmd_launch(a):
    if a.tool != "claude":
        raise SystemExit(f"amh: launch {a.tool}: adaptador ainda não implementado (só claude; veja a matriz)")
    binary = os.environ.get("AMH_CLAUDE_BIN", "claude")
    ctx = Ctx(a.dir)
    timeout = float(os.environ.get("AMH_CAPS_TIMEOUT", "3"))
    gen, extra_env, line = prepare_launch(ctx, timeout)
    print(line, file=sys.stderr)
    args = list(a.args)
    if args[:1] == ["--"]:
        args = args[1:]
    cmd = [binary, *args] if gen is None else claude_adapter.argv(gen[0], gen[1], args, binary)
    os.execvpe(binary, cmd, {**os.environ, **extra_env})


# ---- verificação real ----------------------------------------------------------------------
PROBE = ["-p", "reply with just: ok", "--model", "haiku", "--max-turns", "1",
         "--output-format", "stream-json", "--verbose"]


def _tree_usage(root_pid):
    """(descendentes, RSS dos descendentes em MiB) pelo ps — RSS somado NÃO é memória exclusiva."""
    out = subprocess.run(["ps", "-axo", "pid=,ppid=,rss="], capture_output=True, text=True).stdout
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


def probe(cmd, cwd, bench=False, interval=0.25):
    """Sessão real de laboratório (não capturada pela memória). Com bench, amostra a árvore de
    processos do início ao fim e guarda o PICO (uma sessão -p vive poucos segundos: medir depois
    dela acabar daria zero)."""
    env = {**os.environ, "AMH_NO_CAPTURE": "1"}
    t0 = time.time()
    p = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    peak = {"descendants": 0, "descendants_rss_mib": 0.0, "self_rss_mib": 0.0, "samples": 0}
    stop = threading.Event()

    def sample():
        while not stop.is_set() and p.poll() is None:
            n, rss = _tree_usage(p.pid)
            me = _rss(p.pid) or 0.0
            peak["samples"] += 1
            peak["descendants"] = max(peak["descendants"], n)
            peak["descendants_rss_mib"] = max(peak["descendants_rss_mib"], rss)
            peak["self_rss_mib"] = max(peak["self_rss_mib"], me)
            stop.wait(interval)
    th = threading.Thread(target=sample, daemon=True)
    if bench:
        th.start()
    init, result, init_s = None, None, None
    for line in p.stdout:
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if init is None and e.get("type") == "system" and e.get("subtype") == "init":
            init, init_s = e, round(time.time() - t0, 1)
        if e.get("type") == "result":
            result = e.get("subtype")
    p.wait(timeout=300)
    stop.set()
    usage = None
    if bench:
        th.join(2)
        usage = {"init_s": init_s, "total_s": round(time.time() - t0, 1), **peak,
                 "note": "pico durante a sessão; RSS somado não é memória exclusiva"}
        if not peak["samples"]:
            usage["note"] = "SEM AMOSTRAS: a sessão terminou antes da 1a medição — benchmark inválido"
    return init, usage, result


def _rss(pid):
    out = subprocess.run(["ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return round(int(out) / 1024, 1) if out.isdigit() else None


def compare(res, init, inventory=()):
    """desejado x observado, só pelo que o init da sessão diz. Tudo que carregou sem ter sido
    selecionado é divergência: 'conhecido' (devia estar desligado) ou 'desconhecido' (o catálogo
    não sabe que existe). Só o que é embutido no Claude Code fica de fora, e é contado à parte."""
    eff = res["effective"]
    known = {i["name"] for i in inventory}
    obs_mcp = {s["name"]: s.get("status") for s in init.get("mcp_servers", [])}
    obs_sk = set(init.get("skills", []))
    obs_pl = {p.get("source") or p.get("name") for p in init.get("plugins", [])}
    on_pl = {k for k, v in eff["plugins"].items() if v}
    builtin_pl = {x for x in obs_pl if str(x).endswith("@builtin")}
    want_mcp, want_sk = set(eff["mcp"]), set(eff["skills"])
    extra_mcp = set(obs_mcp) - want_mcp
    extra_pl = obs_pl - on_pl - builtin_pl
    builtin_sk = {x for x in obs_sk if ":" not in x and x not in known}
    extra_sk = obs_sk - want_sk - builtin_sk
    split = lambda xs: {"known": sorted(x for x in xs if x in known),           # noqa: E731
                        "unknown": sorted(x for x in xs if x not in known)}
    return {"mcp_selected_missing": sorted(want_mcp - set(obs_mcp)),
            "plugins_on_missing": sorted(on_pl - obs_pl),
            "mcp_not_selected_but_loaded": split(extra_mcp),
            "plugins_not_selected_but_loaded": split(extra_pl),
            "skills_not_selected_but_listed": split(extra_sk),
            "builtin": {"plugins": len(builtin_pl), "skills": len(builtin_sk)},
            "mcp_status": obs_mcp,
            "counts": {k: len(init.get(k, [])) for k in ("mcp_servers", "plugins", "skills", "slash_commands",
                                                          "agents", "tools")}}


def verify(ctx, bench=False):
    gen, _env, line = prepare_launch(ctx, float(os.environ.get("AMH_CAPS_TIMEOUT", "5")))
    print(line)
    binary = os.environ.get("AMH_CLAUDE_BIN", "claude")
    cmd = [binary, *PROBE] if gen is None else claude_adapter.argv(gen[0], gen[1], PROBE, binary)
    init, usage, result = probe(cmd, ctx.root, bench=bench)
    if not init:
        print(f"amh: a sessão não emitiu init (resultado={result}) — nada verificado")
        return 1
    observed = {"at": repo.now_iso(), "claude_code_version": init.get("claude_code_version"),
                "claudeai": sorted(s["name"] for s in init.get("mcp_servers", []) if s.get("source") == "claudeai")}
    repo.atomic_write(ctx.observed_path, model.canonical(observed))
    cfg, _doc, _meta = load_config(ctx, timeout=5)
    if gen is None or not cfg:
        print(json.dumps({"passthrough": True, "counts": compare({"effective": {
            "mcp": [], "mcp_denied": [], "skills_off": [], "skills": [], "plugins": {}}}, init)["counts"],
            "usage": usage}, indent=2, ensure_ascii=False))
        return 0
    res = do_resolve(ctx, cfg)
    cmp_ = compare(res, init, ctx.inventory)
    leaks = [x for k in ("mcp_not_selected_but_loaded", "plugins_not_selected_but_loaded",
                         "skills_not_selected_but_listed") for part in ("known", "unknown") for x in cmp_[k][part]]
    report = {**{k: v for k, v in cmp_.items() if k != "mcp_status"}, "result": result, "usage": usage,
              "at": observed["at"], "claude_code_version": observed["claude_code_version"],
              "revision": cfg.get("revision"), "leaks": len(leaks)}
    print(json.dumps(report, indent=2, ensure_ascii=False))
    try:
        ctx.repo.publish_observed(f"{ctx.target}|{ctx.project}", report)   # o PWA mostra desejado x observado
    except repo.OfflineError as e:
        print(f"amh: observado não publicado ({e}); fica só o relatório acima")
    print("OK: o observado bate com o desejado" if not leaks else f"DIVERGÊNCIA: {len(leaks)} item(ns) ativos indevidamente")
    return 0 if not leaks else 1


def parser():
    ap = argparse.ArgumentParser(prog="amh")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--dir", help="diretório do projeto (padrão: o atual)")
        return p
    c = common(sub.add_parser("capabilities"))
    c.add_argument("action", choices=("list", "inspect", "publish"))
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
                                       "approve", "rollback", "verify"))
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
    except (model.ModelError, repo.ConflictError, repo.OfflineError, claude_adapter.AdapterError) as e:
        print(f"amh: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
