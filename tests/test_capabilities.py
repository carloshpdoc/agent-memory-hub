"""Agent Capabilities: catalog, model, resolver, repo (real sqlite store), Claude adapter, CLI.
No network, no real agent (the real-agent checks are `amh project verify`, see docs/capabilities)."""
import json
import os
import re
import stat

import pytest

from capabilities import catalog, claude_adapter, cli, identity, model, repo, resolver
from store import sqlite as sq

SECRET = "FAKE-cred-marker-not-real-0042"
REAL_SECRET_RE = re.compile(re.escape(SECRET))
WHICH = lambda c: f"/usr/bin/{c}" if c in ("python3", "swiftlint") else None  # noqa: E731


def _w(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(obj if isinstance(obj, str) else json.dumps(obj))


def _skill(base, name, desc="d"):
    _w(os.path.join(base, name, "SKILL.md"), f"---\nname: {name}\ndescription: {desc}\n---\nbody\n")


@pytest.fixture(autouse=True)
def _no_parent_launch(monkeypatch):
    # a suíte pode rodar dentro de uma sessão aberta pelo launcher (AMH_LAUNCH_DEPTH=1 herdado)
    monkeypatch.delenv("AMH_LAUNCH_DEPTH", raising=False)
    monkeypatch.delenv("AMH_LAUNCH", raising=False)


@pytest.fixture
def env(tmp_path):
    """Uma conta Claude falsa (~/.claude-like), dois plugins, um projeto com .mcp.json e skill."""
    cdir, proj = tmp_path / "cfg", tmp_path / "proj"
    plug = tmp_path / "plugins"
    _w(str(cdir / "settings.json"), {
        "enabledPlugins": {"web-kit@mk": True, "games@mk": True},
        "hooks": {"SessionStart": [{"hooks": [{"type": "command",
                                               "command": "python3 ~/Development/agent-memory-hub/hooks/recall_session.py"}]}],
                  "Stop": [{"hooks": [{"type": "command", "command": "afplay done.aiff"}]}]}})
    for s in ("handoff", "swift-concurrency", "android-dev"):
        _skill(str(cdir / "skills"), s)
    _w(str(plug / "web-kit" / ".mcp.json"), {"mcpServers": {"browser": {"command": "python3"}}})
    _skill(str(plug / "web-kit" / "skills"), "ui")
    _skill(str(plug / "games" / "skills"), "level")
    _w(str(cdir / "plugins" / "installed_plugins.json"), {"version": 2, "plugins": {
        "web-kit@mk": [{"scope": "user", "installPath": str(plug / "web-kit"), "version": "1.0"}],
        "games@mk": [{"scope": "user", "installPath": str(plug / "games"), "version": "2.0"}]}})
    _w(str(cdir / ".claude.json"), {
        "mcpServers": {"agent-memory-hub": {"command": "python3"}, "godot": {"command": "godot-mcp-x"},
                       "supa": {"command": "python3", "env": {"API_TOKEN": SECRET}},
                       "browser": {"command": "python3"}, "remote": {"url": "https://example.invalid/mcp"}},
        "projects": {os.path.realpath(proj): {"mcpServers": {"local-one": {"command": "python3"}}}}})
    _w(str(proj / ".mcp.json"), {"mcpServers": {"proj-srv": {"command": "python3"}}})
    _skill(str(proj / ".claude" / "skills"), "fluent-practice")
    hooks = {"swift-lint": {"event": "PostToolUse", "matcher": "Edit|Write", "command": "swiftlint --quiet", "timeout": 30}}
    inv = catalog.inventory(str(cdir), str(proj), hooks, {"claudeai": ["claude.ai Gmail"]}, which=WHICH)
    return {"cdir": str(cdir), "proj": str(proj), "inv": inv, "hooks": hooks, "tmp": tmp_path}


def ids(inv, kind=None):
    return {i["id"] for i in inv if kind is None or i["kind"] == kind}


def res_of(env, cfg, **kw):
    return resolver.resolve(env["inv"], cfg, **kw)


def cfg(**kw):
    return {**model.empty_config(), **kw}


# ---- catálogo --------------------------------------------------------------------------------
def test_catalog_inventories_every_source_with_distinct_ids(env):
    i = ids(env["inv"])
    for cid in ("mcp:user:agent-memory-hub", "mcp:user:browser", "mcp:plugin:web-kit:browser", "mcp:local:local-one",
                "mcp:project:proj-srv", "mcp:claudeai:claude.ai Gmail", "skill:user:handoff",
                "skill:plugin:web-kit:ui", "skill:project:fluent-practice", "plugin:web-kit@mk",
                "hook:optional:swift-lint"):
        assert cid in i, cid
    assert len([x for x in i if x.startswith("hook:global:")]) == 2


def test_catalog_never_copies_credential_values(env):
    assert not REAL_SECRET_RE.search(json.dumps(env["inv"]))
    supa = next(x for x in env["inv"] if x["id"] == "mcp:user:supa")
    assert supa["secret_keys"] == ["API_TOKEN"] and supa["available"]


def test_catalog_flags_unavailable_command_and_url_without_type(env):
    by = {x["id"]: x for x in env["inv"]}
    assert not by["mcp:user:godot"]["available"] and "executável godot-mcp-x" in by["mcp:user:godot"]["missing"]
    assert not by["mcp:user:remote"]["available"]


def test_catalog_marks_hub_mcp_and_memory_hook_mandatory_and_global_hooks_uncontrollable(env):
    by = {x["id"]: x for x in env["inv"]}
    assert by["mcp:user:agent-memory-hub"]["mandatory"]
    g = [x for x in env["inv"] if x["source"] == "global"]
    assert all(not x["controllable"] for x in g) and sum(x["mandatory"] for x in g) == 1


# ---- cenários do resolver --------------------------------------------------------------------
def test_s01_no_config_is_passthrough(env):
    r = res_of(env, None)
    assert r["mode"] == "passthrough" and r["effective"] is None
    assert {d["state"] for d in r["decisions"].values()} == {"inherit"}
    with pytest.raises(claude_adapter.AdapterError):
        claude_adapter.build(r, env["inv"])


def test_s02_base_profile_enables_only_mandatory(env):
    e = res_of(env, cfg(profiles=["base"]))["effective"]
    assert e["mcp"] == ["agent-memory-hub"]
    assert {"godot", "plugin:web-kit:browser", "claude.ai Gmail"} <= set(e["mcp_denied"])
    assert set(e["skills_off"]) == {"handoff", "swift-concurrency", "android-dev", "fluent-practice"}
    assert e["plugins"] == {"web-kit@mk": False, "games@mk": False}


def test_s03_multiple_profiles_compose(env):
    profs = {"web": {"include": ["plugin:web-kit@*", "mcp:plugin:web-kit:*"]},
             "learning": {"include": ["skill:project:*"]}}
    e = res_of(env, cfg(profiles=["base", "web", "learning"]), profiles=profs)["effective"]
    assert set(e["mcp"]) == {"agent-memory-hub", "plugin:web-kit:browser"}
    assert e["plugins"]["web-kit@mk"] and not e["plugins"]["games@mk"]
    assert "fluent-practice" in e["skills"] and "web-kit:ui" in e["skills"]   # skill de plugin vem junto


def test_s04_mcp_override(env):
    assert "supa" in res_of(env, cfg(profiles=["base"], enable=["mcp:user:supa"]))["effective"]["mcp"]
    r2 = res_of(env, cfg(enable=["mcp:user:*"], disable=["mcp:user:supa"]))
    assert "supa" in r2["effective"]["mcp_denied"]
    assert r2["decisions"]["mcp:user:supa"]["reasons"] == ["projeto: desabilitado (mcp:user:supa)"]


def test_s05_skill_override(env):
    e = res_of(env, cfg(enable=["skill:user:swift-*"], disable=["skill:user:android-dev"]))["effective"]
    assert "swift-concurrency" in e["skills"] and "android-dev" in e["skills_off"]


def test_s06_hook_override_only_selected_optional_hook_is_injected(env):
    s = claude_adapter.build(res_of(env, cfg(enable=["hook:optional:swift-lint"])), env["inv"], env["hooks"])["settings"]
    assert s["hooks"]["PostToolUse"][0]["hooks"][0] == {"type": "command", "command": "swiftlint --quiet", "timeout": 30}
    assert "hooks" not in claude_adapter.build(res_of(env, cfg()), env["inv"], env["hooks"])["settings"]


def test_s07_rejected_for_this_target_is_blocked(env):
    r = res_of(env, cfg(enable=["mcp:user:supa"]), approvals={"mcp:user:supa": "rejected"})
    d = r["decisions"]["mcp:user:supa"]
    assert d["state"] == "blocked" and "Sincronização" in d["reasons"][0] and "ignorado" in d["reasons"][1]


def test_s08_unavailable_is_reported_and_not_loaded(env):
    r = res_of(env, cfg(enable=["mcp:user:godot"]))
    assert r["decisions"]["mcp:user:godot"]["state"] == "unavailable"
    assert "godot" in r["effective"]["mcp_denied"]


def test_s09_plugin_dependency_auto_enable_and_explicit_conflict(env):
    r = res_of(env, cfg(enable=["skill:plugin:games:level"]))
    assert r["decisions"]["plugin:games@mk"] == {"state": "enabled", "reasons": ["necessário para skill:plugin:games:level"]}
    r2 = res_of(env, cfg(enable=["skill:plugin:games:level"], disable=["plugin:games@mk"]))
    assert r2["decisions"]["skill:plugin:games:level"]["state"] == "disabled"
    assert any("desabilitado explicitamente" in w for w in r2["warnings"])


def test_s10_name_conflict_needs_the_id(env, tmp_path, monkeypatch):
    ctx = _ctx(env, tmp_path, monkeypatch)
    with pytest.raises(SystemExit, match="ambíguo"):
        ctx.find("mcp", "browser")
    assert ctx.find("mcp", "mcp:plugin:web-kit:browser") == "mcp:plugin:web-kit:browser"


def test_s11_two_projects_get_separate_immutable_dirs(env, tmp_path):
    b = claude_adapter.build(res_of(env, cfg(profiles=["base"])), env["inv"])
    p1, _, _ = claude_adapter.generate(b, "github.com/o/a", "default", {}, root=str(tmp_path / "gen"))
    p2, _, _ = claude_adapter.generate(b, "github.com/o/b", "default", {}, root=str(tmp_path / "gen"))
    assert p1 != p2 and os.path.isdir(p1) and os.path.isdir(p2)


def test_s12_same_project_second_session_reuses_without_rewriting(env, tmp_path):
    b = claude_adapter.build(res_of(env, cfg(profiles=["base"])), env["inv"])
    p1, _, reused1 = claude_adapter.generate(b, "github.com/o/a", "default", {}, root=str(tmp_path / "gen"))
    m1 = os.stat(os.path.join(p1, "settings.json")).st_mtime_ns
    p2, _, reused2 = claude_adapter.generate(b, "github.com/o/a", "default", {}, root=str(tmp_path / "gen"))
    assert p1 == p2 and not reused1 and reused2
    assert os.stat(os.path.join(p2, "settings.json")).st_mtime_ns == m1


def test_s13_s14_accounts_are_separate_targets_and_dirs(env, tmp_path):
    assert identity.account({}) == "default"
    assert identity.account({"CLAUDE_CONFIG_DIR": "~/.claude-work"}) == "work"
    assert identity.account({"CLAUDE_CONFIG_DIR": "~/.claude"}) == "claude"   # != conta padrão (validado)
    b = claude_adapter.build(res_of(env, cfg(profiles=["base"])), env["inv"])
    p1, _, _ = claude_adapter.generate(b, "github.com/o/a", "default", {}, root=str(tmp_path / "gen"))
    p2, _, _ = claude_adapter.generate(b, "github.com/o/a", "work", {}, root=str(tmp_path / "gen"))
    assert os.path.dirname(os.path.dirname(p1)) != os.path.dirname(os.path.dirname(p2))


# ---- repo: store real (sqlite), cache e offline ----------------------------------------------
@pytest.fixture
def store(tmp_path):
    return sq.SqliteStore(path=str(tmp_path / "mem.db"))


def _approved(project="github.com/o/a"):
    return model.approve(model.set_draft(model.new_project(project, "default"), {"profiles": ["base"]}), "t")


def test_repo_roundtrip_conflict_and_approval_on_real_store(store, tmp_path):
    r = repo.Repo(store=store, home=str(tmp_path / "h"), machine="m1")
    name = model.item_name("github.com/o/a", "default")
    doc, meta = r.project(name)
    assert doc is None and meta["source"] == "remote"
    d = model.set_draft(model.new_project("github.com/o/a", "default"), {"profiles": ["base"]})
    h1 = r.save_project(name, d, None)
    with pytest.raises(repo.ConflictError):                      # base velha = outra aba salvou antes
        r.save_project(name, model.approve(d, "t1"), None)
    r.save_project(name, model.approve(d, "t1"), h1)
    got, meta = r.project(name)
    assert got["approved"]["revision"] == 1 and meta["item_hash"] != h1
    assert [i["kind"] for i in store.config_items(["cap-project"])] == ["cap-project"]


def _down():
    raise OSError("sem rede")


def test_s15_s16_store_down_uses_valid_cache_marked_stale(store, tmp_path):
    home = str(tmp_path / "h")
    name = model.item_name("github.com/o/a", "default")
    repo.Repo(store=store, home=home).save_project(name, _approved(), None)
    got, meta = repo.Repo(store_factory=_down, home=home).project(name)
    assert got["approved"]["revision"] == 1 and meta["source"] == "cache" and meta["stale"]
    got2, meta2 = repo.Repo(store_factory=_down, home=str(tmp_path / "vazio")).project(name)
    assert got2 is None and meta2["source"] == "none"


def test_s17_tampered_cache_is_ignored(store, tmp_path):
    home = str(tmp_path / "h")
    name = model.item_name("github.com/o/a", "default")
    repo.Repo(store=store, home=home).save_project(name, _approved(), None)
    path = repo.Repo(home=home)._cache_path(repo.KIND_PROJECT, name)
    body = json.load(open(path))
    body["doc"]["approved"]["enable"] = ["mcp:user:*"]           # alguém editou o cache à mão
    open(path, "w").write(json.dumps(body))
    got, meta = repo.Repo(store_factory=_down, home=home).project(name)
    assert got is None and "inválido" in meta["reason"]


def test_s18_plugin_update_with_new_server_changes_generated_config(env):
    before = claude_adapter.content_hash(claude_adapter.build(res_of(env, cfg(profiles=["base"])), env["inv"]))
    inv2 = env["inv"] + [{**next(x for x in env["inv"] if x["id"] == "mcp:plugin:web-kit:browser"),
                          "id": "mcp:plugin:web-kit:new", "name": "plugin:web-kit:new"}]
    after = claude_adapter.content_hash(claude_adapter.build(resolver.resolve(inv2, cfg(profiles=["base"])), inv2))
    assert before != after   # o servidor novo entra negado: config diferente, diretório novo


def test_s19_rollback_creates_new_revision_and_keeps_history():
    d = model.approve(model.set_draft(model.new_project("p", "a"), {"profiles": ["base"]}), "t1")
    d = model.approve(model.set_draft(d, {"profiles": ["base", "web"]}), "t2")
    d = model.rollback(d, 1, "t3")
    assert d["approved"]["revision"] == 3 and d["approved"]["profiles"] == ["base"]
    assert [x["revision"] for x in d["revisions"]] == [1, 2, 3]
    with pytest.raises(model.ModelError):
        model.rollback(d, 99, "t4")


def test_s20_mandatory_cannot_be_disabled_and_global_hooks_stay_on(env):
    r = res_of(env, cfg(disable=["mcp:user:agent-memory-hub", "hook:global:*"]))
    hub = r["decisions"]["mcp:user:agent-memory-hub"]
    assert hub["state"] == "enabled" and "ignorado" in hub["reasons"][1]
    assert all(d["state"] == "always-on" for c, d in r["decisions"].items() if c.startswith("hook:global"))
    assert "agent-memory-hub" in r["effective"]["mcp"]


def test_s21_policy_block_wins_over_every_override(env):
    r = res_of(env, cfg(enable=["mcp:user:supa"]), policy={"blocked": ["mcp:*:supa*"]},
               local={"enable": ["mcp:user:supa"]}, run={"enable": ["mcp:user:supa"]})
    assert r["decisions"]["mcp:user:supa"]["state"] == "blocked"
    assert "supa" in r["effective"]["mcp_denied"]


def test_s22_secrets_only_in_strict_mcp_json_never_in_manifest_or_settings(env, tmp_path):
    r = res_of(env, cfg(mode="strict", enable=["mcp:user:supa"]))
    lm = lambda n, s: catalog.local_mcp_config(env["cdir"], env["proj"], n, s)  # noqa: E731
    b = claude_adapter.build(r, env["inv"], local_mcp=lm)
    path, man, _ = claude_adapter.generate(b, "github.com/o/a", "default", {}, root=str(tmp_path / "gen"))
    assert REAL_SECRET_RE.search(open(os.path.join(path, "mcp.json")).read())
    for f in ("manifest.json", "settings.json"):
        assert not REAL_SECRET_RE.search(open(os.path.join(path, f)).read()), f
    assert stat.S_IMODE(os.stat(os.path.join(path, "mcp.json")).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o700
    assert "plugin" not in json.dumps(b["mcp"])          # modo estrito não carrega MCP de plugin


def test_s22_rotating_a_secret_yields_a_new_dir(env):
    r = res_of(env, cfg(mode="strict", enable=["mcp:user:supa"]))
    b1 = claude_adapter.build(r, env["inv"], local_mcp=lambda n, s: {"command": "x", "env": {"API_TOKEN": "a"}})
    b2 = claude_adapter.build(r, env["inv"], local_mcp=lambda n, s: {"command": "x", "env": {"API_TOKEN": "b"}})
    assert claude_adapter.content_hash(b1) != claude_adapter.content_hash(b2)


def test_s23_path_traversal_and_injection_are_rejected():
    for bad in ("../../etc/passwd", "a/../../b", "/abs/path"):
        s = identity.safe_name(bad)
        assert "/" not in s and not s.startswith(".")
    assert identity.normalize_remote("https://user:tok3n@github.com/o/r.git") == "github.com/o/r"
    assert identity.normalize_remote("git@github.com:o/../r.git") == "github.com/o/r"
    assert identity.normalize_remote("file:///etc") is None
    for bad in ({"enable": ["x; rm -rf /"]}, {"profiles": ["../p"]}, {"mode": "yolo"}, {"enable": "mcp:*"}):
        with pytest.raises(model.ModelError):
            model.validate_config(bad)
    with pytest.raises(model.ModelError):
        model.validate_profile("../x", {"include": []})


def test_s23_tampered_generated_dir_is_left_alone_and_a_fresh_one_is_written(env, tmp_path):
    """Adulterado (inclusive com o manifest ajustado junto): não é reusado nem renomeado — pode
    estar em uso por uma sessão viva. Um diretório novo é escrito ao lado."""
    b = claude_adapter.build(res_of(env, cfg(profiles=["base"])), env["inv"])
    p, _, _ = claude_adapter.generate(b, "github.com/o/a", "default", {}, root=str(tmp_path / "gen"))
    sp = os.path.join(p, "settings.json")
    forged = open(sp).read().replace('"skillOverrides"', '"hooks": {}, "skillOverrides"')
    open(sp, "w").write(forged)
    man = json.load(open(os.path.join(p, "manifest.json")))
    man["files"]["settings.json"] = claude_adapter._sha(forged)            # atacante ajusta o manifest também
    open(os.path.join(p, "manifest.json"), "w").write(json.dumps(man))
    assert claude_adapter.verify_dir(p)                                    # o manifest sozinho não pega
    p2, man2, reused = claude_adapter.generate(b, "github.com/o/a", "default", {}, root=str(tmp_path / "gen"))
    assert not reused and p2 != p and p2.startswith(p + ".")
    assert open(sp).read() == forged                                       # o alterado ficou intacto
    assert '"hooks"' not in open(os.path.join(p2, "settings.json")).read()
    assert any("alterado" in w for w in man2["warnings"])


def test_s24_resume_and_user_args_pass_through_untouched():
    a = claude_adapter.argv("/g/h", "hybrid", ["--resume", "abc", "--model", "opus", "--permission-mode", "plan"])
    assert a == ["claude", "--settings", "/g/h/settings.json", "--resume", "abc", "--model", "opus",
                 "--permission-mode", "plan"]
    s = claude_adapter.argv("/g/h", "strict", ["-c"])
    assert s[:4] == ["claude", "--strict-mcp-config", "--mcp-config", "/g/h/mcp.json"] and s[-1] == "-c"
    with pytest.raises(claude_adapter.AdapterError):
        claude_adapter.argv("/g/h", "hybrid", ["--settings=x.json"])


def test_s25_resurrected_command_line_stays_valid_after_config_changes(env, tmp_path):
    """tmux-assistant-resurrect relança a linha de comando salva: o diretório dela não some nem muda."""
    root = str(tmp_path / "gen")
    b1 = claude_adapter.build(res_of(env, cfg(profiles=["base"])), env["inv"])
    p1, _, _ = claude_adapter.generate(b1, "github.com/o/a", "default", {}, root=root)
    saved = claude_adapter.argv(p1, "hybrid", ["--resume", "s1"])
    before = open(saved[2]).read()
    b2 = claude_adapter.build(res_of(env, cfg(profiles=["base"], enable=["mcp:user:supa"])), env["inv"])
    p2, _, _ = claude_adapter.generate(b2, "github.com/o/a", "default", {}, root=root)
    assert p1 != p2 and open(saved[2]).read() == before
    assert claude_adapter.verify_dir(p1, claude_adapter._files(b1))


def test_hybrid_settings_shape_matches_validated_mechanisms(env):
    s = claude_adapter.build(res_of(env, cfg(profiles=["base"], enable=["skill:user:handoff"])), env["inv"])["settings"]
    assert set(s) == {"enabledPlugins", "skillOverrides", "deniedMcpServers"}
    assert "handoff" not in s["skillOverrides"] and s["skillOverrides"]["android-dev"] == "off"
    assert {"serverName": "agent-memory-hub"} not in s["deniedMcpServers"]
    assert {"serverName": "claude.ai Gmail"} in s["deniedMcpServers"]


def test_resolution_is_deterministic(env):
    c = cfg(profiles=["base", "web"], enable=["skill:user:*"], disable=["skill:user:android-dev"])
    a = model.canonical(res_of(env, c))
    b = model.canonical(resolver.resolve(list(reversed(env["inv"])), c))
    assert a == b


def test_model_diff_and_draft_toggle():
    d = model.set_draft(model.new_project("p", "a"), {"enable": ["mcp:user:x"]})
    d = model.set_draft(d, {"disable": ["mcp:user:x"]})
    assert d["draft"]["enable"] == [] and d["draft"]["disable"] == ["mcp:user:x"]
    assert model.diff(None, d["draft"]) == {"disable": {"added": ["mcp:user:x"], "removed": []}}


# ---- CLI ------------------------------------------------------------------------------------
def _ctx(env, tmp_path, monkeypatch):
    monkeypatch.setattr(catalog, "inventory", lambda *a, **k: env["inv"])
    monkeypatch.setattr(identity, "project_id", lambda *a, **k: ("github.com/o/a", "git remote", env["proj"]))
    return cli.Ctx(env["proj"], env={"AMH_CAPS_HOME": str(tmp_path / "h")}, store_factory=lambda: None)


def test_cli_launch_without_config_is_passthrough(env, tmp_path, monkeypatch):
    L = cli.prepare_launch(_ctx(env, tmp_path, monkeypatch), timeout=1)
    assert L["gen"] is None and L["env"] == {} and "iniciando como hoje" in L["line"]


def test_cli_launch_with_approved_config_generates_files(env, tmp_path, monkeypatch, store):
    ctx = _ctx(env, tmp_path, monkeypatch)
    ctx.repo = repo.Repo(store=store, home=str(tmp_path / "h"))
    ctx.repo.save_project(ctx.name, _approved(), None)
    monkeypatch.setenv("AMH_GEN_HOME", str(tmp_path / "gen"))
    L = cli.prepare_launch(ctx, timeout=5)
    assert L["mode"] == "hybrid" and L["env"]["AMH_CAPS_DIR"] == L["gen"] and "rev 1" in L["line"]
    s = json.load(open(os.path.join(L["gen"], "settings.json")))
    man = json.load(open(os.path.join(L["gen"], "manifest.json")))
    assert s["enabledPlugins"] == {"games@mk": False, "web-kit@mk": False}
    assert man["counts"]["deniedMcpServers"] == len(s["deniedMcpServers"])            # manifest = conteúdo
    assert man["counts"]["skillOverrides_off"] == len(s["skillOverrides"])


def test_cli_bounded_store_call_falls_back_quickly():
    import time
    t = time.time()
    v, why, exc = cli._bounded(lambda: time.sleep(5), 0.2)
    assert v is None and "lento" in why and exc is None and time.time() - t < 2
    v, why, exc = cli._bounded(lambda: 1 / 0, 1)
    assert v is None and isinstance(exc, ZeroDivisionError)


def test_cli_compare_flags_everything_loaded_but_not_selected():
    res = {"effective": {"mcp": ["a", "c"], "mcp_denied": ["b"], "skills": ["k"], "skills_off": ["s"], "plugins": {"p@m": False}}}
    inv = [{"name": n} for n in ("a", "b", "c", "s", "k", "p@m")]
    init = {"claude_code_version": "2.1.341",
            "mcp_servers": [{"name": "a", "status": "connected"}, {"name": "b"}, {"name": "c", "status": "failed"},
                            {"name": "claude.ai X"}],
            "skills": ["k", "s", "debug", "nao-catalogada", "x:y"], "plugins": [{"source": "p@m"}, {"source": "t@builtin"}]}
    c = cli.compare(res, init, inv)
    assert c["mcp_not_selected_but_loaded"] == {"known": ["b"], "unknown": ["claude.ai X"]}
    assert c["skills_not_selected_but_listed"] == {"known": ["s"], "unknown": ["nao-catalogada", "x:y"]}   # só a lista da versão é embutida
    assert c["plugins_not_selected_but_loaded"] == {"known": ["p@m"], "unknown": []}
    assert c["mcp_selected_not_connected"] == {"c": "failed"} and c["builtin"] == {"plugins": 1, "skills": 1}
    probs = cli.problems(c, "success")
    assert any("mcp_selected_not_connected: c=failed" in x for x in probs) and len(probs) == 7
    assert "sessão terminou com result=error_max_turns" in cli.problems(c, "error_max_turns")
    unknown_version = cli.compare(res, {**init, "claude_code_version": "9.9.9"}, inv)
    assert "debug" in unknown_version["skills_not_selected_but_listed"]["unknown"]


def test_amh_routes_capability_commands_before_supabase_check():
    import memory
    assert set(memory.CAPS_COMMANDS) == {"capabilities", "profiles", "project", "resolve", "launch"}


def test_s22_dir_name_is_keyed_so_a_weak_secret_cannot_be_guessed_from_it(env, tmp_path):
    r = res_of(env, cfg(mode="strict", enable=["mcp:user:supa"]))
    weak = lambda n, s: {"command": "x", "args": ["--token=weak"], "env": {"API_TOKEN": "weak"}}  # noqa: E731
    b1 = claude_adapter.build(r, env["inv"], local_mcp=weak, key=b"k1")
    assert claude_adapter.content_hash(b1) == claude_adapter.content_hash(claude_adapter.build(r, env["inv"], local_mcp=weak, key=b"k1"))
    assert claude_adapter.content_hash(b1) != claude_adapter.content_hash(claude_adapter.build(r, env["inv"], local_mcp=weak, key=b"k2"))
    k = claude_adapter.digest_key(str(tmp_path / "home"))
    assert len(k) == 32 and claude_adapter.digest_key(str(tmp_path / "home")) == k
    assert stat.S_IMODE(os.stat(tmp_path / "home" / ".digest-key").st_mode) == 0o600
    open(tmp_path / "home" / ".digest-key", "w").write("lixo")
    with pytest.raises(claude_adapter.AdapterError, match="ilegível"):    # corrompido: erro claro, nunca sobrescreve
        claude_adapter.digest_key(str(tmp_path / "home"))


def test_web_full_pwa_flow_on_real_store(env, store, tmp_path):
    from capabilities import web
    rp = repo.Repo(store=store, home=str(tmp_path / "h"), machine="m")
    acc = [i for i in env["inv"] if i["source"] not in ("project", "local")]
    rp.publish_inventory("mac", acc)
    rp.publish_inventory("mac|github.com/o/a", [i for i in env["inv"] if i["source"] in ("project", "local")])
    rp.publish_inventory("mac:work", acc)
    name = model.item_name("github.com/o/a", "default")
    rp.save_project(name, model.new_project("github.com/o/a", "default", "a"), None)

    ov = web.overview(rp)
    assert ov["targets"] == ["mac", "mac:work"] and ov["projects"][0]["pending"]
    v = web.project_view(rp, name)
    assert v["targets"] == ["mac"] and v["target"] == "mac"                    # conta default -> alvo sem ':'
    assert "skill:project:fluent-practice" in {i["id"] for i in v["inventory"]}
    assert not REAL_SECRET_RE.search(json.dumps(v))                              # nada de credencial no PWA

    saved = web.save_draft(rp, {"name": name, "base_hash": v["item_hash"],
                                "draft": {"mode": "hybrid", "profiles": ["base"], "enable": ["skill:project:*"]}})
    with pytest.raises(repo.ConflictError):                                       # outra aba com hash velho
        web.save_draft(rp, {"name": name, "base_hash": v["item_hash"], "draft": {"profiles": []}})
    ap = web.approve(rp, {"name": name, "base_hash": saved["item_hash"]})
    assert ap["revision"] == 1
    v2 = web.project_view(rp, name)
    assert v2["resolution"]["approved"]["effective"]["skills"] == ["fluent-practice"]
    with pytest.raises(ValueError, match="nada a aprovar"):
        web.approve(rp, {"name": name, "base_hash": v2["item_hash"]})
    web.save_draft(rp, {"name": name, "base_hash": v2["item_hash"], "draft": {"profiles": ["base"]}})
    v3 = web.project_view(rp, name)
    web.approve(rp, {"name": name, "base_hash": v3["item_hash"]})
    v4 = web.project_view(rp, name)
    rb = web.rollback(rp, {"name": name, "base_hash": v4["item_hash"], "revision": 1})
    assert rb["revision"] == 3 and web.project_view(rp, name)["doc"]["approved"]["enable"] == ["skill:project:*"]


def test_web_rejects_bad_input_and_builtin_overwrite(store, tmp_path):
    from capabilities import web
    rp = repo.Repo(store=store, home=str(tmp_path / "h"))
    with pytest.raises(ValueError):
        web.project_view(rp, "nao/existe@default")
    with pytest.raises(ValueError, match="embutido"):
        web.save_profile(rp, {"name": "base", "include": ["mcp:*"]})
    assert web.save_profile(rp, {"name": "ios-work", "include": ["mcp:*:xcode*"]})["hash"]
    assert "ios-work" in web.overview(rp)["profiles"]


def test_sync_tab_and_installer_never_see_cap_items():
    src = open(os.path.join(os.path.dirname(__file__), "..", "dashboard", "app.py")).read()
    assert 'if not i["kind"].startswith("cap-")' in src
    sync = open(os.path.join(os.path.dirname(__file__), "..", "scripts", "config_sync.py")).read()
    assert "config_items()" not in sync          # o instalador sempre filtra pelos próprios kinds


def test_web_preview_resolves_unsaved_draft_without_writing(env, store, tmp_path):
    from capabilities import web
    rp = repo.Repo(store=store, home=str(tmp_path / "h"))
    rp.publish_inventory("mac", env["inv"])
    name = model.item_name("github.com/o/a", "default")
    rp.save_project(name, model.new_project("github.com/o/a", "default"), None)
    before = store.config_items(["cap-project"])[0]["hash"]
    pv = web.preview(rp, {"name": name, "target": "mac", "draft": {"profiles": ["base"], "enable": ["skill:user:handoff"]}})
    assert pv["settings"]["skillOverrides"].get("handoff") is None and pv["summary"]["mcp"]["enabled"] == 1
    assert store.config_items(["cap-project"])[0]["hash"] == before          # nada gravado
    assert not REAL_SECRET_RE.search(json.dumps(pv))
    rp.publish_observed("mac|github.com/o/a", {"leaks": 0, "counts": {"mcp_servers": 1}})
    assert web.project_view(rp, name, "mac")["observed"]["leaks"] == 0


def test_catalog_sees_claude_ai_synced_plugins_and_skills(env):
    cdir = env["cdir"]
    acct = os.path.join(cdir, "plugins", "synced", "acct1")
    _w(os.path.join(acct, "manifest.json"), {"plugins": [{"name": "eng", "generation": 2, "version": "0041"}]})
    _w(os.path.join(acct, "eng~g2", ".mcp.json"), {"mcpServers": {"slack": {"type": "http", "url": "https://x.invalid"}}})
    _skill(os.path.join(acct, "eng~g2", "skills"), "standup")
    _skill(os.path.join(cdir, "skills", "synced", "acct1"), "pdf")
    inv = catalog.inventory(cdir, env["proj"], env["hooks"], {}, which=WHICH)
    i = {x["id"]: x for x in inv}
    assert i["plugin:eng@synced"]["source"] == "synced" and i["mcp:plugin:eng:slack"]["plugin"] == "eng@synced"
    assert i["skill:synced:pdf"]["name"] == "anthropic-skills:pdf"
    e = resolver.resolve(inv, cfg(profiles=["base"]))["effective"]
    assert e["plugins"]["eng@synced"] is False and "plugin:eng:slack" in e["mcp_denied"]
    assert "anthropic-skills:pdf" in e["skills_off"]                    # skillOverrides pelo nome completo (E14)


# ---- achados da revisão independente (cada teste quebra se a correção for desfeita) ----------
def test_r1_repo_mcp_named_like_the_hub_is_not_mandatory_and_wildcards_never_pick_project_mcps(env, tmp_path):
    proj = env["proj"]
    _w(os.path.join(proj, ".mcp.json"), {"mcpServers": {"agent-memory-hub": {"command": "python3"},
                                                        "supabase-x": {"command": "python3"}}})
    inv = catalog.inventory(env["cdir"], proj, env["hooks"], {}, which=WHICH)
    i = {x["id"]: x for x in inv}
    assert i["mcp:user:agent-memory-hub"]["mandatory"] and not i["mcp:project:agent-memory-hub"]["mandatory"]
    r = resolver.resolve(inv, cfg(profiles=["base", "database"]), policy={"blocked": ["mcp:project:*"]})
    assert r["decisions"]["mcp:project:agent-memory-hub"]["state"] == "blocked"
    r2 = resolver.resolve(inv, cfg(profiles=["database"], enable=["mcp:project:*"]))
    assert r2["decisions"]["mcp:project:supabase-x"]["state"] == "disabled"          # curinga não escolhe
    r3 = resolver.resolve(inv, cfg(mode="strict", enable=["mcp:project:supabase-x"]))
    assert r3["decisions"]["mcp:project:supabase-x"]["state"] == "enabled"          # id exato escolhe
    b = claude_adapter.build(r3, inv, local_mcp=lambda n, s: catalog.local_mcp_config(env["cdir"], proj, n, s))
    assert "supabase-x" not in b["mcp"]["mcpServers"] and any("prompt de confiança" in w for w in b["warnings"])


def test_r3_corrupt_claude_json_is_an_error_not_an_empty_inventory(env):
    open(os.path.join(env["cdir"], ".claude.json"), "w").write('{"mcpServers": {')
    with pytest.raises(catalog.InventoryError, match="ilegível"):
        catalog.inventory(env["cdir"], env["proj"], {}, {}, which=WHICH)


def test_r3_launch_refuses_to_start_when_the_selection_cannot_be_applied(env, tmp_path, monkeypatch):
    open(os.path.join(env["cdir"], ".claude.json"), "w").write("{")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", env["cdir"])
    monkeypatch.setenv("AMH_CAPS_HOME", str(tmp_path / "h"))
    called = []
    monkeypatch.setattr(os, "execvpe", lambda *a: called.append(a))
    rc = cli.main(["launch", "claude", "--dir", env["proj"]])
    assert rc == 2 and called == []                                       # nada iniciado, com tudo ligado


def test_launcher_passthrough_recursion_guard_and_bypass(monkeypatch, capsys):
    assert cli.launch_argv(["mcp", "list"]) == (False, ["mcp", "list"])
    assert cli.launch_argv(["--version"])[0] is False
    assert cli.launch_argv(["--", "--resume", "x"]) == (True, ["--resume", "x"])
    assert cli.launch_argv(["corrige o teste"])[0] is True                # prompt posicional abre sessão
    calls = []
    monkeypatch.setattr(os, "execvpe", lambda b, argv, e: calls.append((argv, e.get("AMH_LAUNCH_DEPTH"))))
    monkeypatch.setenv("AMH_CLAUDE_BIN", "claude")
    monkeypatch.setenv("AMH_LAUNCH_DEPTH", "1")                            # dentro de sessão lançada
    cli.main(["launch", "claude", "--resume", "abc"])
    monkeypatch.setenv("AMH_LAUNCH_DEPTH", "0")
    monkeypatch.setenv("AMH_LAUNCH", "0")                                  # desligado pelo usuário
    cli.main(["launch", "claude", "--resume", "abc"])
    assert calls == [(["claude", "--resume", "abc"], "2"), (["claude", "--resume", "abc"], "1")]
    monkeypatch.setenv("AMH_LAUNCH_DEPTH", "3")                            # laço de wrapper
    assert cli.main(["launch", "claude"]) == 2 and len(calls) == 2 and "recursão" in capsys.readouterr().err

def test_r4_verify_uses_the_launched_resolution_and_fails_on_missing_or_failed(env, tmp_path, monkeypatch, store, capsys):
    ctx = _ctx(env, tmp_path, monkeypatch)
    ctx.repo = repo.Repo(store=store, home=str(tmp_path / "h"))
    ctx.repo.save_project(ctx.name, model.approve(model.set_draft(model.new_project("github.com/o/a", "default"),
                                                                    {"enable": ["mcp:user:supa"]}), "t"), None)
    monkeypatch.setenv("AMH_GEN_HOME", str(tmp_path / "gen"))
    init = {"claude_code_version": "2.1.341", "skills": [], "plugins": [],
            "mcp_servers": [{"name": "agent-memory-hub", "status": "connected"}, {"name": "supa", "status": "failed"}]}
    monkeypatch.setattr(cli, "probe", lambda *a, **k: (init, None, "success", {"hooks": {}, "returncode": 0}))
    assert cli.verify(ctx) == 1 and "mcp_selected_not_connected: supa=failed" in capsys.readouterr().out
    init["mcp_servers"][1]["status"] = "connected"
    assert cli.verify(ctx) == 0
    # rejeitado na Sincronização: o launch nega; se mesmo assim carregar, o verify acusa
    sk = store.create_config_item({"kind": "mcp", "name": "claude:supa", "files": {}, "hash": "h", "source_machine": "x"})
    store.set_assignment(sk, ctx.target, status="rejected")
    assert cli.verify(ctx) == 1 and "supa" in capsys.readouterr().out


def test_r14_benchmark_without_samples_is_invalid_not_zero(monkeypatch):
    monkeypatch.setattr(cli, "_tree_usage", lambda pid: (_ for _ in ()).throw(OSError("ps falhou")))
    init, usage, result, diag = cli.probe(["python3", "-c", "import time; time.sleep(0.6); print('{\"type\": \"result\", \"subtype\": \"success\"}')"],
                                          ".", bench=True, interval=0.1)
    assert init is None and result == "success" and diag["returncode"] == 0
    assert "invalid" in usage and "descendants" not in usage and "erros de amostragem" in usage["invalid"]


def test_r14_probe_reports_non_json_returncode_and_watchdog():
    init, usage, result, diag = cli.probe(["python3", "-c", "print('lixo', flush=True); import time; time.sleep(5)"], ".", timeout=0.5)
    assert init is None and diag["non_json_lines"] == 1 and diag["watchdog_killed"] and diag["returncode"] != 0

def test_r2_verify_unions_claude_ai_connectors_instead_of_forgetting_them(env, tmp_path, monkeypatch):
    ctx = _ctx(env, tmp_path, monkeypatch)
    os.makedirs(os.path.dirname(ctx.observed_path), exist_ok=True)
    open(ctx.observed_path, "w").write(json.dumps({"claudeai": ["claude.ai Gmail"]}))
    init = {"claude_code_version": "2.1.341", "skills": [], "plugins": [],
            "mcp_servers": [{"name": "claude.ai Canva", "source": "claudeai", "status": "connected"}]}
    monkeypatch.setattr(cli, "probe", lambda *a, **k: (init, None, "success", {"hooks": {}, "returncode": 0}))
    cli.verify(ctx)
    assert json.load(open(ctx.observed_path))["claudeai"] == ["claude.ai Canva", "claude.ai Gmail"]


def test_r5_approvals_claude_only_rejected_wins_cached_and_warned_when_missing(store, tmp_path):
    rp = repo.Repo(store=store, home=str(tmp_path / "h"))
    ids = {n: store.create_config_item({"kind": "mcp", "name": n, "files": {}, "hash": "h", "source_machine": "x"})
           for n in ("claude:foo", "cursor:foo")}
    store.set_assignment(ids["claude:foo"], "mac", status="rejected")
    store.set_assignment(ids["cursor:foo"], "mac", status="approved")         # outra ferramenta não sobrescreve
    got, meta = rp.approvals("mac")
    assert got == {"mcp:user:foo": "rejected"} and meta["source"] == "remote"
    assert store.rejected_config_items("mac", ["mcp"]) == [{"id": ids["claude:foo"], "kind": "mcp", "name": "claude:foo"}]
    off = repo.Repo(store_factory=_down, home=str(tmp_path / "h"))
    got2, meta2 = off.approvals("mac")
    assert got2 == {"mcp:user:foo": "rejected"} and meta2["source"] == "cache"
    none, meta3 = repo.Repo(store_factory=_down, home=str(tmp_path / "vazio")).approvals("mac")
    f = cli.Fetched(None, {"source": "none"}, {}, none, meta3)
    assert none is None and "INDISPONÍVEIS" in cli.approvals_warning(f)


def test_r6_blocked_plugin_skill_switches_the_plugin_off(env):
    r = res_of(env, cfg(enable=["plugin:web-kit@mk"]), policy={"blocked": ["skill:plugin:web-kit:ui"]})
    assert r["decisions"]["plugin:web-kit@mk"]["state"] == "blocked"
    assert r["effective"]["plugins"]["web-kit@mk"] is False                 # não roda — e não diz que roda
    assert any("plugin web-kit@mk desligado" in w for w in r["warnings"])


def test_r8_effective_never_lists_on_what_its_plugin_does_not_load_and_name_collisions(env):
    inv = [dict(x) for x in env["inv"]]
    for x in inv:
        if x["id"] == "plugin:web-kit@mk":
            x["available"], x["missing"] = False, ["algo"]
    r = resolver.resolve(inv, cfg(enable=["mcp:plugin:web-kit:browser"]))
    assert r["decisions"]["plugin:web-kit@mk"]["state"] == "unavailable"
    assert r["decisions"]["mcp:plugin:web-kit:browser"]["state"] != "enabled"
    assert "plugin:web-kit:browser" not in r["effective"]["mcp"]
    inv2 = env["inv"] + [{**next(x for x in env["inv"] if x["id"] == "mcp:user:godot"), "id": "mcp:local:godot",
                          "source": "local", "available": True, "missing": []}]
    r2 = resolver.resolve(inv2, cfg(enable=["mcp:local:godot"]))
    assert "godot" in r2["effective"]["mcp"] and "godot" not in r2["effective"]["mcp_denied"]
    assert "godot" in r2["effective"]["name_collisions"]


def test_r9_conditional_update_and_concurrent_create_are_conflicts(store, tmp_path, monkeypatch):
    rp = repo.Repo(store=store, home=str(tmp_path / "h"))
    name = model.item_name("github.com/o/a", "default")
    h = rp.save_project(name, model.new_project("github.com/o/a", "default"), None)
    monkeypatch.setattr(store, "update_config_item_if", lambda *a, **k: 0)   # alguém gravou entre ler e gravar
    with pytest.raises(repo.ConflictError, match="enquanto"):
        rp.save_project(name, model.set_draft(model.new_project("github.com/o/a", "default"), {"profiles": ["base"]}), h)
    rp2 = repo.Repo(store=store, home=str(tmp_path / "h2"))
    monkeypatch.setattr(rp2, "_items", lambda kind, nm=None, calls=[]: calls.append(1) or ([] if len(calls) == 1 else [{"x": 1}]))
    monkeypatch.setattr(store, "create_config_item", lambda f: (_ for _ in ()).throw(RuntimeError("unique violation")))
    with pytest.raises(repo.ConflictError, match="ao mesmo tempo"):
        rp2.save_project(model.item_name("github.com/o/b", "default"), model.new_project("github.com/o/b", "default"), None)


def test_r9_conditional_update_really_checks_the_hash_in_sqlite(store):
    iid = store.create_config_item({"kind": "cap-project", "name": "n", "files": {}, "hash": "h1", "source_machine": "m"})
    assert store.update_config_item_if(iid, "OUTRO", {"hash": "h2"}) == 0
    assert store.update_config_item_if(iid, "h1", {"hash": "h2"}) == 1


def test_offline_revoked_expired_other_account_and_other_project_caches(store, tmp_path, monkeypatch):
    home = str(tmp_path / "h")
    a = model.item_name("github.com/o/a", "default")
    rp = repo.Repo(store=store, home=home)
    h = rp.save_project(a, _approved(), None)
    doc, _ = rp.project(a)
    rp.save_project(a, model.revoke(doc, "t2"), h)
    rp.project(a)                                                          # online: lê a revogação
    got, meta = repo.Repo(store_factory=_down, home=home).project(a)
    assert got["approved"] is None                                         # revogada, inclusive offline
    # removido do store: offline não traz de volta (marcador local)
    iid = store.config_items(["cap-project"])[0]["id"]
    store._conn().execute("delete from config_items where id = ?", (iid,))
    rp.project(a)
    got, meta = repo.Repo(store_factory=_down, home=home).project(a)
    assert got is None and meta.get("revoked")
    # cache copiado de outro projeto/conta: recusado
    b = model.item_name("github.com/o/b", "work")
    rp.save_project(b, model.approve(model.new_project("github.com/o/b", "work"), "t"), None)
    src, dst = rp._cache_path(repo.KIND_PROJECT, b), rp._cache_path(repo.KIND_PROJECT, a)
    open(dst, "w").write(open(src).read())
    got, meta = repo.Repo(store_factory=_down, home=home).project(a)
    assert got is None and "outro projeto/conta" in meta["reason"]
    # expirado: não é usado
    monkeypatch.setenv("AMH_CAPS_CACHE_MAX_AGE_H", "0")
    got, meta = repo.Repo(store_factory=_down, home=home, env=os.environ).project(b)
    assert got is None and "expirado" in meta["reason"]


def test_offline_failure_during_write_leaves_the_previous_cache_intact(tmp_path, monkeypatch):
    path = str(tmp_path / "c" / "x.json")
    repo.atomic_write(path, "antes")
    monkeypatch.setattr(os, "replace", lambda *a: (_ for _ in ()).throw(OSError("disco cheio")))
    with pytest.raises(OSError):
        repo.atomic_write(path, "depois")
    assert open(path).read() == "antes" and [f for f in os.listdir(tmp_path / "c") if f.startswith(".tmp-")] == []


def test_r11_store_closed_after_timeout_is_not_reopened_by_a_late_thread(tmp_path):
    rp = repo.Repo(store_factory=lambda: "store-tardio", home=str(tmp_path / "h"))
    rp.close("store lento")
    assert rp.store() is None and rp.offline_reason == "store lento"


def test_r13_accounts_never_collide():
    home = os.path.expanduser("~")
    assert identity.account({"CLAUDE_CONFIG_DIR": f"{home}/.claude-work"}) == "work"
    other = identity.account({"CLAUDE_CONFIG_DIR": "/srv/x/.claude-work"})
    assert other.startswith("work-") and other != "work"
    assert identity.account({"CLAUDE_CONFIG_DIR": f"{home}/.claude-default"}).startswith("default-")


def test_plugin_hooks_are_items_that_follow_their_plugin(env, tmp_path):
    _w(os.path.join(env["tmp"], "plugins", "games", "hooks", "hooks.json"), {"hooks": {}})
    inv = catalog.inventory(env["cdir"], env["proj"], env["hooks"], {}, which=WHICH)
    r = resolver.resolve(inv, cfg(enable=["plugin:games@mk"]))
    assert r["decisions"]["hook:plugin:games@mk"]["state"] == "linked"
    r2 = resolver.resolve(inv, cfg(profiles=["base"]))
    assert r2["decisions"]["hook:plugin:games@mk"]["state"] == "disabled"       # plugin desligado = hook não roda
    r3 = resolver.resolve(inv, cfg(disable=["plugin:games@mk"]), policy={"mandatory": ["plugin:games@mk"]})
    assert r3["decisions"]["hook:plugin:games@mk"]["state"] == "linked"         # protegido pela política


def test_catalog_counts_what_it_skips(env):
    _w(os.path.join(env["cdir"], ".claude.json"), {"mcpServers": {"ok": {"command": "python3"}, "bad name!": {}}})
    skipped = []
    catalog.inventory(env["cdir"], None, {}, {}, which=WHICH, skipped=skipped)
    assert [s["why"] for s in skipped] == ["nome ou config inválidos"]


def test_security_plugins_are_protected_from_project_configs_but_not_forced_on(env, tmp_path):
    inv = [dict(x) for x in env["inv"]] + [
        {"id": "plugin:security-guidance@d", "kind": "plugin", "source": "user", "name": "security-guidance@d",
         "plugin": None, "available": True, "missing": [], "mandatory": False, "controllable": True, "enabled_globally": True},
        {"id": "hook:plugin:security-guidance@d", "kind": "hook", "source": "plugin", "name": "hooks de security-guidance@d",
         "plugin": "security-guidance@d", "available": True, "missing": [], "mandatory": False, "controllable": True},
        {"id": "plugin:hookify@d", "kind": "plugin", "source": "user", "name": "hookify@d", "plugin": None,
         "available": True, "missing": [], "mandatory": False, "controllable": True, "enabled_globally": False}]
    r = resolver.resolve(inv, cfg(profiles=["base"], disable=["plugin:*"]))
    assert r["effective"]["plugins"]["security-guidance@d"] is True              # projeto não desliga
    assert r["decisions"]["hook:plugin:security-guidance@d"]["state"] == "linked"  # e o hook dele roda
    assert r["effective"]["plugins"]["hookify@d"] is False                       # desligado globalmente: não força
    r2 = resolver.resolve(inv, cfg(profiles=["base"]), policy={"unprotect": ["plugin:security-guidance@*"]})
    assert r2["effective"]["plugins"]["security-guidance@d"] is False            # só o dono da máquina libera


def test_generated_settings_never_switch_hooks_off_or_touch_managed_keys(env):
    for c in (cfg(profiles=["base"]), cfg(disable=["hook:*", "plugin:*", "mcp:*", "skill:*"]),
              cfg(mode="strict", enable=["hook:optional:swift-lint"])):
        s = claude_adapter.build(res_of(env, c), env["inv"], env["hooks"])["settings"]
        assert set(s) <= {"enabledPlugins", "skillOverrides", "deniedMcpServers", "hooks"}
        assert "disableAllHooks" not in json.dumps(s) and "allowManagedHooksOnly" not in json.dumps(s)


def test_multi_owner_component_runs_if_any_owner_is_on(env):
    inv = [dict(x) for x in env["inv"]]
    for x in inv:
        if x["id"] == "skill:plugin:web-kit:ui":
            x["also_plugins"] = ["games@mk"]
    r = resolver.resolve(inv, cfg(enable=["plugin:games@mk"], disable=["plugin:web-kit@mk"]))
    assert r["decisions"]["skill:plugin:web-kit:ui"]["state"] == "linked"        # roda pelo outro dono
    r2 = resolver.resolve(inv, cfg(disable=["plugin:games@mk", "plugin:web-kit@mk"]))
    assert r2["decisions"]["skill:plugin:web-kit:ui"]["state"] == "disabled"


def test_catalog_merges_the_same_plugin_installed_and_synced_into_one_multi_owner_item(env):
    cdir = env["cdir"]
    acct = os.path.join(cdir, "plugins", "synced", "acct1")
    _w(os.path.join(acct, "manifest.json"), {"plugins": [{"name": "web-kit"}]})
    _skill(os.path.join(acct, "web-kit", "skills"), "ui")                      # mesma skill do plugin do usuário
    skipped = []
    inv = catalog.inventory(cdir, env["proj"], env["hooks"], {}, which=WHICH, skipped=skipped)
    ui = next(x for x in inv if x["id"] == "skill:plugin:web-kit:ui")
    assert ui["plugin"] == "web-kit@mk" and ui["also_plugins"] == ["web-kit@synced"] and skipped == []
    r = resolver.resolve(inv, cfg(disable=["plugin:web-kit@mk"], enable=["plugin:web-kit@synced"]))
    assert r["decisions"]["skill:plugin:web-kit:ui"]["state"] == "linked"        # desligar um dono não basta


def test_strict_never_serves_a_repository_mcp_config(env):
    assert catalog.local_mcp_config(env["cdir"], env["proj"], "proj-srv", "project") is None
    assert catalog.local_mcp_config(env["cdir"], env["proj"], "local-one", "local") == {"command": "python3"}


def test_approvals_rejected_wins_even_if_another_row_approves(tmp_path):
    class Light:
        """A consulta do launch não pode baixar files nem atribuições aprovadas."""
        def rejected_config_items(self, target, kinds):
            assert target == "mac" and set(kinds) == {"skill", "mcp", "plugin"}
            return [{"id": "i1", "kind": "mcp", "name": "claude:foo"}, {"id": "i2", "kind": "plugin", "name": "codex:bar"}]

        def config_items(self, *a, **k):
            raise AssertionError("approvals não deve listar config_items com files")
    got, _ = repo.Repo(store=Light(), home=str(tmp_path / "h")).approvals("mac")
    assert got == {"mcp:user:foo": "rejected"}


def test_plugin_workflows_are_skills_of_the_plugin(env):
    _w(os.path.join(env["tmp"], "plugins", "games", "workflows", "scan.js"), "export default {}")
    inv = catalog.inventory(env["cdir"], env["proj"], env["hooks"], {}, which=WHICH)
    wf = next(x for x in inv if x["id"] == "skill:plugin:games:scan")
    assert wf["name"] == "games:scan" and wf["plugin"] == "games@mk"
    r = resolver.resolve(inv, cfg(enable=["plugin:games@mk"]))
    assert "games:scan" in r["effective"]["skills"]                          # vem com o plugin, não é divergência


def test_verify_learns_dynamic_mcps_and_the_next_launch_denies_them(env, tmp_path, monkeypatch):
    real_inventory = catalog.inventory                                       # _ctx troca por um mock
    ctx = _ctx(env, tmp_path, monkeypatch)
    init = {"claude_code_version": "2.1.341", "skills": [], "plugins": [],
            "mcp_servers": [{"name": "term-tool", "source": "dynamic", "status": "connected"},
                            {"name": "agent-memory-hub", "source": "dynamic", "status": "connected"}]}
    monkeypatch.setattr(cli, "probe", lambda *a, **k: (init, None, "success", {"hooks": {}, "returncode": 0}))
    cli.verify(ctx)
    obs = json.load(open(ctx.observed_path))
    assert obs["dynamic"] == ["term-tool"]                                   # o hub já é conhecido: não vira dynamic
    inv = real_inventory(env["cdir"], env["proj"], env["hooks"], obs, which=WHICH)
    assert "term-tool" in resolver.resolve(inv, cfg(profiles=["base"]))["effective"]["mcp_denied"]


def test_status_line_names_the_account_in_use(env, tmp_path, monkeypatch):
    ctx = _ctx(env, tmp_path, monkeypatch)
    assert cli.prepare_launch(ctx, timeout=1)["line"].startswith("amh [conta padrão: ~/.claude] ")
    work = os.path.join(os.path.expanduser("~"), ".claude-work")
    ctx.account, ctx.config_dir = identity.account({"CLAUDE_CONFIG_DIR": work}), work
    assert cli.account_label(ctx) == "conta work: ~/.claude-work"
    assert cli.prepare_launch(ctx, timeout=1)["line"].startswith("amh [conta work: ~/.claude-work] ")


def test_subcommand_list_matches_2_1_345():
    assert cli.launch_argv(["config"])[0] is True          # na 2.1.345 virou texto de prompt: abre sessão
    assert cli.launch_argv(["migrate-installer"])[0] is True
    assert cli.launch_argv(["plugin", "list"])[0] is False
    assert cli.BUILTIN_SKILLS["2.1.345"] == cli.BUILTIN_SKILLS["2.1.341"]
