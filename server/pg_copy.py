#!/usr/bin/env python3
"""
agent-memory-hub — copy the hub between two Postgres databases, in either direction.

Only the hub tables (store.schema.TABLE_ORDER); the database may be shared with other apps. The
source is read in one repeatable-read, read-only transaction. The destination is replaced in one
transaction that commits only if every row matches (count, keys and a hash per row), so rows
changed or deleted at the source end up equal, and a failure leaves the destination as it was.

--replace refuses a destination with newer sessions or facts than the source (swapped --from/--to)
unless --discard-newer. The server's own backup status row (server-backup) is never copied,
compared or removed.

--from and --to are the NAMES of the variables (env or .env) that hold the URLs, never the URLs.

Usage:
  python3 server/pg_copy.py --from DATABASE_POOLER_URL --to HUB_DATABASE_URL [--replace]
  python3 server/pg_copy.py --from A --to B --verify-only
"""
import argparse
import os
import sys
import tempfile
import time
from dataclasses import dataclass, field

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import migrate  # noqa: E402
from store import config  # noqa: E402
from store.postgrest import SERVER_BACKUP  # noqa: E402
from store.schema import TABLE_ORDER, primary_key  # noqa: E402

SPOOL = 64 << 20
# o estado do backup é de cada servidor: fica fora da cópia e da comparação
ONLY = {"ops_status": f"where machine <> '{SERVER_BACKUP}'"}


class Mismatch(RuntimeError):
    """O destino não ficou igual à origem."""


@dataclass
class TableReport:
    read: int = 0
    written: int = 0
    missing: list = field(default_factory=list)      # chaves só na origem
    extra: list = field(default_factory=list)        # chaves só no destino
    different: list = field(default_factory=list)    # mesma chave, conteúdo diferente

    @property
    def ok(self):
        return self.read == self.written and not (self.missing or self.extra or self.different)


def _open(url, read_only):
    conn = migrate.connect(url, timeout=600)
    cur = conn.cursor()
    cur.execute(f"set transaction isolation level repeatable read {'read only' if read_only else 'read write'}")
    # texto idêntico nos dois lados, para o hash comparar valores e não a configuração do servidor
    for setting in ("statement_timeout = 0", "timezone = 'UTC'", "datestyle = 'ISO, YMD'", "extra_float_digits = 3"):
        cur.execute(f"set {setting}")
    return conn, cur


def _columns(cur, table):
    """Colunas graváveis (as geradas ficam de fora), em ordem alfabética."""
    cur.execute(f"""select attname from pg_attribute where attrelid = 'public.{table}'::regclass
                    and attnum > 0 and not attisdropped and attgenerated = '' order by attname""")
    return [r[0] for r in cur.fetchall()]


def _same_columns(src, dst):
    out = {}
    for t in TABLE_ORDER:
        a, b = _columns(src, t), _columns(dst, t)
        if a != b:
            raise SystemExit(f"ERRO: {t} tem colunas diferentes nos dois bancos: {sorted(set(a) ^ set(b))}")
        out[t] = ", ".join(f'"{c}"' for c in a)
    return out


def _hashes(cur, table, cols):
    """{chave: md5 da linha inteira}."""
    keys = primary_key(table)
    cur.execute(f"select {', '.join(f'{k}::text' for k in keys)}, md5(t::text) from (select {cols} from public.{table} {ONLY.get(table, '')}) t")
    rows = cur.fetchall()
    out = {tuple(r[:-1]): r[-1] for r in rows}
    if len(out) != len(rows):
        raise Mismatch(f"{table}: {len(rows)} linhas para {len(out)} chaves")
    return out


def _compare(a, b):
    return TableReport(read=len(a), written=len(b), missing=sorted(a.keys() - b.keys()), extra=sorted(b.keys() - a.keys()),
                       different=sorted(k for k in a.keys() & b.keys() if a[k] != b[k]))


def verify(src_url, dst_url):
    """{tabela: TableReport}, sem gravar nada."""
    (sc, src), (dc, dst) = _open(src_url, True), _open(dst_url, True)
    try:
        cols = _same_columns(src, dst)
        return {t: _compare(_hashes(src, t, cols[t]), _hashes(dst, t, cols[t])) for t in TABLE_ORDER}
    finally:
        sc.close()
        dc.close()


