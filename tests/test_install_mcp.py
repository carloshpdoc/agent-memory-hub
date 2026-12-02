"""scripts/install_mcp.py: registrar/remover só as entradas do hub, nunca tocar nas outras."""
import json

import install_mcp as im


def test_add_to_codex_is_idempotent():
    base = '[mcp_servers.outro]\ncommand = "x"\n'
    new, changed = im.add_to_codex(base, "/py", "/srv")
    assert changed and "[mcp_servers.agent-memory-hub]" in new and "mcp_servers.outro" in new
    again, changed2 = im.add_to_codex(new, "/py", "/srv")
    assert not changed2 and again == new   # segunda vez não mexe


def test_remove_from_codex_keeps_other_tables():
    text = ('[mcp_servers.outro]\ncommand = "x"\n\n'
            '[mcp_servers.agent-memory-hub]\ncommand = "/py"\nargs = ["/srv"]\n')
    new, changed = im.remove_from_codex(text, "agent-memory-hub")
    assert changed
    assert "agent-memory-hub" not in new
    assert "[mcp_servers.outro]" in new          # a outra tabela fica
    _, changed2 = im.remove_from_codex(new, "agent-memory-hub")
    assert not changed2                          # nada a remover na segunda vez


def test_add_to_cursor_only_when_free_and_keeps_others():
    cfg = {"mcpServers": {"outro": {"command": "y"}}}
    new, changed = im.add_to_cursor(cfg, "/py", "/srv")
    assert changed and "agent-memory-hub" in new["mcpServers"] and "outro" in new["mcpServers"]
    _, changed2 = im.add_to_cursor(new, "/py", "/srv")
    assert not changed2                          # nome já ocupado → não sobrescreve


def test_remove_from_cursor_keeps_others():
    cfg = {"mcpServers": {"outro": {"command": "y"}, "agent-memory-hub": {"command": "/py"}}}
    new, changed = im.remove_from_cursor(cfg, "agent-memory-hub")
    assert changed and list(new["mcpServers"]) == ["outro"]
    _, changed2 = im.remove_from_cursor(new, "agent-memory-hub")
    assert not changed2


def test_save_dry_run_writes_nothing(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text("original\n")
    verb = im._save(str(p), "novo", dry=True, backup=True)
    assert "dry-run" in verb and p.read_text() == "original\n"   # não gravou


def test_save_backs_up_then_writes(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text("original\n")
    im._save(str(p), "novo conteudo", dry=False, backup=True)
    assert p.read_text() == "novo conteudo"
    baks = list(tmp_path.glob("config.toml.bak-*"))
    assert len(baks) == 1 and baks[0].read_text() == "original\n"   # backup guarda o antigo
