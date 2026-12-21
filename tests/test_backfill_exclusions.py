"""Backfill, registro de exclusões e health.

O bug que isto trava: o nightly põe AMH_NO_CAPTURE=1 em todo passo, o hook de captura saía calado com
ela, e o passo claude nunca importou uma sessão. Corrigir só isso importaria como memória as sessões
abertas com a variável de propósito; por isso o registro.

A parte de integração roda os scripts de verdade (subprocessos) numa cópia do repo em tmp, com HOME
falso, .env próprio e SQLite: nada chega ao banco nem aos logs reais.
"""
import json
import multiprocessing
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone

import pytest

import capture_session
import exclusions as X
import nightly
import ops_snapshot

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SID = "11111111-1111-4111-8111-{:012d}".format


# ---- registro (unidade) ------------------------------------------------------------------------

def test_record_is_idempotent_and_carries_only_the_six_fields(tmp_path):
    p = str(tmp_path / "x.jsonl")
    assert X.record(SID(1), ".claude", "AMH_NO_CAPTURE", "hook:Stop", p=p) is True
    assert X.record(SID(1), ".claude", "outro", "hook:SessionEnd", p=p) is False
    lines = open(p).read().splitlines()
    assert len(lines) == 1
    rec = json.loads(lines[0])
    assert set(rec) == {"session_id", "account_id", "runtime", "reason", "source", "excluded_at"}
    assert (rec["reason"], rec["source"]) == ("AMH_NO_CAPTURE", "hook:Stop")   # vale a primeira
    assert os.stat(p).st_mode & 0o777 == 0o600


def test_accounts_are_separate(tmp_path):
    p = str(tmp_path / "x.jsonl")
    X.record(SID(1), ".claude", "r", "s", p=p)
    assert (".claude-work", SID(1)) not in X.load(p)
    assert X.record(SID(1), ".claude-work", "r", "s", p=p) is True
    assert X.account_of("/Users/u/.claude-work/projects/-x/a.jsonl", {}) == ".claude-work"
    assert X.account_of("", {"CLAUDE_CONFIG_DIR": "/Users/u/.claude-work/"}) == ".claude-work"
    assert X.account_of(None, {}) == ".claude"


def _many(p):
    real = X._parse

    def slow(lines, where):          # abre a janela entre "já existe?" e gravar
        out = real(lines, where)
        time.sleep(0.02)
        return out
    X._parse = slow
    return sum(X.record(SID(i), ".claude", "r", "s", p=p) for i in range(8))


def test_concurrent_writers_never_duplicate_or_tear(tmp_path):
    p = str(tmp_path / "x.jsonl")
    with multiprocessing.get_context("spawn").Pool(4) as pool:
        added = pool.map(_many, [p] * 4, chunksize=1)
    assert sum(added) == 8           # cada id foi acrescentado por um processo só
    assert len(open(p).read().splitlines()) == len(X.load(p)) == 8


def test_corrupt_registry_is_an_error_not_an_empty_one(tmp_path):
    p = tmp_path / "x.jsonl"
    X.record(SID(1), ".claude", "r", "s", p=str(p))
    p.write_text(p.read_text() + '{"session_id": "tr')
    with pytest.raises(X.ExclusionsError, match="linha 2"):
        X.load(str(p))
    with pytest.raises(X.ExclusionsError):
        X.record(SID(2), ".claude", "r", "s", p=str(p))


def test_missing_final_newline_does_not_glue_two_records(tmp_path):
    p = tmp_path / "x.jsonl"
    X.record(SID(1), ".claude", "r", "s", p=str(p))
    p.write_text(p.read_text().rstrip("\n"))
    X.record(SID(2), ".claude", "r", "s", p=str(p))
    assert len(X.load(str(p))) == 2


