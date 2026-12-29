"""Embeddings locais (llama-server) e o que acontece quando ele está fora do ar."""
import http.client
import io
import json
import urllib.error

import pytest

import embed_pending
import extract_facts
import memory
import memory_client as mc
import search
from store import config
from store.embedder import EmbedUnavailable, LocalEmbedder
from store.postgrest import PostgrestStore
from store.sqlite import SqliteStore
from store.supabase import SupabaseStore

URL = "http://127.0.0.1:8082"


@pytest.fixture
def server(monkeypatch):
    """llama-server de mentira: um token por caractere, vetor marcado com o nº de tokens."""
    calls = []

    def urlopen(req, timeout=None):
        body = json.loads(req.data)
        calls.append((req.full_url, body))
        if req.full_url.endswith("/tokenize"):
            return io.BytesIO(json.dumps({"tokens": [101, *range(1000, 1000 + len(body["content"])), 102]}).encode())
        data = [{"index": i, "embedding": [float(len(t))] + [0.0] * 383} for i, t in enumerate(body["input"])]
        return io.BytesIO(json.dumps({"data": data[::-1]}).encode())      # ordem trocada de propósito
    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    return calls


def _down(*a, **k):
    raise urllib.error.URLError("connection refused")


def test_embed_asks_for_special_tokens(server):
    v = LocalEmbedder(URL).embed("olá")
    assert len(v) == 384
    assert server[0] == (URL + "/tokenize", {"content": "olá", "add_special": True})
    assert server[1] == (URL + "/v1/embeddings", {"input": [[101, 1000, 1001, 1002, 102]]})


def test_long_text_is_cut_at_2000_chars_and_512_tokens(server):
    LocalEmbedder(URL).embed("x" * 5000)
    assert len(server[0][1]["content"]) == 2000
    tokens = server[1][1]["input"][0]
    assert len(tokens) == 512 and tokens[0] == 101 and tokens[510] == 1509 and tokens[511] == 102


def test_embed_texts_keeps_the_order(server):
    vecs = LocalEmbedder(URL).embed_texts(["a" * n for n in range(1, 41)])
    assert [v[0] for v in vecs] == [n + 2 for n in range(1, 41)]
    assert LocalEmbedder(URL).embed_texts([]) == []


def test_wrong_dimension_is_unavailable(monkeypatch):
    monkeypatch.setattr("urllib.request.urlopen", lambda r, timeout=None: io.BytesIO(json.dumps(
        {"tokens": [1, 2], "data": [{"index": 0, "embedding": [0.0] * 768}]}).encode()))
    with pytest.raises(EmbedUnavailable, match="768"):
        LocalEmbedder(URL).embed("a")


def test_server_down_is_unavailable(monkeypatch):
    monkeypatch.setattr("urllib.request.urlopen", _down)
    with pytest.raises(EmbedUnavailable, match="install_embed_server"):
        LocalEmbedder(URL).embed("a")


@pytest.mark.parametrize("env, supabase, sqlite, postgrest", [
    ({}, False, False, False),
    ({"EMBED_KEY": "k"}, True, True, False),
    ({"EMBED_URL": URL}, False, True, True),
])
def test_can_embed(monkeypatch, tmp_path, env, supabase, sqlite, postgrest):
    monkeypatch.setattr(config, "get", lambda k, d=None: env.get(k, d))
    assert SupabaseStore(url="u", key="k").can_embed is supabase
    assert SqliteStore(path=str(tmp_path / "a.db")).can_embed is sqlite
    assert PostgrestStore(url="u", key="k").can_embed is postgrest


def test_sqlite_uses_the_local_server_only_with_embed_url(monkeypatch, tmp_path):
    env = {}
    monkeypatch.setattr(config, "get", lambda k, d=None: env.get(k, d))
    assert isinstance(SqliteStore(path=str(tmp_path / "a.db")).embedder, SupabaseStore)
    env["EMBED_URL"] = URL
    assert isinstance(SqliteStore(path=str(tmp_path / "b.db")).embedder, LocalEmbedder)


def test_postgrest_embeds_pending_sessions_itself(monkeypatch):
    s = PostgrestStore(url="https://h", key="k")
    wrote = []
    monkeypatch.setattr(s, "rest", lambda path, **k: [{"id": "p1", "content": "a"}, {"id": "p2", "content": None}])
    monkeypatch.setattr(s, "embed_texts", lambda t: [[float(len(x))] for x in t])
    monkeypatch.setattr(s, "write", lambda path, body, **k: wrote.append((path, body)))
    assert s.embed_pending_sessions(2) == {"embedded": 2, "scanned": 2}
    assert wrote == [("sessions?id=eq.p1", {"embedding": "[1.0]"}), ("sessions?id=eq.p2", {"embedding": "[0.0]"})]


