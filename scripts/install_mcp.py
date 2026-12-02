#!/usr/bin/env python3
"""
agent-memory-hub — register the hub's MCP server in Codex and Cursor, idempotently.

Claude Code gets memory through its hooks (and `claude mcp add`); Codex and Cursor only
*send* sessions to the hub unless they can query it. This adds the stdio server
(scripts/mcp_server.py) to:
  Codex   ~/.codex/config.toml   [mcp_servers.agent-memory-hub]
  Cursor  ~/.cursor/mcp.json     mcpServers["agent-memory-hub"]
Only for tools installed on this machine (config dir exists). Never edits or removes an
existing entry with the same name, and leaves every other server untouched. Restart the
app afterwards.

Also registers the Agent Console partner server (app/dist/partnerMcp.js, built by
`npm run build` in app/) as `agent-console` in Claude Code (user scope) and Codex, so a
terminal session can delegate to another agent that runs in the console. The call waits
for the result: Codex gets tool_timeout_sec above the console's wait; Claude Code's stdio
limits (30 min idle, ~28 h total, backgrounded after 2 min) already cover it.

Config: CODEX_CONFIG, CURSOR_MCP (override the paths above).
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
NAME = "agent-memory-hub"
SERVER = os.path.join(HERE, "mcp_server.py")
CONSOLE = "agent-console"
CONSOLE_SCRIPT = os.path.join(os.path.dirname(HERE), "app", "dist", "partnerMcp.js")
CONSOLE_TIMEOUT_SEC = 1500   # acima da espera do console (20 min) + margem


def codex_block(python, server):
    return (f'\n[mcp_servers.{NAME}]\n'
            f'command = {json.dumps(python)}\n'
            f'args = [{json.dumps(server)}]\n')


def add_to_codex(text, python, server):
    """Returns (new_text, changed). Appends the table only if it isn't there yet."""
    if f"[mcp_servers.{NAME}]" in text:
        return text, False
    return text.rstrip("\n") + "\n" + codex_block(python, server), True


def stable_node(found, shim=os.path.expanduser("~/.local/share/mise/shims/node")):
    """O node a gravar na config: o shim do mise quando o node vem de uma instalação do mise
    (o caminho com a versão quebra no próximo upgrade); senão o que o PATH achou."""
    if found and "/mise/installs/" in found and os.path.exists(shim):
        return shim
    return found


def add_console_to_codex(text, node, script):
    """Returns (new_text, changed). The partner server, with a tool timeout that covers the wait.
    The table is ours: a stale one (old node path) is rewritten in place."""
    header = f"[mcp_servers.{CONSOLE}]"
    block = (f'{header}\n'
             f'command = {json.dumps(node)}\n'
             f'args = [{json.dumps(script)}, "--from", "codex"]\n'
             f'tool_timeout_sec = {CONSOLE_TIMEOUT_SEC}\n')
    start = text.find(header)
    if start < 0:
        return text.rstrip("\n") + "\n\n" + block, True
    nxt = text.find("\n[", start + len(header))
    end = len(text) if nxt < 0 else nxt + 1
    old = text[start:end]
    if old.rstrip("\n") == block.rstrip("\n"):
        return text, False
    return text[:start] + block + ("\n" if nxt >= 0 else "") + text[end:], True


def console_claude_argv(node, script):
    """`claude mcp add-json` for the partner server, user scope (every project)."""
    entry = {"type": "stdio", "command": node, "args": [script, "--from", "claude"]}
    return ["claude", "mcp", "add-json", "--scope", "user", CONSOLE, json.dumps(entry)]


def add_to_cursor(cfg, python, server):
    """Returns (new_cfg, changed). Adds the server only if the name is free."""
    if not isinstance(cfg, dict):
        raise ValueError("mcp.json não é um objeto JSON")
    servers = cfg.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        raise ValueError("mcpServers não é um objeto JSON")
    if NAME in servers:
        return cfg, False
    servers[NAME] = {"command": python, "args": [server]}
    return cfg, True


def remove_from_codex(text, name):
    """Returns (new_text, changed). Remove só a tabela [mcp_servers.<name>] — as outras ficam."""
    header = f"[mcp_servers.{name}]"
    start = text.find(header)
    if start < 0:
        return text, False
    line_start = text.rfind("\n", 0, start) + 1   # começo da linha do header
    nxt = text.find("\n[", start + len(header))
    end = len(text) if nxt < 0 else nxt + 1
    return (text[:line_start].rstrip("\n") + ("\n" if text[:line_start].strip() else "")
            + text[end:].lstrip("\n")), True


def remove_from_cursor(cfg, name):
    """Returns (new_cfg, changed). Tira só a nossa entrada; o resto do mcpServers fica."""
    servers = cfg.get("mcpServers") if isinstance(cfg, dict) else None
    if not isinstance(servers, dict) or name not in servers:
        return cfg, False
    del servers[name]
    return cfg, True


def _save(path, content, dry, backup):
    """Grava com backup (padrão) e respeitando --dry-run. Backup só se o arquivo já existe."""
    if dry:
        return "(dry-run) escreveria"
    if backup and os.path.exists(path):
        bak = f"{path}.bak-{time.strftime('%Y%m%d%H%M%S')}"
        shutil.copy2(path, bak)
    with open(path, "w") as f:
        f.write(content)
    return "gravado" + (f" (backup {os.path.basename(path)}.bak-…)" if backup and os.path.exists(path) else "")


def _codex_path():
    return os.environ.get("CODEX_CONFIG") or os.path.expanduser("~/.codex/config.toml")


