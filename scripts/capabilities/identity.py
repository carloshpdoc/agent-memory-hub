"""
Agent Capabilities — who is starting where: project identity, account and target.

Project identity, first that applies:
  1. explicit: AMH_PROJECT env, or the local map ~/.config/amh/capabilities/local.json
     {"paths": {"/abs/dir": "<id>"}} (nothing is written into the user's repositories)
  2. normalized git remote of the repo root: "github.com/owner/repo". Every clone and every git
     worktree of the same repo, on any machine, is the same project.
  3. no remote: "local/<dirname>-<sha8(realpath)>" — this machine and directory only.
Account: the Claude Code config in use. No CLAUDE_CONFIG_DIR = "default"; ~/.claude-work = "work".
CLAUDE_CONFIG_DIR=~/.claude is NOT the default account (validated: it behaves differently), so
it gets its own name. Target = "<host>" or "<host>:<account>", the same id config_sync uses.
"""
import hashlib
import json
import os
import re
import socket
import subprocess

ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/@:-]{0,199}$")


def normalize_remote(url):
    """git@host:o/r.git | https://user:tok@host/o/r | ssh://git@host:22/o/r -> host/o/r (minúsculo).
    Credenciais na URL são descartadas."""
    u = (url or "").strip()
    m = re.match(r"^[\w.+-]+@([\w.-]+):(?!//)(.+)$", u)
    if m:
        host, path = m.group(1), m.group(2)
    else:
        m = re.match(r"^[a-z][a-z0-9+.-]*://(?:[^@/]+@)?([^/:]+)(?::\d+)?/(.+)$", u, re.IGNORECASE)
        if not m:
            return None
        host, path = m.group(1), m.group(2)
    path = re.sub(r"\.git/?$", "", path.strip("/"))
    parts = [p for p in path.split("/") if p and p not in (".", "..")]
    if not parts:
        return None
    out = f"{host.lower()}/{'/'.join(parts).lower()}"
    return out if ID_RE.match(out) else None


def _git(args, cwd):
    try:
        r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def repo_root(path):
    return _git(["rev-parse", "--show-toplevel"], path) or os.path.realpath(path)


def project_id(path, env=os.environ, local_map=None):
    """(id, como foi determinado, raiz)."""
    root = repo_root(path)
    explicit = env.get("AMH_PROJECT")
    if explicit:
        if not ID_RE.match(explicit):
            raise ValueError(f"AMH_PROJECT inválido: {explicit!r}")
        return explicit, "AMH_PROJECT", root
    mapped = ((local_map or {}).get("paths") or {}).get(os.path.realpath(root))
    if mapped and ID_RE.match(mapped):
        return mapped, "mapa local", root
    remote = normalize_remote(_git(["config", "--get", "remote.origin.url"], root))
    if remote:
        return remote, "git remote", root
    real = os.path.realpath(root)
    base = re.sub(r"[^A-Za-z0-9._-]+", "-", os.path.basename(real))[:60] or "dir"
    return f"local/{base}-{hashlib.sha256(real.encode()).hexdigest()[:8]}", "diretório local", root


def account(env=os.environ):
    """Nome da conta. ~/.claude-<x> -> "<x>" (mesmo nome que o config_sync usa no alvo). Qualquer
    outro lugar, ou um nome que colidiria com "default", ganha um sufixo do caminho real: duas
    pastas diferentes nunca viram a mesma conta."""
    d = env.get("CLAUDE_CONFIG_DIR")
    if not d:
        return "default"
    real = os.path.realpath(os.path.expanduser(d))
    home = os.path.realpath(os.path.expanduser("~"))
    raw = os.path.basename(real)
    base = raw.lstrip(".")
    base = base[len("claude-"):] if base.startswith("claude-") else base
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", base)[:40] or "custom"
    standard = os.path.dirname(real) == home and raw.startswith(".claude")
    if not standard or name == "default":
        name = f"{name}-{hashlib.sha256(real.encode()).hexdigest()[:6]}"
    return name


def machine():
    return socket.gethostname()


def target(env=os.environ):
    acc = account(env)
    return machine() if acc == "default" else f"{machine()}:{acc}"


def safe_name(s):
    """Nome de arquivo seguro e sem colisão para um id qualquer (sem barras, sem '..')."""
    flat = re.sub(r"[^A-Za-z0-9._-]+", "_", s)[:80].strip("._") or "x"
    return f"{flat}-{hashlib.sha256(s.encode()).hexdigest()[:8]}"


def load_local_map(home):
    try:
        with open(os.path.join(home, "local.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}