# ---- servidor fora do ar -------------------------------------------------------------------
class TextOnly:
    configured = can_embed = True

    def embed(self, text):
        raise EmbedUnavailable("fora do ar")

    embed_pending_sessions = embed
    hybrid_search = None                      # nunca chega aqui: o vetor da consulta falha antes

    def fts_sessions(self, query, project=None, limit=8):
        return [{"session_id": "s1abcdef", "project": "p", "machine": "m", "summary": "achado por texto", "content": ""}]

    def pending_embed_count(self):
        return 3


def test_recall_falls_back_to_text(monkeypatch, capsys):
    s = TextOnly()
    monkeypatch.setattr(mc, "_S", s)
    monkeypatch.setattr(mc, "EK", True)
    monkeypatch.setattr(mc, "embed", s.embed)
    assert [r["session_id"] for r in mc.recall("q")] == ["s1abcdef"]
    assert "só por texto" in capsys.readouterr().err


def test_console_search_falls_back_to_text(monkeypatch, capsys):
    s = TextOnly()
    monkeypatch.setattr(memory, "S", s)
    monkeypatch.setattr(memory, "EK", True)
    monkeypatch.setattr(memory, "embed", s.embed)
    memory.cmd_search(["q"])
    out = capsys.readouterr()
    assert "achado por texto" in out.out and "só por texto" in out.err


def test_search_script_falls_back_to_text(monkeypatch, capsys):
    monkeypatch.setattr(search, "get_store", TextOnly)
    assert search.main(["q"]) == 0
    out = capsys.readouterr()
    assert "achado por texto" in out.out and "só por texto" in out.err


def test_embed_pending_stops_and_counts(monkeypatch, capsys):
    monkeypatch.setattr(embed_pending, "get_store", TextOnly)
    assert embed_pending.main() == 1
    assert "3 sessão(ões)" in capsys.readouterr().err


def test_chunking_does_not_blame_the_session_when_the_server_is_down():
    s = TextOnly()
    s.pending_chunk_sessions = lambda n: [{"id": "a", "content": "texto", "content_len": 5}]
    s.embed_texts = s.embed
    with pytest.raises(EmbedUnavailable):
        embed_pending.chunk_pending(s, 5)


def test_extract_checks_the_server_before_calling_the_model(monkeypatch, capsys):
    monkeypatch.setattr(extract_facts, "get_store", TextOnly)
    monkeypatch.setattr(extract_facts, "load_env", lambda p: {"FACTS_LLM": "ollama"})
    monkeypatch.setattr(extract_facts, "process_batch", lambda *a, **k: pytest.fail("chamou o modelo"))
    monkeypatch.setenv("FACTS_LLM", "ollama")
    assert extract_facts.main([]) == 1
    assert "fora do ar" in capsys.readouterr().err


def test_extract_ignores_a_transient_error_in_the_check(monkeypatch):
    s = TextOnly()

    def http_546(text):
        raise urllib.error.HTTPError("u", 546, "limit", {}, None)
    s.embed, s.project_keys, ran = http_546, set, []
    monkeypatch.setattr(extract_facts, "get_store", lambda: s)
    monkeypatch.setattr(extract_facts, "load_env", lambda p: {})
    monkeypatch.setenv("FACTS_LLM", "ollama")
    monkeypatch.setattr(extract_facts, "process_batch", lambda *a, **k: ran.append(1) or (0, 0, 0))
    assert extract_facts.main([]) == 0 and ran


def test_extract_aborts_if_the_server_dies_midway(monkeypatch):
    s = TextOnly()
    s.pending_fact_sessions = lambda n, skip: [{"id": "a", "session_id": "a"}]

    def boom(*a, **k):
        raise EmbedUnavailable("caiu")
    monkeypatch.setattr(extract_facts, "_process_session", boom)
    with pytest.raises(EmbedUnavailable):
        extract_facts.process_batch(None, [], "x", s, 1, .9, .7)


@pytest.mark.parametrize("failure", [http.client.IncompleteRead(b""), {"erro": 1}])
def test_a_broken_answer_is_reported_as_unavailable(monkeypatch, failure):
    class R:
        def read(self):
            if isinstance(failure, Exception):
                raise failure
            return json.dumps(failure).encode()
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: R())
    with pytest.raises(EmbedUnavailable):
        LocalEmbedder("http://127.0.0.1:1").embed("x")
