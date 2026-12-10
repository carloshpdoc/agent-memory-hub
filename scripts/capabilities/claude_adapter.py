"""
Agent Capabilities — Claude Code adapter (validated on 2.1.341, see docs/adr/0001).

hybrid (default): ONE generated --settings file, layered on top of the user's settings for this
  session only (nothing global changes):
    enabledPlugins   {id: true|false} for every installed plugin  (false also drops the plugin's
                     skills, MCP servers, hooks, agents and commands)
    skillOverrides   {name: "off"} for user/project skills not selected (gone from the skill
                     list and slash commands; plugin skills are not affected)
    deniedMcpServers [{serverName}] by exact name for every MCP not selected, including plugin
                     servers and claude.ai connectors (resource control, not a security boundary)
    hooks            the selected OPTIONAL hooks (additive: the user's hooks keep running)
strict: --strict-mcp-config --mcp-config <mcp.json> with only the selected user/local/project
  servers (no plugin servers, no claude.ai connectors) + the same --settings.

Generated files live in <gen>/<account>/<project>/<hash>/ (every level 0700, files 0600), named by
the hash of their content: a running session keeps its directory, a new config gets a new one, and
nothing is ever overwritten or renamed. Reuse requires every file to match what would be generated
NOW (not the manifest on disk, which whoever edited the files could also edit); otherwise a fresh
directory "<hash>.<timestamp>" is written next to it and the altered one is left for inspection.
mcp.json (strict only) carries the server credentials copied from the local user/local-scope
config, like ~/.claude.json itself; servers from a repository's .mcp.json are never copied
(that would run a cloned repo's command without Claude Code's trust prompt). manifest.json
never holds a credential.
"""
import copy
import hashlib
import hmac
import json
import os
import re
import tempfile
from datetime import datetime, timezone

from capabilities import identity, model

SECRET_KEY_RE = re.compile(r"(?i)(key|token|secret|password|passwd|auth|bearer|cookie|credential)")
OWN_FLAGS = ("--settings", "--mcp-config", "--strict-mcp-config", "--setting-sources")


class AdapterError(RuntimeError):
    pass


def gen_home(env=os.environ):
    return os.path.expanduser(env.get("AMH_GEN_HOME") or "~/.config/amh/generated")


