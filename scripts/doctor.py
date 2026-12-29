#!/usr/bin/env python3
"""
agent-memory-hub — diagnóstico do ambiente (`amh doctor`).

Mede a coisa em si (verifica-nao-infere): não diz "ok" porque um arquivo existe. Faz o
handshake MCP de verdade (sobe o server, `initialize` + `tools/list`, confere os nomes das
tools) e pinga o backend REAL pelo store (`session_ids`), que vale para Supabase e para o
SQLite local. Nunca modifica config. Nunca imprime valores de segredo — só se a variável
está presente. A leitura do .env e o acesso ao banco passam pelo store (store.config /
get_store), nunca por um atalho próprio — senão o diagnóstico furaria a abstração que ele
deveria checar.

Uso:
  amh doctor            relatório legível
  amh doctor --json     saída de máquina
  amh doctor --verbose  inclui detalhes (ex.: tools e caminhos)
Sai com código 1 se algum check obrigatório falhou (bom para CI).
"""
import json
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)

_C = sys.stdout.isatty() and os.environ.get("NO_COLOR") is None
def _c(s, code): return f"\033[{code}m{s}\033[0m" if _C else s
def _dim(s): return _c(s, "2")


def _env():
    """O env oficial do projeto (store.config faz o único load_env). Se o import falhar,
    cai para o ambiente do processo e o check de env registra o problema."""
    try:
        from store import config
        return dict(os.environ, **config.ENV), None
    except Exception as e:  # import quebrado é um sintoma, não é pra engolir
        return dict(os.environ), f"{type(e).__name__}: {e}"


class Report:
    """Coleta checks. Cada um: ok|warn|fail + detalhe. 'fail' obrigatório derruba o exit."""
    def __init__(self):
        self.checks = []

    def add(self, name, status, detail, hint="", required=True, extra=None):
        self.checks.append({"check": name, "status": status, "detail": detail,
                            "hint": hint, "required": required, "extra": extra or {}})

    @property
    def failed(self):
        return [c for c in self.checks if c["status"] == "fail" and c["required"]]


def _run(cmd, timeout=6):
    """Roda e devolve (rc, out, err). Erro nunca é engolido: vira texto."""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except FileNotFoundError:
        return 127, "", "não encontrado"
    except subprocess.TimeoutExpired:
        return -1, "", f"timeout {timeout}s"
    except OSError as e:  # erro visível, não silencioso
        return -2, "", f"{type(e).__name__}: {e}"


def check_runtimes(rep):
    py = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    ok = sys.version_info >= (3, 10)
    rep.add("python", "ok" if ok else "fail",
            f"{py} ({sys.executable})", "" if ok else "o projeto pede >=3.10")
    node = shutil.which("node")
    if node:
        rc, out, _ = _run([node, "--version"])
        rep.add("node", "ok" if rc == 0 else "warn", (out.strip() or node), required=False)
    else:
        rep.add("node", "warn", "não encontrado",
                "só necessário p/ o Agent Console (/parceiro)", required=False)


def check_build(rep):
    art = os.path.join(REPO, "app", "dist", "partnerMcp.js")
    exists = os.path.exists(art)
    rep.add("agent-console build", "ok" if exists else "warn",
            art if exists else "app/dist/partnerMcp.js ausente",
            "" if exists else "cd app && npm run build", required=False)


def _backend():
    """Sobe o store e mede um acesso real. Devolve (nome, n_sessions, ms, erro)."""
    try:
        from store import get_store
        s = get_store()
        t0 = time.time()
        n = len(s.session_ids())
        return getattr(s, "name", "?"), n, int((time.time() - t0) * 1000), None
    except Exception as e:  # conexão/credencial/schema quebrados → visível
        return None, None, None, f"{type(e).__name__}: {e}"


def check_backend(rep, verbose):
    name, n, ms, err = _backend()
    if err:
        rep.add("backend", "fail", err, "veja AMH_BACKEND e as variáveis dele no .env")
    else:
        rep.add("backend", "ok", f"{name} · {n} sessões · ping {ms}ms",
                extra={"backend": name, "sessions": n, "ping_ms": ms})
    return name


def check_embeddings(rep, store):
    """Pede um vetor de verdade. Fora do ar não derruba: a busca cai para texto."""
    if not store.can_embed:
        rep.add("embeddings", "warn", "não configurados: busca só por texto", required=False)
        return
    try:
        rep.add("embeddings", "ok", f"{len(store.embed('ok'))} dimensões", required=False)
    except Exception as e:
        rep.add("embeddings", "warn", f"{type(e).__name__}: {e}", "a busca segue só por texto", required=False)


