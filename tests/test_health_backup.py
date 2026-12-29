"""`amh health` acusa backup do servidor atrasado, com erro ou inexistente; e as peças de server/."""
import base64
import hashlib
import hmac
import json
import os
import stat
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import pytest

import memory
from store.postgrest import PostgrestStore

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _row(hours, **payload):
    at = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    return {"machine": "server-backup", "updated_at": at, "payload": payload}


@pytest.mark.parametrize("row, mark, text", [
    (_row(3, ok=True, bytes=50_000_000), "✓", "50 MB"),
    (_row(27, ok=True, bytes=50_000_000), "⚠", "27 h"),
    (_row(1, ok=False, error="s3 negado"), "⚠", "s3 negado"),
    (None, "⚠", "nenhum backup"),
])
def test_health_reports_the_server_backup(monkeypatch, capsys, row, mark, text):
    s = PostgrestStore(url="https://h", key="k")
    monkeypatch.setattr(s, "server_backup", lambda: row)
    monkeypatch.setattr(memory, "S", s)
    memory._health_backup()
    out = capsys.readouterr().out
    assert mark in out and text in out


def test_health_is_silent_on_other_backends(monkeypatch, capsys):
    monkeypatch.setattr(memory, "S", type("X", (), {"name": "supabase"})())
    memory._health_backup()
    assert capsys.readouterr().out == ""


def test_the_backup_row_is_not_a_machine(monkeypatch):
    s = PostgrestStore(url="https://h", key="k")
    monkeypatch.setattr(s, "rest", lambda path, **k: [_row(1, ok=True), {"machine": "mac", "payload": {}}])
    assert [r["machine"] for r in s.ops_statuses()] == ["mac"]


def _server(script, *args, stdin=""):
    return subprocess.run([sys.executable, os.path.join(ROOT, "server", script), *args], input=stdin,
                          capture_output=True, text=True)


def test_mint_token_is_a_valid_hs256_jwt():
    secret = "s" * 64
    head, body, sig = _server("mint_token.py", stdin=secret + "\n").stdout.strip().split(".")
    pad = lambda x: base64.urlsafe_b64decode(x + "=" * (-len(x) % 4))
    assert json.loads(pad(head)) == {"alg": "HS256", "typ": "JWT"} and json.loads(pad(body)) == {"role": "service_role"}
    assert pad(sig) == hmac.new(secret.encode(), f"{head}.{body}".encode(), hashlib.sha256).digest()


def test_mint_token_refuses_a_short_secret():
    r = _server("mint_token.py", stdin="curto")
    assert r.returncode != 0 and not r.stdout


def test_env_set_replaces_or_appends_without_echo(tmp_path):
    env = tmp_path / ".env"
    env.write_text('# nota\nA="1"\nAMH_API_KEY="velha"\nB=2\n')
    r = _server("env_set.py", str(env), "AMH_API_KEY", stdin="segredo\n")
    assert r.returncode == 0 and "segredo" not in r.stdout + r.stderr
    _server("env_set.py", str(env), "S3_BUCKET", stdin="b")
    assert env.read_text() == '# nota\nA="1"\nAMH_API_KEY="segredo"\nB=2\nS3_BUCKET="b"\n'
    assert stat.S_IMODE(env.stat().st_mode) == 0o600


@pytest.mark.parametrize("value", ["", "a\nb", 'a"b'])
def test_env_set_refuses_values_that_break_the_file(tmp_path, value):
    env = tmp_path / ".env"
    env.write_text("A=1\n")
    assert _server("env_set.py", str(env), "K", stdin=value).returncode != 0
    assert env.read_text() == "A=1\n"
