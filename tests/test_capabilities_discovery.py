"""Agent Capabilities: descoberta de skills de plugin por formato de manifesto, nome de registro
(o do manifesto, não o do id de instalação) e contas separadas. Só arquivos; nada de rede."""
import json
import os

import pytest

from capabilities import catalog, model, resolver


def _w(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(obj if isinstance(obj, str) else json.dumps(obj))


def _skill(d, name=None, desc="d", extra=""):
    _w(os.path.join(d, "SKILL.md"), f"---\nname: {name or os.path.basename(d)}\ndescription: {desc}\n{extra}---\nbody\n")


def _account(root, plugins, marketplaces=None):
    """Uma conta: installed_plugins.json apontando para as pastas dadas e (opcional) marketplaces."""
    cdir = os.path.join(root, "cfg")
    _w(os.path.join(cdir, "settings.json"), {"enabledPlugins": {pid: True for pid in plugins}})
    _w(os.path.join(cdir, ".claude.json"), {})
    _w(os.path.join(cdir, "plugins", "installed_plugins.json"), {"version": 2, "plugins": {
        pid: [{"scope": "user", "installPath": path, "version": "1"}] for pid, path in plugins.items()}})
    known = {}
    for market, entries in (marketplaces or {}).items():
        loc = os.path.join(root, "markets", market)
        _w(os.path.join(loc, ".claude-plugin", "marketplace.json"), {"name": market, "plugins": entries})
        known[market] = {"installLocation": loc}
    _w(os.path.join(cdir, "plugins", "known_marketplaces.json"), known)
    return cdir


def _by(inv):
    return {i["id"]: i for i in inv}


@pytest.fixture
def plugins(tmp_path):
    p = tmp_path / "p"
    # 1. convenção: skills/<x>/SKILL.md; manifesto com outro nome; SKILL.md fora de skills/ não registrado
    conv = p / "conv"
    _w(str(conv / ".claude-plugin" / "plugin.json"), {"name": "conv-rt"})
    _skill(str(conv / "skills" / "alpha"))
    _skill(str(conv / "extra" / "orphan"))
    _w(str(conv / ".mcp.json"), {"mcpServers": {"srv": {"command": "python3"}}})
    # 2. plugin.json declara skills aninhadas (caminho de skill) e uma pasta de skills
    decl = p / "decl"
    _w(str(decl / ".claude-plugin" / "plugin.json"),
       {"name": "decl", "skills": ["./skills/eng/tdd", "./more", "../fora", "./nao-existe"]})
    _skill(str(decl / "skills" / "eng" / "tdd"))
    _skill(str(decl / "skills" / "eng" / "undeclared"))
    _skill(str(decl / "more" / "m1"))
    _skill(str(decl / "more" / "m2"), extra="disable-model-invocation: true\n")
    # 3. skill na raiz do plugin (skills: ["./"])
    rootp = p / "rootp"
    _w(str(rootp / ".claude-plugin" / "plugin.json"), {"name": "humano", "skills": ["./"]})
    _skill(str(rootp), name="humano", desc=">\n  linha um\n  linha dois\n")
    # 4. sem plugin.json: o marketplace.json declara as skills
    mk = p / "mk"
    _skill(str(mk / "router"))
    _skill(str(mk / "skills" / "godot" / "gd"))
    return {"conv@m": str(conv), "decl@m": str(decl), "rootp@m": str(rootp), "mk@market": str(mk)}


@pytest.fixture
def inv(tmp_path, plugins):
    cdir = _account(str(tmp_path / "a"), plugins, {
        "market": [{"name": "mk", "source": "./", "skills": ["./router", "./skills/godot/gd"]}]})
    skipped = []
    return catalog.inventory(cdir, which=lambda c: "/usr/bin/" + c, skipped=skipped), skipped


def test_conventional_skills_use_manifest_name_but_keep_install_id(inv):
    by = _by(inv[0])
    a = by["skill:plugin:conv:alpha"]                       # id: estável (nome do id de instalação)
    assert a["name"] == "conv-rt:alpha" and a["registered_by"] == "convenção"
    assert by["plugin:conv@m"]["runtime_name"] == "conv-rt"


def test_plugin_mcp_name_is_what_the_session_registers(inv):
    by = _by(inv[0])
    assert by["mcp:plugin:conv:srv"]["name"] == "plugin:conv-rt:srv"   # o deniedMcpServers casa por este nome


def test_skill_md_outside_any_rule_is_discovered_not_registered(inv):
    by = _by(inv[0])
    assert "skill:plugin:conv:orphan" not in by
    assert by["plugin:conv@m"]["components"]["skill_md_unregistered"] == 1


def test_plugin_json_declared_paths_register_nested_skills_and_skill_folders(inv):
    by, skipped = _by(inv[0]), inv[1]
    assert {"skill:plugin:decl:tdd", "skill:plugin:decl:m1", "skill:plugin:decl:m2"} <= set(by)
    assert "skill:plugin:decl:undeclared" not in by
    comp = by["plugin:decl@m"]["components"]
    assert comp["skills_by"] == {"plugin.json": 3} and comp["skill_md_unregistered"] == 1
    whys = {s["why"] for s in skipped if "decl@m" in s["what"]}
    assert whys == {"caminho fora do plugin", "caminho declarado não existe"}


def test_root_skill_takes_frontmatter_name_and_block_description(inv):
    s = _by(inv[0])["skill:plugin:rootp:humano"]
    assert s["name"] == "humano:humano" and s["registered_by"] == "plugin.json"
    assert s["description"] == "linha um linha dois" and s["description_len"] == len("linha um linha dois")


def test_marketplace_entry_declares_skills_of_a_plugin_without_manifest(inv):
    by = _by(inv[0])
    assert by["skill:plugin:mk:router"]["registered_by"] == "marketplace.json"
    assert by["skill:plugin:mk:gd"]["name"] == "mk:gd"
    assert by["plugin:mk@market"]["components"]["skills_by"] == {"marketplace.json": 2}


def test_disable_model_invocation_is_recorded(inv):
    by = _by(inv[0])
    assert by["skill:plugin:decl:m2"]["model_invocable"] is False
    assert by["skill:plugin:decl:m1"]["model_invocable"] is True


def test_plugin_on_brings_declared_skills_as_linked(inv):
    r = resolver.resolve(inv[0], {**model.empty_config(), "enable": ["plugin:mk@market"]})
    assert r["decisions"]["skill:plugin:mk:gd"]["state"] == "linked"
    assert "mk:gd" in r["effective"]["skills"]


def test_denied_plugin_mcp_uses_runtime_name(inv):
    r = resolver.resolve(inv[0], {**model.empty_config(), "profiles": ["base"]})
    assert "plugin:conv-rt:srv" in r["effective"]["mcp_denied"]
    assert "plugin:conv:srv" not in r["effective"]["mcp_denied"]


def test_two_accounts_have_their_own_inventory(tmp_path, plugins):
    """Uma capacidade só de uma conta não é exigida na outra; ids iguais quando o plugin é o mesmo."""
    a = catalog.inventory(_account(str(tmp_path / "pessoal"), plugins), which=lambda c: None)
    b = catalog.inventory(_account(str(tmp_path / "work"), {"conv@m": plugins["conv@m"]}), which=lambda c: None)
    ia, ib = {i["id"] for i in a}, {i["id"] for i in b}
    assert ib <= ia and "plugin:decl@m" in ia - ib
    assert _by(a)["skill:plugin:conv:alpha"]["name"] == _by(b)["skill:plugin:conv:alpha"]["name"]


def test_marketplace_without_declaration_falls_back_to_convention(tmp_path):
    p = tmp_path / "plain"
    _skill(str(p / "skills" / "one"))
    inv = catalog.inventory(_account(str(tmp_path / "a"), {"plain@nowhere": str(p)}), which=lambda c: None)
    by = _by(inv)
    assert by["skill:plugin:plain:one"]["name"] == "plain:one"
    assert by["plugin:plain@nowhere"]["runtime_name"] == "plain"
