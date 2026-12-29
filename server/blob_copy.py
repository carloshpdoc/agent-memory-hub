#!/usr/bin/env python3
"""
agent-memory-hub — copy the raw transcript archive between two backends, in either direction.

Every object is read back from the destination and compared by SHA-256. A manifest (path, size,
source timestamp, hash) makes an interrupted run resume and a second run download only what
changed. Objects that exist only in the destination are reported, never deleted, and one rewritten
in the destination after the source is never replaced without --overwrite-newer.
Coverage gate: listed == copied + same + errors; any error exits 1.

Use one manifest per direction.
Usage: python3 server/blob_copy.py --from supabase --to postgrest --manifest ~/amh-blobs.json
       ... --verify-only    # downloads both sides and compares, writes nothing
"""
import argparse
import hashlib
import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from store.postgrest import PostgrestStore  # noqa: E402
from store.supabase import SupabaseStore  # noqa: E402

BUCKET = "transcripts"
WORKERS = 6
SAVE_EVERY = 50


@dataclass
class Report:
    listed: int = 0
    copied: int = 0
    same: int = 0
    bytes: int = 0
    errors: dict = field(default_factory=dict)
    only_dst: list = field(default_factory=list)

    @property
    def ok(self):
        return not self.errors and self.listed == self.copied + self.same


def sha(data):
    return hashlib.sha256(data).hexdigest()


def _load(path):
    try:
        with open(path) as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def _save(path, manifest):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(manifest, f)
    os.replace(tmp, path)


class BadCopy(ValueError):
    """O que gravamos não voltou igual: a próxima execução pode regravar."""


def _when(info):
    return datetime.fromisoformat(re.sub(r"(\.\d+)?Z?$", "", info["updated"].replace("+00:00", "")))


def _copy_one(src, dst, path, here, there, verify_only, overwrite_newer):
    """(copiou?, sha256, bytes). Só grava se o conteúdo difere e o destino não é mais novo."""
    data = src.get_blob(BUCKET, path)
    if verify_only and not there:
        raise ValueError("falta no destino")
    if there and there["size"] == len(data) and sha(dst.get_blob(BUCKET, path)) == sha(data):
        return False, sha(data), len(data)
    if verify_only:
        raise ValueError("conteúdo diferente")
    if there and _when(there) > _when(here) and not overwrite_newer:
        raise ValueError("o destino é mais novo e diferente; não substituí (--overwrite-newer força)")
    dst.put_blob(BUCKET, path, data)
    digest = sha(data)
    if sha(dst.get_blob(BUCKET, path)) != digest:
        raise BadCopy("SHA-256 do destino não confere")
    return True, digest, len(data)


def sync(src, dst, manifest_path, log=lambda *_: None, verify_only=False, overwrite_newer=False):
    manifest = {} if verify_only else _load(manifest_path)
    here, there = src.list_blobs(BUCKET), dst.list_blobs(BUCKET)
    rep = Report(listed=len(here), only_dst=sorted(there.keys() - here.keys()))
    todo = []
    for path, info in here.items():
        seen = manifest.get(path)
        if (seen and (seen.get("size"), seen.get("updated")) == (info["size"], info["updated"])
                and there.get(path, {}).get("size") == info["size"]):
            rep.same += 1
        else:
            todo.append(path)
    log(f"{len(here)} na origem, {len(there)} no destino, {len(todo)} para conferir ou copiar")
    with ThreadPoolExecutor(WORKERS) as pool:
        jobs = {pool.submit(_copy_one, src, dst, p, here[p], there.get(p), verify_only,
                            overwrite_newer or "redo" in manifest.get(p, {})): p for p in todo}
        for n, job in enumerate(as_completed(jobs), 1):
            path = jobs[job]
            try:
                copied, digest, size = job.result()
                manifest[path] = {**here[path], "sha256": digest}
                rep.copied += copied
                rep.same += not copied
                rep.bytes += size
            except Exception as e:       # contado e relatado; a próxima execução tenta de novo
                manifest.pop(path, None)
                if isinstance(e, BadCopy):
                    manifest[path] = {"redo": True}
                rep.errors[path] = f"{type(e).__name__}: {e}"
            if n % SAVE_EVERY == 0:
                if not verify_only:
                    _save(manifest_path, manifest)
                log(f"  {n}/{len(todo)}  {rep.bytes / 1e6:.0f} MB  {len(rep.errors)} erro(s)")
    if not verify_only:
        _save(manifest_path, manifest)
    return rep


def main(argv):
    backends = {"supabase": SupabaseStore, "postgrest": PostgrestStore}
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--from", dest="src", choices=backends, required=True)
    ap.add_argument("--to", dest="dst", choices=backends, required=True)
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--verify-only", action="store_true", help="só compara, baixando os dois lados")
    ap.add_argument("--overwrite-newer", action="store_true", help="substitui mesmo o que é mais novo no destino")
    args = ap.parse_args(argv)
    if args.src == args.dst:
        ap.error("--from e --to precisam ser diferentes")
    rep = sync(backends[args.src](), backends[args.dst](), os.path.expanduser(args.manifest), print,
               args.verify_only, args.overwrite_newer)
    for path, err in sorted(rep.errors.items()):
        print(f"ERRO {path}: {err}", file=sys.stderr)
    for path in rep.only_dst:
        print(f"só no destino: {path}")
    print(f"{rep.listed} listados = {rep.copied} copiados + {rep.same} iguais + {len(rep.errors)} erros; "
          f"{len(rep.only_dst)} só no destino; {rep.bytes / 1e6:.0f} MB")
    return 0 if rep.ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
