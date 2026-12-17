"""Agent Capabilities: perfis embutidos — os 11 originais intactos, os novos compõem sem ligar duplicatas,
respeitam proteção e overrides, e só avisam quando a conta não tem o componente."""
import hashlib

import pytest

from capabilities import model, resolver

ORIGINAL = ("base", "mobile-core", "web", "database", "analytics", "design", "games", "media", "maker",
            "learning", "infrastructure")
# hash canônico dos 11 perfis originais: mudar um deles muda o que projetos existentes recebem
ORIGINAL_SHA = "9a3f9e4fc01cbaad0bd071dbf52b04194a91a23e"
NEW = ("engineering-core", "documentation", "automation", "mobile-testing", "ai-research", "vector-search",
       "ml-cloud", "ai-agents", "security", "reverse-engineering", "observability", "data-engineering",
       "product", "research")


def _it(cid, kind, name, **kw):
    out = {"id": cid, "kind": kind, "source": cid.split(":")[1], "name": name, "plugin": None, "description": "",
           "available": True, "missing": [], "mandatory": False, "controllable": True}
    out.update(kw)
    return out


def _plugin(pid, on=True):
    return _it(f"plugin:{pid}", "plugin", pid, enabled_globally=on, components={})


@pytest.fixture
def inv():
    """Recorte do inventário real: duplicatas entre marketplaces, MCP de plugin, protegidos, skill de usuário."""
    pm_a, pm_b = "product-management@dir", "product-management@synced"
    return [
        _it("mcp:user:agent-memory-hub", "mcp", "agent-memory-hub", mandatory=True),
        _it("mcp:user:research", "mcp", "research"),
        _plugin("superpowers@claude-plugins-official"), _plugin("superpowers@other-market"),
        _it("skill:plugin:superpowers:tdd", "skill", "superpowers:tdd", plugin="superpowers@claude-plugins-official",
            also_plugins=["superpowers@other-market"]),
        _plugin("context7-plugin@context7-marketplace"),
        _it("mcp:plugin:context7-plugin:context7", "mcp", "plugin:context7-plugin:context7",
            plugin="context7-plugin@context7-marketplace"),
        _it("skill:user:handoff", "skill", "handoff"), _it("skill:user:verifica-nao-infere", "skill", "verifica-nao-infere"),
        _it("skill:user:agents", "skill", "agents"),
        _plugin(pm_a), _plugin(pm_b),
        _it("mcp:plugin:product-management:linear", "mcp", "plugin:product-management:linear", plugin=pm_a,
            also_plugins=[pm_b]),
        _it("mcp:plugin:product-management:slack", "mcp", "plugin:product-management:slack", plugin=pm_a,
            also_plugins=[pm_b]),
        _it("skill:plugin:product-management:write-spec", "skill", "product-management:write-spec", plugin=pm_a,
            also_plugins=[pm_b]),
        _plugin("claude-security@dir"), _plugin("reverse-engineering@dir"),
        _it("skill:plugin:reverse-engineering:re", "skill", "reverse-engineering:re", plugin="reverse-engineering@dir"),
        _it("mcp:project:research", "mcp", "research"),
    ]


def _res(inv, profiles=(), **kw):
    return resolver.resolve(inv, {**model.empty_config(), "profiles": list(profiles), **kw})


def test_original_profiles_are_unchanged():
    blob = model.canonical({n: model.BUILTIN_PROFILES[n] for n in ORIGINAL})
    assert hashlib.sha1(blob.encode()).hexdigest() == ORIGINAL_SHA


def test_every_profile_validates_and_never_selects_protected_or_project_mcp():
    assert set(ORIGINAL) | set(NEW) == set(model.BUILTIN_PROFILES)
    for name in NEW:
        p = model.validate_profile(name, model.BUILTIN_PROFILES[name])
        assert p["include"], name
        for pat in p["include"]:
            assert not pat.startswith(("mcp:project:", "mcp:*")), (name, pat)
            assert not model.matches(pat.replace("*", "x"), list(model.DEFAULT_PROTECTED)), (name, pat)


