#!/usr/bin/env python3
"""Lê o segredo do PostgREST na entrada e imprime o token do hub (JWT HS256, role=service_role)."""
import base64
import hashlib
import hmac
import json
import sys


def b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def mint(secret):
    if len(secret) < 32:
        raise SystemExit("ERRO: segredo JWT com menos de 32 caracteres")
    parts = [b64(json.dumps(p, separators=(",", ":")).encode())
             for p in ({"alg": "HS256", "typ": "JWT"}, {"role": "service_role"})]
    body = ".".join(parts)
    return f"{body}.{b64(hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest())}"


if __name__ == "__main__":
    print(mint(sys.stdin.read().strip()))
