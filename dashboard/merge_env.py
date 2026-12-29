#!/usr/bin/env python3
"""Junta o .env do servidor com as variáveis de backend do deploy: as antigas saem (inclusive as do
backend anterior), o resto (DASHBOARD_TOKEN) fica. Imprime o resultado. Uso: merge_env.py ATUAL NOVO"""
import sys

BACKEND = ("AMH_BACKEND=", "MEM_BACKEND=", "AMH_API_", "SUPABASE_")


def merge(old, new):
    return "".join(line + "\n" for line in
                   [ln for ln in old.splitlines() if ln and not ln.startswith(BACKEND)] + new.split())


if __name__ == "__main__":
    with open(sys.argv[1]) as a, open(sys.argv[2]) as b:
        sys.stdout.write(merge(a.read(), b.read()))
