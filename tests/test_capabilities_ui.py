"""Agent Capabilities: o que o PWA recebe — quatro camadas (disponível medido, seleção e resolvido
calculados, observado medido), estimativa rotulada como tal, protegidas, redundâncias, sem segredos."""
import json
import os
import shutil
import subprocess

import pytest

from capabilities import model, repo, resolver, web
from store import sqlite as sq

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _it(cid, kind, name, **kw):
    out = {"id": cid, "kind": kind, "source": cid.split(":")[1], "name": name, "plugin": None, "description": "",
           "available": True, "missing": [], "mandatory": False, "controllable": True}
    out.update(kw)
    return out


INV = [
    _it("mcp:user:agent-memory-hub", "mcp", "agent-memory-hub", mandatory=True),
    _it("mcp:user:research", "mcp", "research", secret_keys=["API_TOKEN"]),
    _it("mcp:user:godot", "mcp", "godot"),
    _it("plugin:superpowers@claude-plugins-official", "plugin", "superpowers@claude-plugins-official",
        enabled_globally=True, components={"agents": 2, "skills": ["superpowers:tdd"]}),
    _it("skill:plugin:superpowers:tdd", "skill", "superpowers:tdd", plugin="superpowers@claude-plugins-official",
        description_len=400, model_invocable=True),
    _it("skill:user:handoff", "skill", "handoff", description_len=100, model_invocable=True),
    _it("skill:user:slash-only", "skill", "slash-only", description_len=9000, model_invocable=False),
    _it("plugin:claude-security@dir", "plugin", "claude-security@dir", enabled_globally=True, components={"agents": 17}),
    _it("hook:global:Stop:abcd1234", "hook", "Stop:x", controllable=False),
]


def _cfg(**kw):
    return {**model.empty_config(), **kw}


def test_layers_count_available_resolved_and_label_the_estimate():
    cfg = _cfg(profiles=["base", "security", "reverse-engineering"], enable=["plugin:superpowers@*"])
    res = resolver.resolve(INV, cfg)
    L = web.layers(INV, res, cfg, {})
    av, rs = L["available"], L["resolved"]
    assert (av["mcp"], av["skills"], av["skills_model"], av["plugins"], av["agents_plugin"]) == (3, 3, 2, 2, 19)
    assert av["skill_desc_chars"] == 500 and av["skill_desc_tokens_est"] == 125   # a skill só-comando não conta
    assert (rs["mcp"], rs["plugins"], rs["agents_plugin"]) == (2, 2, 19)
    assert L["provenance"] == {**L["provenance"], "available": "medido", "resolved": "calculado",
                               "skill_desc_tokens_est": "estimado", "observed_missing": "não verificado"}
    assert "DESCRIÇÕES DE SKILLS" in L["estimate_note"] and "Não é o prefixo" in L["estimate_note"]


def test_selection_shows_shared_components_dependencies_and_protected():
    cfg = _cfg(profiles=["security", "reverse-engineering", "nao-existe"])
    res = resolver.resolve(INV, cfg)
    sel = web.layers(INV, res, cfg, {})["selection"]
    assert sel["shared"] == {"mcp:user:research": ["security", "reverse-engineering"]}
    assert sel["profiles"]["nao-existe"] is None
    cfg2 = _cfg(enable=["skill:plugin:superpowers:tdd"], disable=["plugin:superpowers@*"])
    L2 = web.layers(INV, resolver.resolve(INV, _cfg(enable=["skill:plugin:superpowers:tdd"])), cfg2, {})
    assert L2["selection"]["dependencies"][0]["id"] == "plugin:superpowers@claude-plugins-official"
    assert L2["protected"] == [{"id": "plugin:claude-security@dir", "state": "enabled"}]


def test_passthrough_has_no_selection_or_resolved_layer():
    L = web.layers(INV, resolver.resolve(INV, None), {}, {})
    assert L["selection"] is None and L["resolved"] is None and L["available"]["mcp"] == 3


def test_old_published_inventory_is_flagged():
    old = [{k: v for k, v in i.items() if k not in ("description_len", "model_invocable")} for i in INV]
    assert web.layers(old, None, {}, {})["legacy_inventory"] is True


def test_preview_carries_layers_and_live_redundancy_states_without_secrets(tmp_path):
    rp = repo.Repo(store=sq.SqliteStore(path=str(tmp_path / "m.db")), home=str(tmp_path / "h"), machine="m")
    inv = INV + [_it("mcp:project:research", "mcp", "research")]
    rp.publish_inventory("mac", [i for i in inv if i["source"] != "project"])
    rp.publish_inventory("mac|github.com/o/a", [i for i in inv if i["source"] == "project"])
    name = model.item_name("github.com/o/a", "default")
    rp.save_project(name, model.new_project("github.com/o/a", "default", "a"), None)
    v = web.project_view(rp, name)
    assert v["layers"]["resolved"]["mcp"] == 1 and v["redundancy"]["summary"]["collision"] == 1   # rascunho vazio
    p = web.preview(rp, {"name": name, "target": "mac", "draft": {"profiles": ["security"]}})
    col = next(f for f in p["redundancy"]["findings"] if f["kind"] == "name-collision")
    states = {m["id"]: m["state"] for m in col["members"]}
    assert states == {"mcp:project:research": "disabled", "mcp:user:research": "enabled"}
    assert p["layers"]["resolved"]["mcp"] == 2
    assert "API_TOKEN" not in json.dumps({k: p[k] for k in ("layers", "redundancy")})


def test_pwa_script_is_valid_and_shows_every_provenance_label():
    js = open(os.path.join(ROOT, "dashboard", "static", "capabilities.js"), encoding="utf-8").read()
    for label in ("medido", "calculado", "estimado", "não verificado"):
        assert f"'{label}'" in js or f"tag('{label}')" in js, label
    assert "Redundâncias" in js and "Capacidades protegidas" in js and "prefixo" not in js.lower()
    html = open(os.path.join(ROOT, "dashboard", "static", "index.html"), encoding="utf-8").read()
    assert "capabilities.js?v=2" in html and "capabilities.css?v=2" in html
    node = shutil.which("node")
    if not node:
        pytest.skip("node ausente: sintaxe do JS não verificada")
    r = subprocess.run([node, "--check", os.path.join(ROOT, "dashboard", "static", "capabilities.js")],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
