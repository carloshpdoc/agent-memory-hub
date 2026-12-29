"""As mensagens de configuração dizem o que falta no backend em uso, não sempre SUPABASE_*."""
import os
import subprocess
import sys

import pytest

import doctor
import store
from store import config

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture
def env(monkeypatch):
    values = {}
    monkeypatch.setattr(config, "get", lambda k, d=None: values.get(k) or d)
    return values


def test_missing_config_follows_the_backend(env):
    assert store.missing_config() == ["SUPABASE_URL", "SUPABASE_SECRET_KEY"]
    env["AMH_BACKEND"] = "postgrest"
    env["AMH_API_URL"] = "https://h"
    assert store.missing_config() == ["AMH_API_KEY"]
    assert store.missing_config(embed=True) == ["AMH_API_KEY", "EMBED_URL"]
    env["AMH_BACKEND"] = "sqlite"
    assert store.missing_config() == []


def test_missing_config_embed_on_supabase(env):
    env.update(SUPABASE_URL="u", SUPABASE_SECRET_KEY="k")
    assert store.missing_config(embed=True) == ["EMBED_KEY"]


def test_no_message_hardcodes_the_supabase_variables():
    out = subprocess.run(["git", "grep", "-nE", r"(ERRO|log\(|SystemExit).*SUPABASE_", "--", "*.py", ":!tests",
                          ":!scripts/copy_store.py"],
                         cwd=ROOT, capture_output=True, text=True).stdout
    assert not out, out


def _env_line(backend, env):
    rep = doctor.Report()
    doctor.check_env(rep, env, backend, None)
    return next(c for c in rep.checks if c["check"] == "env obrigatório")


def test_doctor_requires_the_variables_of_the_active_backend(env):
    env.update(AMH_BACKEND="postgrest", AMH_API_URL="https://h")
    line = _env_line("postgrest", env)
    assert line["status"] == "fail" and "AMH_API_KEY" in line["detail"] and "SUPABASE" not in line["detail"]
    env["AMH_API_KEY"] = "k"
    assert _env_line("postgrest", env)["status"] == "ok"


def test_doctor_reports_the_embedding_server(monkeypatch):
    class Down:
        can_embed = True

        def embed(self, text):
            raise RuntimeError("fora do ar")
    rep = doctor.Report()
    doctor.check_embeddings(rep, Down())
    assert rep.checks[0]["status"] == "warn" and "fora do ar" in rep.checks[0]["detail"]


def test_dashboard_env_switches_backend_and_keeps_the_token(tmp_path):
    old, boot = tmp_path / "old", tmp_path / "boot"
    old.write_text("SUPABASE_URL=https://s\nSUPABASE_SECRET_KEY=x\nDASHBOARD_TOKEN=tok\nOUTRA=1\n")
    boot.write_text("AMH_BACKEND=postgrest\nAMH_API_URL=http://127.0.0.1:8097\nAMH_API_KEY=k\n")
    out = subprocess.run([sys.executable, os.path.join(ROOT, "dashboard", "merge_env.py"), str(old), str(boot)],
                         capture_output=True, text=True, check=True).stdout
    assert out.splitlines() == ["DASHBOARD_TOKEN=tok", "OUTRA=1", "AMH_BACKEND=postgrest",
                                "AMH_API_URL=http://127.0.0.1:8097", "AMH_API_KEY=k"]
