"""Cliente S3 em stdlib. As assinaturas esperadas vieram do botocore 1.45 com as credenciais de
exemplo da documentação da AWS e data fixa (2013-05-24)."""
import io
import json
import re
import urllib.error
from datetime import datetime, timezone

import pytest

from store.postgrest import PostgrestStore
from store.s3 import S3
from store.supabase import SupabaseStore

NOW = datetime(2013, 5, 24, tzinfo=timezone.utc)


@pytest.fixture
def s3():
    c = S3("examplebucket", "us-east-1", "AKIAIOSFODNN7EXAMPLE", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY")
    c.now = lambda: NOW
    return c


@pytest.fixture
def net(monkeypatch):
    """Requisições enviadas; `net.replies` são as respostas, em ordem."""
    class Net(list):
        replies = []
    out = Net()

    def urlopen(req, timeout=None):
        out.append(req)
        r = out.replies.pop(0) if out.replies else b""
        if isinstance(r, Exception):
            raise r
        return io.BytesIO(r)
    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    out.replies = []
    return out


def _signature(req):
    return re.search(r"Signature=(\w+)", req.get_header("Authorization")).group(1)


def test_get_signature(s3, net):
    net.replies = [b"conteudo"]
    assert s3.get("transcripts/a.jsonl.gz") == b"conteudo"
    assert net[0].full_url == "https://examplebucket.s3.us-east-1.amazonaws.com/transcripts/a.jsonl.gz"
    assert _signature(net[0]) == "1cff6092a11be3e73f3330017303f6b2cb8ed662c2525ca0947cda37456b7ec1"


def test_put_signature_with_space_accent_and_plus(s3, net):
    s3.put("transcripts/pasta com espaço/a+b.gz", b"dados", "application/gzip")
    assert net[0].get_method() == "PUT" and net[0].data == b"dados"
    assert net[0].full_url.endswith("/transcripts/pasta%20com%20espa%C3%A7o/a%2Bb.gz")
    assert _signature(net[0]) == "18c925d91ca89f201a91f64a2a7f7d8e144610875297395219fad78f6648747d"


def _page(items, token=None):
    body = "".join(f"<Contents><Key>{k}</Key><LastModified>{m}</LastModified><Size>{n}</Size></Contents>"
                   for k, n, m in items)
    more = f"<IsTruncated>true</IsTruncated><NextContinuationToken>{token}</NextContinuationToken>" if token else \
        "<IsTruncated>false</IsTruncated>"
    return f'<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">{more}{body}</ListBucketResult>'.encode()


def test_list_follows_every_page(s3, net):
    net.replies = [_page([("transcripts/a &amp; b.gz", 3, "2026-01-01T00:00:00.000Z")], "a/b+c="),
                   _page([("transcripts/c.gz", 5, "2026-01-02T00:00:00.000Z")])]
    assert s3.list("transcripts/") == {
        "transcripts/a & b.gz": {"size": 3, "updated": "2026-01-01T00:00:00.000Z"},
        "transcripts/c.gz": {"size": 5, "updated": "2026-01-02T00:00:00.000Z"}}
    assert _signature(net[1]) == "799dd637b58d63f22e9c68a54605f4d2650cb7148acb205730f91ba1d627a93a"


def test_errors_are_not_swallowed(s3, net):
    net.replies = [urllib.error.HTTPError("u", 403, "Forbidden", {}, io.BytesIO(b""))] * 3
    for call in (lambda: s3.get("a"), lambda: s3.put("a", b"", "x"), lambda: s3.list("a")):
        with pytest.raises(urllib.error.HTTPError):
            call()


def test_missing_settings_name_the_variables():
    with pytest.raises(RuntimeError, match="S3_BUCKET.*S3_SECRET_KEY"):
        S3(None, "us-east-1", "a", None).put("a", b"", "x")


# ---- nos backends --------------------------------------------------------------------------
def test_postgrest_blobs_live_under_the_bucket_prefix(monkeypatch, s3, net):
    st = PostgrestStore(url="https://h", key="k")
    st._s3 = s3
    net.replies = [b"", b"x", _page([("transcripts/m/a.gz", 1, "t")])]
    st.put_blob("transcripts", "m/a.gz", b"x")
    assert net[0].full_url.endswith("amazonaws.com/transcripts/m/a.gz")
    assert st.get_blob("transcripts", "m/a.gz") == b"x"
    assert st.list_blobs("transcripts") == {"m/a.gz": {"size": 1, "updated": "t"}}


def test_supabase_list_walks_folders_and_pages(monkeypatch):
    tree = {"": [{"name": "tool", "id": None}, {"name": "raiz.gz", "id": "1", "updated_at": "t0", "metadata": {"size": 9}}],
            "tool/": [{"name": f"{i}.gz", "id": str(i), "updated_at": "t", "metadata": {"size": i}} for i in range(1500)]}
    st = SupabaseStore(url="https://h", key="k")

    def send(url, body, headers, **k):
        assert url == "https://h/storage/v1/object/list/transcripts"
        return json.dumps(tree[body["prefix"]][body["offset"]:body["offset"] + body["limit"]]).encode()
    monkeypatch.setattr(st, "_send", send)
    got = st.list_blobs("transcripts")
    assert len(got) == 1501
    assert got["raiz.gz"] == {"size": 9, "updated": "t0"} and got["tool/1499.gz"]["size"] == 1499


def test_supabase_get_blob(net):
    net.replies = [b"abc"]
    assert SupabaseStore(url="https://h", key="k").get_blob("transcripts", "a b.gz") == b"abc"
    assert net[0].get_method() == "GET" and net[0].full_url == "https://h/storage/v1/object/transcripts/a%20b.gz"


def test_supabase_listing_survives_a_smaller_server_page(monkeypatch):
    """O servidor pode devolver menos que o limite pedido: só uma página vazia encerra."""
    from store.supabase import SupabaseStore
    names = [f"f{i}" for i in range(5)]
    s = SupabaseStore(url="https://x", key="k")
    monkeypatch.setattr(s, "_send", lambda url, body, headers, **k: json.dumps(
        [{"id": "1", "name": n, "updated_at": "t", "metadata": {"size": 1}} for n in names[body["offset"]:body["offset"] + 2]]))
    assert sorted(s.list_blobs("b")) == names
