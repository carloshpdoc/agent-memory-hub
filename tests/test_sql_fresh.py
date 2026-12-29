"""sql/ aplicado do zero num Postgres vazio (o banco novo da AWS nasce assim).
Precisa de TEST_DATABASE_URL (Postgres com pgvector, ver CI); sem ela, pula."""
import os

import pytest

from pgtools import ROOT, URL, temp_db

pytestmark = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL ausente")


@pytest.fixture
def fresh():
    with temp_db(schema=False) as url:
        yield url


def test_fresh_schema_matches_store(fresh):
    import migrate
    import schema_dump
    from store.schema import TABLE_ORDER
    from store.sqlite import COLUMNS
    conn = migrate.connect(fresh)
    migrate.apply(conn, [os.path.join(ROOT, "server", "roles.sql")])
    migrate.apply(conn)
    first = schema_dump.describe(conn)
    migrate.apply(conn)                       # reaplicar não muda nada
    assert schema_dump.describe(conn) == first
    assert first["columns"]["sessions"]["session_id"].startswith("text")
    assert "UNIQUE" in first["indexes"]["sessions_session_id_key"]
    for table in TABLE_ORDER:
        assert set(COLUMNS[table]) <= set(first["columns"][table]), table
        assert first["rls"][table] is True
    conn.close()


def test_service_role_reads_and_writes_without_policies(fresh):
    import migrate
    conn = migrate.connect(fresh)
    migrate.apply(conn, [os.path.join(ROOT, "server", "roles.sql")])
    migrate.apply(conn)
    cur = conn.cursor()
    cur.execute("set role authenticator")
    cur.execute("set role service_role")
    cur.execute("insert into sessions (tool, machine, content, session_id) values ('t','m','olá','s1')")
    cur.execute("select count(*) from sessions")
    assert cur.fetchone()[0] == 1
    conn.close()
