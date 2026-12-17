"""Agent Capabilities: diagnóstico de redundâncias — só leitura, comprovado separado de possível,
colisão de nome nunca vira deduplicação, nenhum endereço de servidor sai do catálogo."""
import copy
import json
import os

from capabilities import catalog, cli, model, redundancy, resolver


def _w(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(obj if isinstance(obj, str) else json.dumps(obj))


def _skill(d, desc="d", name=None):
    _w(os.path.join(d, "SKILL.md"), f"---\nname: {name or os.path.basename(d)}\ndescription: {desc}\n---\nbody\n")


SECRET_URL = "https://mcp.example.invalid/x?token=FAKE-url-secret-0042"


def _env(tmp_path):
    cdir, p = tmp_path / "cfg", tmp_path / "p"
    # o mesmo plugin por dois marketplaces
    for mk in ("a", "b"):
        _w(str(p / f"dup-{mk}" / ".claude-plugin" / "plugin.json"), {"name": "dup"})
        _skill(str(p / f"dup-{mk}" / "skills" / "same"))
    # dois plugins que oferecem o mesmo servidor (mesma url) e um com o mesmo nome e url diferente
    for name, url in (("eng", SECRET_URL), ("prod", SECRET_URL), ("other", "https://elsewhere.invalid/mcp")):
        _w(str(p / name / ".mcp.json"), {"mcpServers": {"slack": {"type": "http", "url": url}}})
    # skill com o mesmo nome em duas origens, conteúdos diferentes; e duas idênticas
    _skill(str(cdir / "skills" / "handoff"), desc="minha")
    _skill(str(p / "eng" / "skills" / "handoff"), desc="do plugin")
    _skill(str(cdir / "skills" / "twin"), desc="igual")
    _skill(str(p / "prod" / "skills" / "twin-copy"), desc="igual", name="twin")
    plugins = {"dup@a": "dup-a", "dup@b": "dup-b", "eng@m": "eng", "prod@m": "prod", "other@m": "other"}
    _w(str(cdir / "settings.json"), {"enabledPlugins": {k: True for k in plugins}})
    _w(str(cdir / ".claude.json"), {"mcpServers": {"research": {"command": "python3"}}})
    _w(str(cdir / "plugins" / "installed_plugins.json"), {"version": 2, "plugins": {
        pid: [{"scope": "user", "installPath": str(p / d), "version": "1.2"}] for pid, d in plugins.items()}})
    proj = tmp_path / "proj"
    _w(str(proj / ".mcp.json"), {"mcpServers": {"research": {"command": "python3"}}})
    return catalog.inventory(str(cdir), str(proj), which=lambda c: "/usr/bin/" + c)


def _kinds(found):
    return {(f["level"], f["kind"], f["key"]) for f in found}


def test_proven_and_possible_are_separate(tmp_path):
    inv = _env(tmp_path)
    found = redundancy.diagnose(inv, account="mac:work")
    k = _kinds(found)
    assert ("proven", "plugin-multi-origin", "dup") in k
    ep = next(f for f in found if f["kind"] == "mcp-same-endpoint")
    assert {m["id"] for m in ep["members"]} == {"mcp:plugin:eng:slack", "mcp:plugin:prod:slack"}
    assert ("possible", "mcp-same-name", "slack") in k                  # o terceiro aponta para outro alvo
    assert ("possible", "skill-same-name", "handoff") in k
    twin = next(f for f in found if f["kind"] == "skill-same-content")
    assert {m["id"] for m in twin["members"]} == {"skill:user:twin", "skill:plugin:prod:twin-copy"}
    assert not any(f["kind"] == "skill-same-name" and f["key"] == "twin" for f in found)


def test_name_collision_keeps_both_ids(tmp_path):
    inv = _env(tmp_path)
    col = next(f for f in redundancy.diagnose(inv) if f["kind"] == "name-collision")
    assert {m["id"] for m in col["members"]} == {"mcp:user:research", "mcp:project:research"}
    assert {"mcp:user:research", "mcp:project:research"} <= {i["id"] for i in inv}   # nenhum id sumiu


def test_members_carry_origin_version_account_and_state(tmp_path):
    inv = _env(tmp_path)
    res = resolver.resolve(inv, {**model.empty_config(), "enable": ["plugin:dup@a"]})
    f = next(f for f in redundancy.diagnose(inv, res["decisions"], account="mac:work")
             if f["kind"] == "plugin-multi-origin")
    m = {x["id"]: x for x in f["members"]}
    assert m["plugin:dup@a"] == {**m["plugin:dup@a"], "version": "1.2", "account": "mac:work", "state": "enabled"}
    assert m["plugin:dup@b"]["state"] == "disabled"


def test_diagnosis_is_read_only_and_never_leaks_the_endpoint(tmp_path):
    inv = _env(tmp_path)
    before = copy.deepcopy(inv)
    found = redundancy.diagnose(inv, builtin_skills=["handoff"])
    assert inv == before
    blob = json.dumps({"inv": inv, "found": found})
    assert "FAKE-url-secret" not in blob and "mcp.example.invalid" not in blob
    assert any(f["kind"] == "skill-vs-builtin" for f in found)


def test_cli_redundancy_lists_without_changing_anything(tmp_path, monkeypatch, capsys):
    _env(tmp_path)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("AMH_CAPS_HOME", str(tmp_path / "h"))
    monkeypatch.setenv("AMH_CAPS_OFFLINE", "1")
    settings = (tmp_path / "cfg" / "settings.json").read_text()
    assert cli.main(["capabilities", "redundancy", "--json", "--dir", str(tmp_path / "proj")]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["summary"]["proven"] >= 3 and out["summary"]["collision"] == 1
    assert (tmp_path / "cfg" / "settings.json").read_text() == settings