def test_failed_write_leaves_no_partial_line(tmp_path, monkeypatch):
    p = str(tmp_path / "x.jsonl")
    X.record(SID(1), ".claude", "r", "s", p=p)
    before, real = open(p).read(), os.write
    monkeypatch.setattr(X.os, "write", lambda fd, d: real(fd, d[:10]))
    with pytest.raises(X.ExclusionsError, match="incompleta"):
        X.record(SID(2), ".claude", "r", "s", p=p)
    assert open(p).read() == before


@pytest.mark.parametrize("sid,account", [("", ".claude"), ("a\nb", ".claude"), ("../x", ".claude"), (SID(1), "a/b")])
def test_rejects_ids_that_are_not_ids(tmp_path, sid, account):
    with pytest.raises(X.ExclusionsError):
        X.record(sid, account, "r", "s", p=str(tmp_path / "x.jsonl"))


def test_http_error_label_has_the_postgres_code_and_not_the_body():
    body = b'{"code":"57014","details":null,"message":"canceling statement due to statement timeout"}'
    assert capture_session.http_error_label(500, body) == "HTTP 500 (57014)"
    assert capture_session.http_error_label(502, b"<html>") == "HTTP 502"


def test_a_lost_exclusion_counts_as_an_error_in_the_snapshot(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc)
    log = tmp_path / "capture.log"
    log.write_text(f"{now.isoformat()} {X.FAILED_MARK} .claude/{SID(1)}: x\n{now.isoformat()} OK sessao {SID(2)} salva\n")
    monkeypatch.setattr(ops_snapshot, "CAPTURE_LOG", str(log))
    st = ops_snapshot.capture_stats(now)
    assert (st["ok_24h"], st["err_24h"]) == (1, 1)


# ---- nightly -----------------------------------------------------------------------------------

def test_nightly_only_imports_when_switched_on(monkeypatch):
    from store import config
    monkeypatch.setattr(config, "ENV", {})
    monkeypatch.delenv("NIGHTLY_BACKFILL", raising=False)
    assert nightly.steps(False)[0][1][-1] == "--report-only"
    monkeypatch.setattr(config, "ENV", {"NIGHTLY_BACKFILL": "1"})
    assert nightly.steps(False)[0][1][-1].endswith("backfill_sessions.py")


def test_nightly_keeps_the_other_steps_and_the_guard(monkeypatch):
    plan = {name: [os.path.basename(c) for c in cmd[1:]] for name, cmd, _ in nightly.steps(False)}
    assert list(plan) == ["claude", "codex", "cursor", "cursor_cli", "extract", "verify", "embed", "archive", "sync"]
    assert plan["extract"] == ["extract_facts.py", "--loop"]
    assert plan["embed"] == ["embed_pending.py"]
    assert plan["archive"] == ["archive_transcripts.py"]
    r = nightly.run_step("embed", [sys.executable, "-c", "import os; print(os.environ['AMH_NO_CAPTURE'])"], {})
    assert r["last_line"] == "1"


# ---- integração --------------------------------------------------------------------------------

