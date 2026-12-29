"""Backend postgrest: as consultas do Supabase num PostgREST próprio (raiz da URL, sem /rest/v1)."""
import io
import json

import pytest

import store
from store import config
from store.postgrest import PostgrestStore
from store.supabase import SupabaseStore


class Resp(io.BytesIO):
    headers = {"Content-Range": "0-0/7"}
    status = 200


@pytest.fixture
def sent(monkeypatch):
    """Requisições que sairiam pela rede."""
    out = []

    def urlopen(req, timeout=None):
        out.append(req)
        return Resp(b"[]")
    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    return out


def _all_calls(s):
    s.rest("sessions?limit=1")
    s.count("sessions?select=id")
    s.rpc("match_facts", {})
    s.write("facts?id=eq.1", {"kind": "x"})
    s.upsert("sessions", {"session_id": "a"}, "session_id", 5)
    s.pending_chunk_sessions(1)
    s.replace_chunks("pk", [(0, 0, 1, [0.0])], 1)
    s.update_config_item_if("i", "h", {})


def test_get_store_selects_postgrest(monkeypatch):
    monkeypatch.setenv("AMH_BACKEND", "postgrest")
    monkeypatch.setenv("AMH_API_URL", "https://h")
    monkeypatch.setenv("AMH_API_KEY", "tok")
    monkeypatch.setattr(store, "_store", None)
    s = store.get_store()
    assert type(s) is PostgrestStore and s.name == "postgrest" and s.configured


def test_missing_url_or_key_is_not_configured(monkeypatch):
    monkeypatch.setattr(config, "get", lambda k, d=None: d)
    assert not PostgrestStore().configured


def test_postgrest_calls_go_to_the_root(sent):
    _all_calls(PostgrestStore(url="https://h", key="tok"))
    urls = [r.full_url for r in sent]
    assert urls[0] == "https://h/sessions?limit=1"
    assert "https://h/rpc/match_facts" in urls
    assert not [u for u in urls if "/v1/" in u or not u.startswith("https://h/")]


def test_supabase_urls_do_not_change(sent):
    _all_calls(SupabaseStore(url="https://h", key="k", embed_key="e"))
    assert sent[0].full_url == "https://h/rest/v1/sessions?limit=1"
    assert all(r.full_url.startswith("https://h/rest/v1/") for r in sent)


@pytest.mark.parametrize("make", [lambda: PostgrestStore(url="https://h", key="tok"),
                                  lambda: SupabaseStore(url="https://h", key="tok", embed_key="e")])
def test_every_request_is_authenticated_and_identified(sent, make):
    _all_calls(make())
    for r in sent:
        assert r.get_header("Authorization") == "Bearer tok", r.full_url
        assert r.get_header("User-agent") == "agent-memory-hub", r.full_url


def test_trailing_slash_in_url(sent):
    PostgrestStore(url="https://h/", key="tok").rest("facts")
    assert sent[0].full_url == "https://h/facts"