def _mcp_handshake(env, server=None):
    """Sobe mcp_server.py e faz initialize + tools/list de verdade. Devolve (tools, erro)."""
    server = server or os.path.join(HERE, "mcp_server.py")
    if not os.path.exists(server):
        return None, "mcp_server.py ausente"
    reqs = (
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                    "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                               "clientInfo": {"name": "amh-doctor", "version": "1"}}}) + "\n"
        + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}) + "\n"
    )
    try:
        p = subprocess.run([sys.executable, server], input=reqs, capture_output=True,
                           text=True, timeout=15, env=env)
    except subprocess.TimeoutExpired:
        return None, "timeout no handshake (15s)"
    except OSError as e:
        return None, f"{type(e).__name__}: {e}"
    tools = None
    for line in p.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue  # ruído não engolido: só não é a resposta JSON-RPC
        if msg.get("id") == 2 and "result" in msg:
            tools = [t.get("name") for t in msg["result"].get("tools", [])]
    if tools is None:
        err = (p.stderr or "").strip().splitlines()
        return None, "sem resposta tools/list" + (f" · stderr: {err[-1]}" if err else "")
    return tools, None


def check_mcp(rep, env, verbose):
    tools, err = _mcp_handshake(env)
    if err:
        rep.add("mcp handshake", "fail", err, "o server não respondeu — cheque o backend/.env")
    else:
        rep.add("mcp handshake", "ok", f"{len(tools)} tools: {', '.join(tools)}"
                if verbose else f"{len(tools)} tools expostas", extra={"tools": tools})


def check_client_configs(rep, env):
    codex = env.get("CODEX_CONFIG") or os.path.expanduser("~/.codex/config.toml")
    if os.path.isdir(os.path.dirname(codex)):
        has = os.path.exists(codex) and "[mcp_servers.agent-memory-hub]" in open(codex).read()
        rep.add("codex config", "ok" if has else "warn",
                codex if has else f"sem a entrada em {codex}",
                "" if has else "python3 scripts/install_mcp.py", required=False)
    cursor = env.get("CURSOR_MCP") or os.path.expanduser("~/.cursor/mcp.json")
    if os.path.isdir(os.path.dirname(cursor)):
        has = False
        bad = False
        if os.path.exists(cursor):
            try:
                has = "agent-memory-hub" in (json.load(open(cursor)).get("mcpServers") or {})
            except (json.JSONDecodeError, OSError) as e:
                rep.add("cursor config", "warn", f"mcp.json ilegível: {e}", required=False)
                bad = True
        if not bad:
            rep.add("cursor config", "ok" if has else "warn",
                    cursor if has else f"sem a entrada em {cursor}",
                    "" if has else "python3 scripts/install_mcp.py", required=False)
    if shutil.which("claude"):
        rc, out, _ = _run(["claude", "mcp", "list"], timeout=10)
        has = rc == 0 and "agent-memory-hub" in out
        rep.add("claude config", "ok" if has else "warn",
                "agent-memory-hub registrado" if has else "não listado em `claude mcp list`",
                required=False)


def check_env(rep, env, backend, env_err):
    from store import REQUIRED
    required = REQUIRED.get(backend or (env.get("AMH_BACKEND") or "supabase").lower(), ())
    optional = ["EMBED_KEY", "EMBED_URL", "EMBED_FN_URL", "DATABASE_URL", "AMH_BACKEND", "S3_BUCKET"]
    if env_err:
        rep.add("env", "fail", f"store.config não carregou: {env_err}", "cheque o .env")
        return
    missing = [k for k in required if not env.get(k)]
    rep.add("env obrigatório", "ok" if not missing else "fail",
            ("presentes: " + ", ".join(k for k in required if env.get(k))) if not missing
            else "faltando: " + ", ".join(missing),
            "defina no .env (nunca commitado)")
    present_opt = [k for k in optional if env.get(k)]
    rep.add("env opcional", "ok", "presentes: " + (", ".join(present_opt) or "nenhum"),
            required=False)


def main(argv):
    as_json = "--json" in argv
    verbose = "--verbose" in argv
    env, env_err = _env()

    rep = Report()
    check_runtimes(rep)
    check_build(rep)
    backend = check_backend(rep, verbose)
    check_env(rep, env, backend, env_err)
    if backend:
        from store import get_store
        check_embeddings(rep, get_store())
    check_mcp(rep, env, verbose)
    check_client_configs(rep, env)

    if as_json:
        print(json.dumps({"ok": not rep.failed, "checks": rep.checks}, ensure_ascii=False, indent=2))
        return 1 if rep.failed else 0

    mark = {"ok": _c("✓", "32"), "warn": _c("⚠", "33"), "fail": _c("✗", "31")}
    print(_c("agent-memory-hub · doctor", "1") + "\n")
    for c in rep.checks:
        print(f"{mark[c['status']]} {c['check']:<20} {c['detail']}")
        if c["hint"] and c["status"] != "ok":
            print(_dim(f"    → {c['hint']}"))
    print()
    if rep.failed:
        print(_c(f"FALHOU: {len(rep.failed)} check(s) obrigatório(s).", "31"))
        return 1
    print(_c("OK: ambiente saudável.", "32"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