class Box:
    """Cópia isolada do hub + HOME com transcrições."""

    def __init__(self, tmp):
        self.repo, self.home, self.db = tmp / "hub", tmp / "home", tmp / "hub.db"
        for d in ("hooks", "scripts", "sql"):
            shutil.copytree(os.path.join(ROOT, d), self.repo / d,
                            ignore=shutil.ignore_patterns("__pycache__", "*.log", ".ops_pushed", ".sync*"))
        (tmp / "env").write_text("")
        self.log = self.repo / "hooks" / "capture.log"
        self.registry = self.repo / ".capture-exclusions.jsonl"
        self.state = self.repo / ".backfill-state.json"
        self.env = {"PATH": os.environ["PATH"], "HOME": str(self.home), "AMH_BACKEND": "sqlite",
                    "AMH_DB": str(self.db), "AGENT_MEMORY_HUB_ENV": str(tmp / "env")}

    def session(self, n, *user, account=".claude", tail=""):
        d = self.home / account / "projects" / "-proj"
        d.mkdir(parents=True, exist_ok=True)
        rows = [{"type": "user", "cwd": str(self.home), "timestamp": "2026-01-01T00:00:00Z",
                 "message": {"content": u}} for u in user]
        f = d / f"{SID(n)}.jsonl"
        f.write_text("".join(json.dumps(r) + "\n" for r in rows) + tail)
        return f

    def py(self, script, *args, stdin=None, **env):
        return subprocess.run([sys.executable, str(self.repo / script), *args], input=stdin, text=True,
                              capture_output=True, env={**self.env, **env}, cwd=self.repo, timeout=120)

    def hook(self, script, transcript, event, **env):
        payload = {"session_id": transcript.stem, "transcript_path": str(transcript), "cwd": str(self.home),
                   "hook_event_name": event, "source": "startup"}
        r = self.py(f"hooks/{script}", stdin=json.dumps(payload), **env)
        assert r.returncode == 0, r.stderr
        return r

    def nightly_claude(self):
        """O passo claude pelo próprio run_step do job, com NIGHTLY_BACKFILL=1."""
        code = ("import json, nightly; name, cmd, extra = nightly.steps(False)[0]; "
                "print(json.dumps(nightly.run_step(name, cmd, extra)))")
        r = subprocess.run([sys.executable, "-c", code], text=True, capture_output=True, cwd=self.repo,
                           timeout=120, env={**self.env, "NIGHTLY_BACKFILL": "1", "PYTHONPATH": str(self.repo / "scripts")})
        assert r.returncode == 0, r.stderr
        return json.loads(r.stdout.splitlines()[-1])

    def saved(self):
        if not self.db.exists():
            return []
        with sqlite3.connect(self.db) as c:
            return sorted(r[0] for r in c.execute("select session_id from sessions"))


@pytest.fixture
def box(tmp_path):
    return Box(tmp_path)


def test_nightly_step_recovers_a_normal_session(box):
    box.session(1, "arruma o bug do login")
    r = box.nightly_claude()
    assert r["ok"], r
    assert box.saved() == [SID(1)]
    assert not box.registry.exists()      # recuperar não é excluir
    assert "enviadas 1 sessões; 0 falharam" in r["last_line"]


@pytest.mark.parametrize("script,event", [("recall_session.py", "SessionStart"), ("capture_session.py", "Stop"),
                                          ("capture_session.py", "SessionEnd")])
def test_no_capture_session_is_recorded_once_and_never_imported(box, script, event):
    f = box.session(1, "reply with just: ok")
    for _ in range(3):
        box.hook(script, f, event, AMH_NO_CAPTURE="1")
    rec = json.loads(box.registry.read_text())     # uma linha só
    assert (rec["session_id"], rec["account_id"], rec["source"]) == (SID(1), ".claude", f"hook:{event}")
    assert box.log.read_text().count(SID(1)) == 1
    assert "reply with" not in box.registry.read_text() + box.log.read_text()
    # outro processo, depois: o registro continua valendo, no nightly e à mão
    assert box.nightly_claude()["ok"]
    assert box.py("scripts/backfill_sessions.py").returncode == 0
    assert box.saved() == []
    assert box.log.read_text().count(SID(1)) == 1  # e não vira log diário


def test_exclusion_in_one_account_does_not_hide_the_other(box):
    f = box.session(1, "lab")
    box.session(2, "trabalho", account=".claude-work")
    box.hook("recall_session.py", f, "SessionStart", AMH_NO_CAPTURE="1")
    box.nightly_claude()
    assert box.saved() == [SID(2)]


def test_internal_empty_and_interrupted(box):
    box.session(1, capture_session.INTERNAL_PROMPT_MARKER + "\nextraia")
    box.session(2)
    box.session(3, "sessão morta no meio", tail='{"type": "assistant", "mess')
    box.session(4, tail="lixo que não é json\n")
    r = box.nightly_claude()
    assert r["ok"], r
    assert box.saved() == [SID(3)]
    out = box.py("scripts/backfill_sessions.py", "--dry-run").stdout
    assert ("4 transcripts locais: 1 já no banco; 0 desatualizadas; 0 fora de propósito; 1 internas do hub; 1 vazias; "
            "0 elegíveis; 0 com falha; 1 sem classificação") in out