def _sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def digest_key(home):
    """Chave aleatória local (0600) do HMAC dos segredos: o nome do diretório gerado aparece no argv
    (ps, arquivos de resurrect) e não pode permitir força bruta de uma credencial fraca."""
    path = os.path.join(home, ".digest-key")
    try:
        with open(path, encoding="utf-8") as f:
            key = bytes.fromhex(f.read().strip())
    except FileNotFoundError:
        key = None
    except (OSError, ValueError) as e:
        raise AdapterError(f"{path} ilegível ({type(e).__name__}); confira ou remova o arquivo à mão") from e
    if key is not None:
        if len(key) != 32:
            raise AdapterError(f"{path} não tem 32 bytes; confira ou remova o arquivo à mão")
        return key
    _private_dirs(home)
    key = os.urandom(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(key.hex())
    return key


def build(resolution, inventory, optional_hooks=None, local_mcp=None, key=b""):
    """{settings, mcp|None, warnings, secret_digest}. local_mcp(name, source) -> config (modo estrito)."""
    if resolution.get("mode") == "passthrough" or not resolution.get("effective"):
        raise AdapterError("projeto sem configuração aprovada: nada a gerar (o agente inicia como hoje)")
    eff, mode = resolution["effective"], resolution["mode"]
    items = {i["id"]: i for i in inventory}
    warnings = []
    settings = {"enabledPlugins": dict(sorted(eff["plugins"].items())),
                "skillOverrides": {n: "off" for n in eff["skills_off"]}}
    for name in eff["hooks"]:
        h = (optional_hooks or {}).get(name)
        if not h or not h.get("event") or not h.get("command"):
            warnings.append(f"hook opcional {name}: definição ausente nesta máquina")
            continue
        entry = {"type": "command", "command": h["command"]}
        if isinstance(h.get("timeout"), int):
            entry["timeout"] = h["timeout"]
        settings.setdefault("hooks", {}).setdefault(h["event"], []).append(
            {"matcher": h.get("matcher", ""), "hooks": [entry]})
    mcp, secret_digest = None, ""
    if mode == "hybrid":
        settings["deniedMcpServers"] = [{"serverName": n} for n in eff["mcp_denied"]]
    else:
        mcp, secrets = {"mcpServers": {}}, []
        for cid, it in sorted(items.items()):
            if it["kind"] != "mcp" or it["name"] not in eff["mcp"]:
                continue
            if it["source"] not in ("user", "local"):
                why = ("servidor do .mcp.json do repositório: no estrito ele rodaria sem o prompt de confiança;"
                       " use o modo híbrido ou adicione com `claude mcp add --scope local`") \
                    if it["source"] == "project" else f"modo estrito não carrega servidores de {it['source']}"
                warnings.append(f"{it['name']}: {why}")
                continue
            cfg = copy.deepcopy((local_mcp or (lambda n, s: None))(it["name"], it["source"]))
            if not isinstance(cfg, dict):
                warnings.append(f"{it['name']}: configuração local não encontrada")
                continue
            if cfg.get("url") and not cfg.get("type"):
                cfg["type"] = "http"   # sem type, o Claude Code descarta em silêncio
            for section in ("env", "headers"):
                for k, v in (cfg.get(section) or {}).items():
                    if SECRET_KEY_RE.search(k):
                        mac = hmac.new(key, str(v).encode(), hashlib.sha256).hexdigest()
                        secrets.append(f"{it['name']}|{k}|{mac}")
            mcp["mcpServers"][it["name"]] = cfg
        secret_digest = _sha("\n".join(sorted(secrets)))[:16] if secrets else ""
    return {"settings": settings, "mcp": mcp, "warnings": warnings, "secret_digest": secret_digest,
            "mode": mode, "key": key}


def _redacted(mcp):
    out = copy.deepcopy(mcp)
    for cfg in (out or {}).get("mcpServers", {}).values():
        for section in ("env", "headers"):
            for k in list((cfg.get(section) or {})):
                if SECRET_KEY_RE.search(k):
                    cfg[section][k] = "<redacted>"
    return out


def content_hash(built):
    """Hash do que define a sessão. Segredos entram só como digest; no modo estrito o hash todo é
    HMAC com a chave local (um segredo fora de env/headers — args, url — não vira nome adivinhável)."""
    body = model.canonical({"settings": built["settings"], "mcp": _redacted(built["mcp"]),
                            "secrets": built["secret_digest"], "mode": built["mode"]})
    if built.get("mcp") is not None:
        body = model.canonical({"keyed": hmac.new(built.get("key") or b"", model.canonical(built["mcp"]).encode(),
                                                  hashlib.sha256).hexdigest(), "rest": body})
    return _sha(body)[:16]


def _files(built):
    out = {"settings.json": json.dumps(built["settings"], indent=2, sort_keys=True) + "\n"}
    if built["mcp"] is not None:
        out["mcp.json"] = json.dumps(built["mcp"], indent=2, sort_keys=True) + "\n"
    return out


def verify_dir(path, expected=None):
    """True se os arquivos batem. Com `expected` ({nome: conteúdo}), compara com o que seria gerado
    agora — a única checagem que quem editou os arquivos não consegue forjar. Sem ele, confere contra
    o manifest (detecta só corrupção)."""
    try:
        if expected is not None:
            want = {n: _sha(t) for n, t in expected.items()}
        else:
            with open(os.path.join(path, "manifest.json"), encoding="utf-8") as f:
                want = json.load(f)["files"]
        have = {n for n in os.listdir(path) if n != "manifest.json"}
        if have != set(want):
            return False
        for name, h in want.items():
            with open(os.path.join(path, name), encoding="utf-8") as f:
                if _sha(f.read()) != h:
                    return False
        return True
    except (OSError, ValueError, KeyError):
        return False


def _private_dirs(path):
    """Cria cada nível que faltar com 0700 (makedirs aplica o modo só ao último)."""
    parts = []
    while path and not os.path.isdir(path):
        parts.append(path)
        path = os.path.dirname(path)
    for d in reversed(parts):
        try:
            os.mkdir(d, 0o700)
        except FileExistsError:
            pass


def generate(built, project, account, meta, root=None, now=None):
    """Escreve (ou reaproveita) o diretório imutável. -> (path, manifest, reused)."""
    root = root or gen_home()
    h = content_hash(built)
    pdir = os.path.join(root, identity.safe_name(account), identity.safe_name(project))
    final = os.path.join(pdir, h)
    files = _files(built)
    manifest = {"schema": 1, "hash": h, "project": project, "account": account, "mode": built["mode"],
                "generated_at": (now or datetime.now(timezone.utc)).isoformat(),
                "files": {n: _sha(t) for n, t in files.items()}, "warnings": built["warnings"],
                "counts": {"enabledPlugins": sum(built["settings"]["enabledPlugins"].values()),
                           "skillOverrides_off": len(built["settings"]["skillOverrides"]),
                           "deniedMcpServers": len(built["settings"].get("deniedMcpServers", [])),
                           "mcpServers": len((built["mcp"] or {}).get("mcpServers", {})),
                           "optional_hooks": sum(len(v) for v in built["settings"].get("hooks", {}).values())},
                **{k: meta.get(k) for k in ("target", "revision", "config_source", "stale") if k in meta}}
    _private_dirs(pdir)
    if os.path.isdir(final):
        if verify_dir(final, files):
            return final, _read_manifest(final), True
        # alterado depois de gerado: não renomeia (pode estar em uso), escreve um novo ao lado
        final = f"{final}.{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f')}"
        manifest["warnings"] = manifest["warnings"] + [f"{h}: conteúdo alterado no disco; gerado de novo em"
                                                       f" {os.path.basename(final)}"]
    tmp = tempfile.mkdtemp(dir=pdir, prefix=".tmp-")
    try:
        for name, text in {**files, "manifest.json": json.dumps(manifest, indent=2, sort_keys=True) + "\n"}.items():
            p = os.path.join(tmp, name)
            with open(p, "w", encoding="utf-8") as f:
                f.write(text)
            os.chmod(p, 0o600)
        os.chmod(tmp, 0o700)
        try:
            os.rename(tmp, final)
        except OSError:
            # outra sessão gerou o mesmo conteúdo ao mesmo tempo: usa o dela se bate com o esperado
            if not verify_dir(final, files):
                raise
            _discard(tmp)
            return final, _read_manifest(final), True
    except BaseException:
        _discard(tmp)
        raise
    if not verify_dir(final, files):      # lê de volta: escrito é o que foi pedido
        raise AdapterError(f"{final}: o que foi gravado não confere com o gerado")
    return final, manifest, False


def _discard(tmp):
    """Remove SÓ o diretório temporário que esta chamada criou (nunca um dir de config em uso)."""
    if os.path.isdir(tmp) and os.path.basename(tmp).startswith(".tmp-"):
        for n in os.listdir(tmp):
            os.unlink(os.path.join(tmp, n))
        os.rmdir(tmp)


def _read_manifest(path):
    with open(os.path.join(path, "manifest.json"), encoding="utf-8") as f:
        return json.load(f)


def argv(gen_dir, mode, user_args, binary="claude"):
    """Linha de comando final. Argumentos do usuário (--resume, --continue, -r <id>, --model,
    --permission-mode...) seguem intactos, depois dos nossos. Conflito com as nossas flags = erro."""
    clash = [a for a in user_args if a.split("=", 1)[0] in OWN_FLAGS]
    if clash:
        raise AdapterError(f"{clash[0]} já é definido pelo amh launch para este projeto")
    out = [binary]
    if mode == "strict":
        out += ["--strict-mcp-config", "--mcp-config", os.path.join(gen_dir, "mcp.json")]
    return out + ["--settings", os.path.join(gen_dir, "settings.json"), *user_args]
