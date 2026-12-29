"""dashboard/deploy.sh com ssh e rsync remoto trocados por dublês; .env.example utilizável."""
import os
import re
import shutil
import subprocess

import pytest

from store.config import load_env

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.mark.parametrize("env, expected", [
    ('SUPABASE_URL="https://s"\nSUPABASE_SECRET_KEY="k"\n',
     "AMH_BACKEND=supabase\nSUPABASE_URL=https://s\nSUPABASE_SECRET_KEY=k\n"),
    ('AMH_BACKEND="postgrest"\nAMH_API_URL="https://a"\nAMH_API_KEY="j"\n',
     "AMH_BACKEND=postgrest\nAMH_API_URL=http://127.0.0.1:8097\nAMH_API_KEY=j\n"),
    ('SUPABASE_URL="https://s"\n', None),
])
def test_dashboard_deploy_sends_the_active_backend(tmp_path, env, expected):
    repo, bin_ = tmp_path / "repo", tmp_path / "bin"
    bin_.mkdir()
    for d in ("dashboard", "hooks", "scripts"):
        shutil.copytree(os.path.join(ROOT, d), repo / d, ignore=shutil.ignore_patterns("__pycache__", ".venv", "deploy.env"))
    (repo / ".env").write_text(env)
    out = tmp_path / "bootstrap"
    (bin_ / "ssh").write_text("#!/bin/sh\nexit 0\n")
    (bin_ / "rsync").write_text(f"""#!/usr/bin/env bash
case " $* " in *" -e "*) for a in "$@"; do [ -f "$a/.env.bootstrap" ] && cp "$a/.env.bootstrap" "{out}"; done; exit 0;; esac
exec {shutil.which("rsync")} "$@"
""")
    for f in bin_.iterdir():
        f.chmod(0o755)
    r = subprocess.run(["bash", str(repo / "dashboard/deploy.sh")], capture_output=True, text=True, env={
        "PATH": f"{bin_}:{os.environ['PATH']}", "HOME": str(tmp_path), "SSH_KEY": "k", "SSM_INSTANCE": "i", "AWS_PROFILE_DEPLOY": "p"})
    if expected is None:
        assert r.returncode == 1 and "SUPABASE_SECRET_KEY" in r.stderr
    else:
        assert r.returncode == 0, r.stdout + r.stderr
        assert out.read_text() == expected


def test_env_example_works_when_uncommented(tmp_path):
    text = open(os.path.join(ROOT, ".env.example")).read()
    block = text[text.index("# --- Your own Postgres"):text.index("# --- Backup module")]
    f = tmp_path / ".env"
    f.write_text("\n".join(ln[2:] for ln in block.splitlines() if re.match(r"# [A-Z0-9_]+=", ln)))
    env = load_env(str(f))
    assert env["AMH_BACKEND"] == "postgrest" and env["EMBED_URL"] == "http://127.0.0.1:8099"
    assert env["S3_REGION"] == "us-east-1" and {"S3_BUCKET", "S3_ACCESS_KEY", "S3_SECRET_KEY"} <= env.keys()