def test_rerun_does_not_duplicate_or_capture_again(box):
    box.session(1, "oi")
    box.nightly_claude()
    log = box.log.read_text()
    assert box.nightly_claude()["last_line"].startswith("enviadas 0 sessões; 0 falharam")
    assert box.saved() == [SID(1)]
    assert box.log.read_text() == log


def test_report_only_and_dry_run_import_nothing(box):
    box.session(1, "oi")
    for flag in ("--dry-run", "--report-only"):
        r = box.py("scripts/backfill_sessions.py", flag, AMH_NO_CAPTURE="1")
        assert r.returncode == 0 and "nada enviado; 1 a enviar" in r.stdout
    assert box.saved() == [] and not box.registry.exists() and not box.state.exists()


def test_failure_is_explained_and_parked_after_three_tries(box):
    box.session(1, "oi")
    cap = box.repo / "hooks" / "capture_session.py"
    good = cap.read_text()
    cap.write_text(good.replace("status = store.upsert_session(strip_nul(row))", "raise TimeoutError('x')"))
    for n in (1, 2, 3):
        r = box.nightly_claude()
        assert not r["ok"] and f"tentativa {n}/3" in r["error"] and "erro: TimeoutError" in r["error"]
    assert "suspensa" in r["error"] and "1 suspensas" in r["last_line"]
    r = box.nightly_claude()                       # não insiste, e não esconde
    assert r["ok"] and "1 suspensas" in r["last_line"]
    assert "1 com falha de captura, 1 suspensas (1x erro: TimeoutError)" in box.py("scripts/memory.py", "health").stdout
    cap.write_text(good)
    assert box.py("scripts/backfill_sessions.py", "--retry-failed").returncode == 0
    assert box.saved() == [SID(1)] and json.loads(box.state.read_text()) == {}


def test_a_capture_that_kills_the_job_still_counts_as_a_try(box):
    box.session(1, "oi")
    bf = box.repo / "scripts" / "backfill_sessions.py"
    bf.write_text(bf.read_text().replace("        said[t] = capture(t)\n", "        os._exit(9)\n"))
    box.py("scripts/backfill_sessions.py")
    (entry,) = json.loads(box.state.read_text()).values()
    assert (entry["attempts"], entry["last_error"]) == (1, "interrompida")


def test_unwritable_registry_blocks_the_import_instead_of_leaking(box):
    f = box.session(1, "lab")
    box.registry.mkdir()                           # gravar e ler falham
    box.hook("recall_session.py", f, "SessionStart", AMH_NO_CAPTURE="1")
    assert X.FAILED_MARK in box.log.read_text()
    r = box.nightly_claude()
    assert not r["ok"] and "importação parada" in r["error"]
    health = box.py("scripts/memory.py", "health").stdout
    assert "não dá para medir" in health and "0 ok, 1 erros" in health
    assert X.FAILED_MARK in box.py("scripts/memory.py", "log").stdout
    box.registry.rmdir()                           # voltou, mas aquela exclusão se perdeu
    assert box.nightly_claude()["ok"]
    assert box.saved() == []
    assert "exclusão não gravada" in box.py("scripts/backfill_sessions.py", "--dry-run").stdout


def test_exclusion_recorded_while_the_backfill_runs_is_respected(box):
    """A 1a captura registra a exclusão da 2a, que já estava no lote."""
    box.session(1, "normal")
    box.session(2, "lab")
    cap = box.repo / "hooks" / "capture_session.py"
    cap.write_text(cap.read_text().replace(
        "def main():\n", f"def main():\n    exclusions.record({SID(2)!r}, '.claude', 'r', 'hook:SessionStart')\n", 1))
    r = box.nightly_claude()
    assert r["ok"] and "enviadas 1 sessões; 0 falharam" in r["last_line"]
    assert box.saved() == [SID(1)]


