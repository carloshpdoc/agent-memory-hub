#!/usr/bin/env python3
"""Grava CHAVE="valor" num .env, com o valor vindo da entrada (nunca de argumento) e sem mostrá-lo.
Uso: ... | env_set.py ARQUIVO CHAVE"""
import os
import re
import sys


def main(path, key):
    value = sys.stdin.read().strip()
    if not value or re.search(r'["\n\r]', value) or not re.fullmatch(r"[A-Z][A-Z0-9_]*", key):
        raise SystemExit(f"ERRO: valor vazio ou inválido para {key}; nada foi gravado")
    lines = []
    if os.path.exists(path):
        with open(path) as f:
            lines = f.read().splitlines()
    new, done = f'{key}="{value}"', False
    for i, ln in enumerate(lines):
        if ln.startswith(f"{key}="):
            lines[i], done = new, True
    if not done:
        lines.append(new)
    tmp = path + ".tmp"
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(tmp, path)
    print(f"{key} gravada em {path}")


if __name__ == "__main__":
    main(*sys.argv[1:3])
