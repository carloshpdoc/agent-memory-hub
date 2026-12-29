#!/usr/bin/env python3
"""
agent-memory-hub — descreve o schema do hub num Postgres, para comparar dois bancos.

Só as tabelas do hub (store.schema.TABLE_ORDER) e as funções que sql/*.sql define: o banco pode
ser dividido com outros apps. Só lê.

Uso: python3 server/schema_dump.py --a VAR_A --b VAR_B   (nomes de variáveis com as URLs)
"""
import argparse
import glob
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import migrate  # noqa: E402
from store import config  # noqa: E402
from store.schema import TABLE_ORDER  # noqa: E402

FUNCTION_RE = re.compile(r"create or replace function public\.(\w+)", re.I)


def hub_functions():
    out = set()
    for path in glob.glob(os.path.join(ROOT, "sql", "*.sql")):
        with open(path) as f:
            out |= set(FUNCTION_RE.findall(f.read()))
    return sorted(out)


def describe(conn):
    """{columns, constraints, indexes, functions, rls} das tabelas e funções do hub."""
    tables = ",".join(f"'{t}'" for t in TABLE_ORDER)
    funcs = ",".join(f"'{f}'" for f in hub_functions())
    cur = conn.cursor()

    def q(sql):
        cur.execute(sql)
        return cur.fetchall()

    columns = {t: {} for t in TABLE_ORDER}
    for t, c, typ, notnull, default in q(f"""
            select c.relname, a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull,
                   coalesce(pg_get_expr(d.adbin, d.adrelid), '')
            from pg_attribute a join pg_class c on c.oid = a.attrelid
            left join pg_attrdef d on d.adrelid = a.attrelid and d.adnum = a.attnum
            where c.relnamespace = 'public'::regnamespace and c.relname in ({tables})
              and a.attnum > 0 and not a.attisdropped"""):
        columns[t][c] = f"{typ} {'not null' if notnull else 'null'} {default}".strip()
    return {
        "columns": columns,
        "constraints": {n: d for n, d in q(f"""
            select k.conname, pg_get_constraintdef(k.oid) from pg_constraint k join pg_class c on c.oid = k.conrelid
            where c.relnamespace = 'public'::regnamespace and c.relname in ({tables}) and k.contype <> 'n'""")},
        "indexes": {n: d for n, d in q(f"""
            select indexname, indexdef from pg_indexes where schemaname = 'public' and tablename in ({tables})""")},
        "functions": {n: re.sub(r"\s+", " ", d) for n, d in q(f"""
            select p.proname || '(' || pg_get_function_identity_arguments(p.oid) || ')', pg_get_functiondef(p.oid)
            from pg_proc p where p.pronamespace = 'public'::regnamespace and p.proname in ({funcs})""")},
        "rls": {n: r for n, r in q(f"""
            select relname, relrowsecurity from pg_class
            where relnamespace = 'public'::regnamespace and relname in ({tables})""")},
    }


def diff(a, b, path=""):
    """Linhas `caminho: a | b` de tudo que difere."""
    if isinstance(a, dict) and isinstance(b, dict):
        out = []
        for k in sorted(set(a) | set(b)):
            out += diff(a.get(k), b.get(k), f"{path}/{k}")
        return out
    return [] if a == b else [f"{path}:\n    A {a}\n    B {b}"]


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--a", required=True, help="nome da variável com a URL do banco A")
    ap.add_argument("--b", required=True, help="nome da variável com a URL do banco B")
    args = ap.parse_args(argv)
    found = []
    for name in (args.a, args.b):
        conn = migrate.connect(config.get(name))
        found.append(describe(conn))
        conn.close()
    lines = diff(*found)
    print("\n".join(lines) or "schemas iguais")
    return 1 if lines else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