def test_lost_exclusion_blocks_only_its_own_account(box):
    f = box.session(1, "lab")
    box.session(1, "trabalho", account=".claude-work")
    box.registry.mkdir()
    box.hook("recall_session.py", f, "SessionStart", AMH_NO_CAPTURE="1")
    box.registry.rmdir()
    out = box.py("scripts/backfill_sessions.py", "--dry-run").stdout
    assert f"[dry] .claude-work {SID(1)}" in out and f"[sem classificação] .claude {SID(1)}" in out


@pytest.mark.parametrize("raw", ["[]", "null", '"x"', "{"])
@pytest.mark.parametrize("env", [{}, {"AMH_NO_CAPTURE": "1"}])
def test_hooks_survive_a_payload_that_is_not_an_object(box, raw, env):
    for script in ("capture_session.py", "recall_session.py"):
        r = box.py(f"hooks/{script}", stdin=raw, **env)
        assert (r.returncode, r.stderr) == (0, "")


def test_error_body_never_reaches_the_log(box):
    f = box.session(1, "oi")
    cap = box.repo / "hooks" / "capture_session.py"
    body = '{"code":"23514","details":"Failing row contains (segredo do usuario)"}'
    cap.write_text(cap.read_text().replace(
        "status = store.upsert_session(strip_nul(row))",
        f"import io; raise urllib.error.HTTPError('u', 400, 'm', None, io.BytesIO({body.encode()!r}))"))
    box.hook("capture_session.py", f, "SessionEnd")
    assert f"HTTPError 400 ao salvar {SID(1)}: HTTP 400 (23514)" in box.log.read_text()
    assert "segredo" not in box.log.read_text()


@pytest.mark.parametrize("raw", ["{", "[]", '{"a/b": {"attempts": 1}}', '{"a/b": {"attempts": "1", "last_error": ""}}'])
def test_corrupt_attempts_file_blocks_the_import(box, raw):
    box.session(1, "oi")
    box.state.write_text(raw)
    r = box.nightly_claude()
    assert not r["ok"] and "ilegível" in r["error"] and box.saved() == []


def test_health_and_backfill_agree(box):
    box.hook("recall_session.py", box.session(1, "lab"), "SessionStart", AMH_NO_CAPTURE="1")
    box.session(2, "salva")
    box.nightly_claude()
    box.session(3, "elegível")
    box.session(4, capture_session.INTERNAL_PROMPT_MARKER)
    box.session(5)
    report = box.py("scripts/backfill_sessions.py", "--report-only").stdout
    assert ("5 transcripts locais: 1 já no banco; 0 desatualizadas; 1 fora de propósito; 1 internas do hub; 1 vazias; "
            "1 elegíveis; 0 com falha; 0 sem classificação") in report
    health = box.py("scripts/memory.py", "health").stdout
    assert "1/2 sessões locais salvas" in health
    assert "não contam: 1 fora de propósito, 1 internas do hub, 1 vazias" in health
    assert "1 elegíveis ainda não capturadas" in health


def test_live_capture_is_unchanged(box):
    f = box.session(1, "oi")
    for event in ("Stop", "SessionEnd"):
        r = box.hook("capture_session.py", f, event)
        assert r.stdout == ""                      # o resultado em JSON é só para o backfill
    assert box.saved() == [SID(1)] and not box.registry.exists()
    assert f"OK sessao {SID(1)} salva" in box.log.read_text()


def test_backfill_child_never_records_an_exclusion(box):
    f = box.session(1, "oi")
    box.hook("capture_session.py", f, "SessionEnd", AMH_NO_CAPTURE="1", AMH_CAPTURE_SOURCE="backfill")
    assert not box.registry.exists() and box.saved() == []