def _cursor_path():
    return os.environ.get("CURSOR_MCP") or os.path.expanduser("~/.cursor/mcp.json")


def install(opts):
    # the PATH entry (e.g. /opt/homebrew/bin/python3) survives Python upgrades; the
    # resolved sys.executable (.../python@3.14/...) would break on the next one
    python = shutil.which("python3") or sys.executable
    done = []

    codex = _codex_path()
    if os.path.isdir(os.path.dirname(codex)):
        text = open(codex).read() if os.path.exists(codex) else ""
        new, changed = add_to_codex(text, python, SERVER)
        verb = _save(codex, new, opts.dry, opts.backup) if changed else "já registrado"
        done.append(f"Codex  {verb}  ({codex})")

    cursor = _cursor_path()
    if os.path.isdir(os.path.dirname(cursor)):
        cfg = json.load(open(cursor)) if os.path.exists(cursor) else {}
        new, changed = add_to_cursor(cfg, python, SERVER)
        verb = _save(cursor, json.dumps(new, indent=4) + "\n", opts.dry, opts.backup) if changed else "já registrado"
        done.append(f"Cursor {verb}  ({cursor})")

    done += install_console(opts)

    for line in done or ["nem Codex nem Cursor instalados nesta máquina; nada a fazer"]:
        print(f"    {line}")
    if done and not opts.dry:
        print("    reinicie o app para carregar as tools do hub")
    return 0


def install_console(opts):
    """Partner server in Claude Code and Codex. Skipped with a reason when the app isn't built."""
    node = stable_node(shutil.which("node"))
    if not os.path.exists(CONSOLE_SCRIPT) or not node:
        why = "app não compilado (rode npm run build em app/)" if node else "node não está no PATH"
        return [f"agent-console não registrado: {why}"]
    out = []
    codex = _codex_path()
    if os.path.isdir(os.path.dirname(codex)):
        text = open(codex).read() if os.path.exists(codex) else ""
        new, changed = add_console_to_codex(text, node, CONSOLE_SCRIPT)
        verb = _save(codex, new, opts.dry, opts.backup) if changed else "já registrado"
        out.append(f"Codex  agent-console {verb}")
    if shutil.which("claude"):
        got = subprocess.run(["claude", "mcp", "get", CONSOLE], capture_output=True, text=True)
        present = got.returncode == 0
        current = present and f"Command: {node}\n" in got.stdout
        if not current and opts.dry:
            out.append(f"Claude agent-console (dry-run) {'corrigiria' if present else 'registraria'} (escopo user)")
            return out
        if not current:
            if present:   # registro nosso com outro node: refaz
                subprocess.run(["claude", "mcp", "remove", CONSOLE, "-s", "user"], capture_output=True, text=True)
            r = subprocess.run(console_claude_argv(node, CONSOLE_SCRIPT), capture_output=True, text=True)
            if r.returncode != 0:
                out.append(f"Claude agent-console FALHOU: {(r.stderr or r.stdout).strip()[:200]}")
                return out
        state = "já registrado" if current else "corrigido" if present else "registrado"
        out.append(f"Claude agent-console {state} (escopo user)")
    return out


def uninstall(opts):
    """Remove SÓ as entradas do hub (agent-memory-hub e agent-console). As outras ficam."""
    done = []
    codex = _codex_path()
    if os.path.exists(codex):
        text = open(codex).read()
        new = text
        for name in (NAME, CONSOLE):
            new, changed = remove_from_codex(new, name)
        if new != text:
            verb = _save(codex, new, opts.dry, opts.backup)
            done.append(f"Codex  entradas do hub removidas · {verb}  ({codex})")
        else:
            done.append(f"Codex  nada do hub para remover  ({codex})")

    cursor = _cursor_path()
    if os.path.exists(cursor):
        try:
            cfg = json.load(open(cursor))
        except (json.JSONDecodeError, OSError) as e:
            done.append(f"Cursor mcp.json ilegível, não mexi: {e}")
            cfg = None
        if cfg is not None:
            cfg, changed = remove_from_cursor(cfg, NAME)
            if changed:
                verb = _save(cursor, json.dumps(cfg, indent=4) + "\n", opts.dry, opts.backup)
                done.append(f"Cursor entrada do hub removida · {verb}  ({cursor})")
            else:
                done.append(f"Cursor nada do hub para remover  ({cursor})")

    if shutil.which("claude") and not opts.dry:
        r = subprocess.run(["claude", "mcp", "remove", CONSOLE, "-s", "user"], capture_output=True, text=True)
        done.append("Claude agent-console removido (escopo user)" if r.returncode == 0
                    else "Claude agent-console não estava registrado")
    elif shutil.which("claude"):
        done.append("Claude agent-console (dry-run) removeria (escopo user)")

    for line in done or ["nada instalado nesta máquina"]:
        print(f"    {line}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Registra (ou remove) os MCP servers do hub nos clientes.")
    ap.add_argument("--dry-run", action="store_true", help="mostra o que faria, sem gravar")
    ap.add_argument("--uninstall", action="store_true", help="remove só as entradas do hub")
    ap.add_argument("--no-backup", action="store_true", help="não faz backup .bak antes de sobrescrever")
    ap.add_argument("--verify", action="store_true", help="roda `amh doctor` ao final")
    args = ap.parse_args(argv)
    args.dry = args.dry_run
    args.backup = not args.no_backup

    rc = uninstall(args) if args.uninstall else install(args)

    if args.verify and not args.dry:
        print("    --- verificação (doctor) ---")
        rc = subprocess.call([sys.executable, os.path.join(HERE, "doctor.py")]) or rc
    return rc


if __name__ == "__main__":
    sys.exit(main())
