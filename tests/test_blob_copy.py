"""Cópia dos arquivos brutos entre dois backends, com SHA-256 relido do destino."""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "server"))
import blob_copy  # noqa: E402


class Mem:
    def __init__(self, files=None):
        self.files = {k: (v, "t0") for k, v in (files or {}).items()}
        self.gets, self.fail, self.corrupt = [], set(), set()

    def list_blobs(self, bucket):
        return {k: {"size": len(v), "updated": u} for k, (v, u) in self.files.items()}

    def get_blob(self, bucket, path):
        self.gets.append(path)
        if path in self.fail:
            raise OSError("rede")
        return self.files[path][0]

    def put_blob(self, bucket, path, data, **k):
        self.files[path] = (b"x" + data[1:] if path in self.corrupt else data, "s3")


@pytest.fixture
def man(tmp_path):
    return str(tmp_path / "manifesto.json")


def test_copies_and_accounts_for_everything(man):
    a, b = Mem({"m/a.gz": b"aaa", "m/b.gz": b"bb"}), Mem({"antigo.gz": b"z"})
    r = blob_copy.sync(a, b, man)
    assert (r.listed, r.copied, r.same, len(r.errors)) == (2, 2, 0, 0) and r.ok
    assert b.files["m/a.gz"][0] == b"aaa"
    assert r.only_dst == ["antigo.gz"] and "antigo.gz" in b.files     # relata, não apaga
    assert json.load(open(man))["m/b.gz"]["sha256"] == blob_copy.sha(b"bb")


def test_second_run_downloads_only_what_changed(man):
    a, b = Mem({"a": b"1", "b": b"2"}), Mem()
    blob_copy.sync(a, b, man)
    a.gets.clear()
    a.files["b"] = (b"3", "t1")                      # mesmo tamanho, carimbo novo
    r = blob_copy.sync(a, b, man)
    assert (r.copied, r.same) == (1, 1) and a.gets == ["b"] and b.files["b"][0] == b"3"


def test_file_gone_from_the_destination_is_copied_again(man):
    a, b = Mem({"a": b"1"}), Mem()
    blob_copy.sync(a, b, man)
    del b.files["a"]
    assert blob_copy.sync(a, b, man).copied == 1 and "a" in b.files


def test_errors_are_counted_and_retried_next_time(man):
    a, b = Mem({"a": b"1", "b": b"2", "c": b"3"}), Mem()
    a.fail, b.corrupt = {"a"}, {"b"}
    r = blob_copy.sync(a, b, man)
    assert not r.ok and set(r.errors) == {"a", "b"} and "SHA-256" in r.errors["b"]
    assert r.listed == r.copied + r.same + len(r.errors)
    a.fail, b.corrupt = set(), set()
    r = blob_copy.sync(a, b, man)
    assert r.ok and (r.copied, r.same) == (2, 1)