def test_cursor_cli_session_is_not_filed_under_a_claude_account(box):
    d = box.home / ".cursor" / "projects" / "p" / "agent-transcripts" / SID(1)
    d.mkdir(parents=True)
    f = d / f"{SID(1)}.jsonl"
    f.write_text("")
    box.hook("capture_session.py", f, "Stop", AMH_NO_CAPTURE="1")
    assert not box.registry.exists()


def test_reviewed_list_is_all_or_nothing_and_needs_apply(box, tmp_path):
    box.session(1, "lab")
    box.session(2, "lab", account=".claude-work")
    ok = [{"session_id": SID(1), "account_id": ".claude", "reason": "benchmark"},
          {"session_id": SID(2), "account_id": ".claude-work", "reason": "benchmark"}]
    lst = tmp_path / "l.json"
    lst.write_text(json.dumps(ok + [{**ok[1], "account_id": ".claude"}]))   # conta trocada
    r = box.py("scripts/backfill_sessions.py", "--exclude-from", str(lst), "--apply")
    assert r.returncode == 1 and not box.registry.exists()
    lst.write_text(json.dumps(ok))
    assert "nada gravado" in box.py("scripts/backfill_sessions.py", "--exclude-from", str(lst)).stdout
    assert not box.registry.exists()
    for _ in range(2):
        r = box.py("scripts/backfill_sessions.py", "--exclude-from", str(lst), "--apply")
        assert r.returncode == 0 and "2 de 2 no registro" in r.stdout
    assert len(box.registry.read_text().splitlines()) == 2
    box.nightly_claude()
    assert box.saved() == []


# ---- conversas longas: teto, espera e gravação atrasada ------------------------------------------

def long_text(n_turns, size=1000):
    return "\n\n".join(f"[user]\nturno {i:05d} " + "x" * size for i in range(n_turns))


def test_over_the_limit_keeps_the_start_and_the_end():
    text = long_text(6000)
    out = capture_session.fit_content(text)
    assert out.startswith("[user]\nturno 00000 ") and out.endswith(text[-500:])
    assert "turno 05999" in out and "turno 03000" in out and "turno 01200" not in out
    assert len(out) <= capture_session.MAX_CONTENT_CHARS + 60
    n = capture_session.omitted_chars(out)
    head, tail = capture_session._OMITTED_RE.split(out)[::2]
    assert n > 0 and len(head) + len(tail) + n == len(text)      # nada some sem ser contado
    assert tail.startswith("[user]\nturno")


def test_a_growing_session_changes_size_so_embeddings_are_redone():
    a, b = (capture_session.fit_content(long_text(6000) + "\n\n[assistant]\n" + "y" * k) for k in (10, 777))
    assert len(a) != len(b)


def test_subagents_give_way_to_the_conversation():
    main, subs = long_text(5500), "\n\n--- subagent a1 ---\n\n" + long_text(3000)
    out = capture_session.fit_content(main, subs)
    got_main, got_subs = out.split("\n\n--- subagent ", 1)
    assert got_main.endswith(main[-500:]) and len(got_subs) >= 400_000
    small = capture_session.fit_content(long_text(2000), subs)       # conversa cabe: fica inteira
    assert small.startswith(long_text(2000) + "\n\n--- subagent ")
    assert capture_session.fit_content("a", "\n\nb") == "a\n\nb"
    assert capture_session.omitted_chars("alguém citou [...12 caracteres omitidos...]") == 0


@pytest.fixture
def long_box(box):
    """Teto e limiar pequenos, para não gerar megabytes."""
    p = box.repo / "hooks" / "capture_state.py"
    p.write_text(p.read_text().replace("LONG_CHARS = 2_000_000", "LONG_CHARS = 2_000"))
    box.states = lambda: {f.name: json.loads(f.read_text()) for f in (box.repo / ".capture-state").glob("*.json")}
    return box


def content_of(box, n):
    with sqlite3.connect(box.db) as c:
        return c.execute("select content from sessions where session_id = ?", (SID(n),)).fetchone()[0]


