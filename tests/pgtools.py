"""Bancos descartáveis para os testes que precisam de um Postgres de verdade (TEST_DATABASE_URL)."""
import os
import sys
import uuid
from contextlib import contextmanager

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
URL = os.environ.get("TEST_DATABASE_URL")
for d in ("scripts", "server"):
    p = os.path.join(ROOT, d)
    if p not in sys.path:
        sys.path.insert(0, p)


@contextmanager
def temp_db(schema=True):
    """URL de um banco novo (com o schema do hub, se pedido), apagado no fim."""
    import migrate
    name = f"amh_t_{uuid.uuid4().hex[:8]}"
    admin = migrate.connect(URL)
    admin.autocommit = True
    admin.cursor().execute(f"create database {name}")
    url = URL.rsplit("/", 1)[0] + "/" + name
    try:
        if schema:
            conn = migrate.connect(url)
            migrate.apply(conn, [os.path.join(ROOT, "server", "roles.sql")])
            migrate.apply(conn)
            conn.close()
        yield url
    finally:
        admin.cursor().execute(f"drop database {name} with (force)")
        admin.close()