def _refuse_newer(src, dst):
    """Direção trocada apagaria o lado em uso: o destino não pode ter nada mais recente."""
    for what, q in (("sessões", "select max(ended_at), count(*) from public.sessions"),
                    ("fatos", "select max(created_at), count(*) from public.facts")):
        src.execute(q)
        dst.execute(q)
        (a, na), (b, nb) = src.fetchone(), dst.fetchone()
        if b and (not a or b > a):
            raise SystemExit(f"ERRO: o destino tem {what} mais recentes ({b}, {nb} linhas) que a origem ({a}, {na}); "
                             "confira --from e --to, ou use --discard-newer")


def copy(src_url, dst_url, replace=False, log=lambda *_: None, discard_newer=False):
    """Deixa o destino igual à origem. Levanta Mismatch (e desfaz tudo) se alguma linha diferir."""
    (sc, src), (dc, dst) = _open(src_url, True), _open(dst_url, False)
    try:
        cols = _same_columns(src, dst)
        if not replace:
            for t in TABLE_ORDER:
                dst.execute(f"select exists (select 1 from public.{t} {ONLY.get(t, '')})")
                if dst.fetchone()[0]:
                    raise SystemExit(f"ERRO: o destino já tem dados em {t}; use --replace para substituir")
        elif not discard_newer:
            _refuse_newer(src, dst)
        # sem cascade: uma tabela de fora que dependa destas barra a cópia
        dst.execute("truncate " + ", ".join(f"public.{t}" for t in TABLE_ORDER if t not in ONLY))
        for t, where in ONLY.items():
            dst.execute(f"delete from public.{t} {where}")
        report = {}
        for t in TABLE_ORDER:
            t0 = time.monotonic()
            with tempfile.SpooledTemporaryFile(max_size=SPOOL) as buf:
                src.execute(f"copy (select {cols[t]} from public.{t} {ONLY.get(t, '')}) to stdout", stream=buf)
                buf.seek(0)
                dst.execute(f"copy public.{t} ({cols[t]}) from stdin", stream=buf)
            report[t] = _compare(_hashes(src, t, cols[t]), _hashes(dst, t, cols[t]))
            log(line(t, report[t]) + f"  {time.monotonic() - t0:5.1f}s")
        bad = [t for t, r in report.items() if not r.ok]
        if bad:
            raise Mismatch(f"destino diferente da origem em: {', '.join(bad)}; nada foi gravado")
        dc.commit()
        return report
    except BaseException:
        dc.rollback()
        raise
    finally:
        sc.close()
        dc.close()


def line(table, r):
    return (f"{'ok  ' if r.ok else 'ERRO'} {table:20} {r.read:7} na origem {r.written:7} no destino  "
            f"{len(r.missing)} faltando, {len(r.extra)} a mais, {len(r.different)} diferentes")


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--from", dest="src", required=True, help="nome da variável com a URL de origem")
    ap.add_argument("--to", dest="dst", required=True, help="nome da variável com a URL de destino")
    ap.add_argument("--replace", action="store_true", help="substitui o que houver no destino")
    ap.add_argument("--discard-newer", action="store_true", help="com --replace: aceita perder dados mais novos no destino")
    ap.add_argument("--verify-only", action="store_true", help="só compara")
    args = ap.parse_args(argv)
    src, dst = config.get(args.src), config.get(args.dst)
    if not src or not dst or src == dst:
        print(f"ERRO: {args.src} e {args.dst} precisam existir e ser diferentes", file=sys.stderr)
        return 2
    if args.verify_only:
        report = verify(src, dst)
        print("\n".join(line(t, r) for t, r in report.items()))
        return 0 if all(r.ok for r in report.values()) else 1
    print(f"{args.src} -> {args.dst}")
    try:
        copy(src, dst, args.replace, print, args.discard_newer)
    except Mismatch as e:
        print(f"ERRO: {e}", file=sys.stderr)
        return 1
    print("cópia gravada e conferida")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