def test_long_session_waits_between_stops_and_session_end_always_saves(long_box):
    f = long_box.session(1, "a" * 3000)
    long_box.hook("capture_session.py", f, "Stop")
    f = long_box.session(1, "a" * 3000, "segunda")
    long_box.hook("capture_session.py", f, "Stop")
    long_box.hook("capture_session.py", f, "Stop")  # adiar não pode apagar o horário da última gravação
    assert "segunda" not in content_of(long_box, 1)
    (st,) = long_box.states().values()
    assert st["pending"]                    # adiada, e anotada
    long_box.hook("capture_session.py", f, "SessionEnd")
    assert "segunda" in content_of(long_box, 1)
    (st,) = long_box.states().values()
    assert st["pending"] is False


def test_short_session_saves_every_turn_and_leaves_no_state(long_box):
    for texts in (["oi"], ["oi", "segunda"]):
        long_box.hook("capture_session.py", long_box.session(1, *texts), "Stop")
    assert "segunda" in content_of(long_box, 1) and long_box.states() == {}


def age(box, seconds):
    for f in (box.repo / ".capture-state").glob("*"):
        t = time.time() - seconds
        os.utime(f, (t, t))


def test_backfill_saves_the_ending_that_was_left_behind(long_box):
    f = long_box.session(1, "a" * 3000)
    long_box.hook("capture_session.py", f, "SessionEnd")
    f = long_box.session(1, "a" * 3000, "final perdido")
    long_box.hook("capture_session.py", f, "Stop")            # adiada, e a sessão morre sem SessionEnd
    assert "1 já no banco; 0 desatualizadas" in long_box.py("scripts/backfill_sessions.py", "--report-only").stdout
    age(long_box, 1000)                                        # parada há mais de SETTLED_S
    assert "0 já no banco; 1 desatualizadas" in long_box.py("scripts/backfill_sessions.py", "--report-only").stdout
    assert "1 com o final ainda não salvo" in long_box.py("scripts/memory.py", "health").stdout
    assert long_box.nightly_claude()["last_line"].startswith("enviadas 1 sessões; 0 falharam")
    assert "final perdido" in content_of(long_box, 1)
    assert long_box.nightly_claude()["last_line"].startswith("enviadas 0 sessões")


def test_failed_save_of_a_stored_session_is_retried_and_then_parked(box):
    f = box.session(1, "oi")
    box.hook("capture_session.py", f, "SessionEnd")
    cap = box.repo / "hooks" / "capture_session.py"
    good = cap.read_text()
    cap.write_text(good.replace("status = store.upsert_session(strip_nul(row))", "raise TimeoutError('x')"))
    box.hook("capture_session.py", box.session(1, "oi", "final"), "SessionEnd")
    for n in (1, 2, 3):
        age(box, 1000)
        r = box.nightly_claude()
        assert not r["ok"] and f"tentativa {n}/3" in r["error"]     # estar no banco não vira sucesso
    age(box, 1000)
    assert box.nightly_claude()["ok"]
    cap.write_text(good)
    assert box.py("scripts/backfill_sessions.py", "--retry-failed").returncode == 0
    assert "final" in content_of(box, 1)