def test_engineering_core_picks_one_superpowers_install(inv):
    r = _res(inv, ["engineering-core"])
    on = {k for k, v in r["effective"]["plugins"].items() if v}
    assert "superpowers@claude-plugins-official" in on and "superpowers@other-market" not in on
    assert {"handoff", "verifica-nao-infere", "superpowers:tdd", "plugin:context7-plugin:context7"} <= \
        set(r["effective"]["skills"]) | set(r["effective"]["mcp"])


def test_ai_agents_does_not_take_the_unrelated_agents_skill(inv):
    assert "agents" in _res(inv, ["ai-agents"])["effective"]["skills_off"]


def test_product_selects_mcps_and_pulls_a_single_owner_plugin(inv):
    r = _res(inv, ["product"])
    on = {k for k, v in r["effective"]["plugins"].items() if v}
    assert on & {"product-management@dir", "product-management@synced"} == {"product-management@dir"}
    assert "plugin:product-management:linear" in r["effective"]["mcp"]
    assert "plugin:product-management:slack" in r["effective"]["mcp_denied"]       # MCP de plugin não vem junto
    assert r["decisions"]["skill:plugin:product-management:write-spec"]["state"] == "linked"


def test_shared_component_is_decided_once(inv):
    r = _res(inv, ["security", "reverse-engineering", "research"])
    assert r["effective"]["mcp"].count("research") == 1
    assert r["decisions"]["mcp:project:research"]["state"] == "disabled"           # .mcp.json só por id exato
    assert "research" not in r["effective"]["mcp_denied"]                            # nome ligado vence a negação
    assert "research" in r["effective"]["name_collisions"]


def test_protected_plugin_follows_global_config_whatever_the_profile(inv):
    r = _res(inv, ["engineering-core"], disable=["plugin:claude-security@*"])
    assert r["decisions"]["plugin:claude-security@dir"]["state"] == "enabled"


def test_component_of_protected_plugin_disabled_globally_does_not_turn_it_on(inv):
    # Bug: _dependencies ligava o plugin dono de qualquer componente pedido, inclusive o protegido
    # desligado na config global; protegido segue a config global nos dois sentidos.
    off = [i for i in inv if i["id"] != "plugin:claude-security@dir"] + [
        _plugin("claude-security@dir", on=False),
        _it("skill:plugin:claude-security:scan", "skill", "claude-security:scan", plugin="claude-security@dir")]
    r = _res(off, enable=["skill:plugin:claude-security:scan"])
    assert r["decisions"]["plugin:claude-security@dir"]["state"] == "disabled"
    assert r["decisions"]["skill:plugin:claude-security:scan"]["state"] == "disabled"
    assert any("protegido" in w for w in r["warnings"])


def test_project_override_beats_profile(inv):
    r = _res(inv, ["engineering-core"], disable=["skill:user:handoff"], enable=["plugin:reverse-engineering@dir"])
    assert "handoff" in r["effective"]["skills_off"]
    assert r["decisions"]["skill:plugin:reverse-engineering:re"]["state"] == "linked"


def test_profile_missing_on_this_account_only_warns(inv):
    work = [i for i in inv if i["id"] != "mcp:user:research"]
    r = _res(work, ["base", "security"])
    assert "perfil security: nada instalado aqui corresponde aos padrões" in r["warnings"]
    assert r["effective"]["mcp"] == ["agent-memory-hub"]


def test_unknown_profile_in_a_saved_config_only_warns(inv):
    r = _res(inv, ["base", "backend"])
    assert "perfil desconhecido: backend" in r["warnings"] and r["effective"]["mcp"] == ["agent-memory-hub"]


def test_every_new_profile_is_documented():
    import os
    doc = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "docs", "capabilities.md"),
               encoding="utf-8").read()
    for name in NEW:
        assert f"| `{name}` |" in doc, name