def test_a_slow_old_save_never_overwrites_the_final_one(box, tmp_path):
    """Stop já leu a versão antiga e espera o SessionEnd gravar. Com a trava, o SessionEnd só grava
    depois dele; sem ela, gravaria antes e a versão antiga cairia por cima. Por sinais, não por tempo."""
    started, final = tmp_path / "started", tmp_path / "final"
    cap = box.repo / "hooks" / "capture_session.py"
    save = "        status = store.upsert_session(strip_nul(row))\n"
    src = cap.read_text()
    assert src.count(save) == 1
    cap.write_text(src.replace(save, f"""\
        import time as t_
        stop = payload["hook_event_name"] == "Stop"
        if stop:
            open({str(started)!r}, "w").close()
            end = t_.time() + 3
            while not os.path.exists({str(final)!r}) and t_.time() < end:
                t_.sleep(0.05)
{save}\
        stop or open({str(final)!r}, "w").close()
"""))
    f = box.session(1, "oi")
    payload = {"session_id": f.stem, "transcript_path": str(f), "cwd": str(box.home), "hook_event_name": "Stop"}
    old = subprocess.Popen([sys.executable, str(cap)], stdin=subprocess.PIPE, env=box.env, text=True)
    old.stdin.write(json.dumps(payload))
    old.stdin.close()
    end = time.time() + 60
    while not started.exists() and time.time() < end:
        time.sleep(0.05)
    assert started.exists()
    box.session(1, "oi", "o final")
    box.hook("capture_session.py", f, "SessionEnd")
    assert old.wait(60) == 0
    assert "o final" in content_of(box, 1)
    assert list((box.repo / ".capture-state").glob("*.json")) == []


def test_a_save_only_clears_its_own_pending(tmp_path, monkeypatch):
    import capture_state as cs
    monkeypatch.setattr(cs, "DIR", str(tmp_path))
    mine = cs.mark_pending(".claude", SID(1), print)
    later = cs.mark_pending(".claude", SID(1), print)        # turno novo, morto antes de gravar
    cs.mark_saved(".claude", SID(1), mine, 10, 0, print)
    assert cs.load(".claude", SID(1))["pending"] == later
    cs.mark_saved(".claude", SID(1), later, 10, 0, print)
    assert cs.load(".claude", SID(1)) == {}


def test_a_pending_written_during_a_save_is_not_erased(tmp_path, monkeypatch):
    """mark_saved já leu a anotação quando chega um turno novo: ele espera, e a pendência dele fica."""
    import threading
    import capture_state as cs
    monkeypatch.setattr(cs, "DIR", str(tmp_path))
    mine, real, out = cs.mark_pending(".claude", SID(1), print), cs.load, {}
    other = threading.Thread(target=lambda: out.update(t=cs.mark_pending(".claude", SID(1), print)))

    def load_then_other_arrives(account, sid):
        st = real(account, sid)
        if not other.ident:
            other.start()
            other.join(0.5)
        return st
    monkeypatch.setattr(cs, "load", load_then_other_arrives)
    cs.mark_saved(".claude", SID(1), mine, 10, 0, print)
    other.join(10)
    assert real(".claude", SID(1))["pending"] == out["t"]


def test_unexpected_error_does_not_break_the_hook(box):
    cap = box.repo / "hooks" / "capture_session.py"
    cap.write_text(cap.read_text().replace("    usage = claude_usage(", "    raise KeyError('x')\n    usage = claude_usage("))
    box.hook("capture_session.py", box.session(1, "oi"), "SessionEnd")
    assert "erro ao salvar" in box.log.read_text() and len(list((box.repo / ".capture-state").glob("*.json"))) == 1


def test_state_that_cannot_be_written_never_blocks_the_capture(box):
    (box.repo / ".capture-state").write_text("não é pasta")
    box.hook("capture_session.py", box.session(1, "oi"), "SessionEnd")
    assert box.saved() == [SID(1)] and "estado da captura nao gravado" in box.log.read_text()


def test_health_tells_when_the_middle_was_left_out(box):
    p = box.repo / "hooks" / "capture_session.py"
    p.write_text(p.read_text().replace("MAX_CONTENT_CHARS = 5_000_000", "MAX_CONTENT_CHARS = 5_000")
                 .replace("HEAD_CHARS = 1_000_000", "HEAD_CHARS = 1_000").replace("SUBAGENT_CHARS = 500_000", "SUBAGENT_CHARS = 500"))
    box.hook("capture_session.py", box.session(1, "começo", *["m" * 900] * 9, "o fim"), "SessionEnd")
    assert "começo" in content_of(box, 1) and content_of(box, 1).endswith("o fim")
    assert "1 maiores que o teto" in box.py("scripts/memory.py", "health").stdout
