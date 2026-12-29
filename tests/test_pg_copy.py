"""Cópia do hub entre dois Postgres, nos dois sentidos, com conferência linha a linha."""
import json

import pytest

from pgtools import URL, temp_db

pytestmark = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL ausente")
S1, S2, F1, F2, I1 = (f"00000000-0000-0000-0000-00000000000{i}" for i in range(1, 6))


def _vec(x):
    return json.dumps([x / 3] * 384)


def _run(url, *stmts):
    import migrate
    conn = migrate.connect(url)
    cur = conn.cursor()
    out = None
    for s in stmts:
        cur.execute(s)
        out = cur.fetchall() if cur.description else None
    conn.commit()
    conn.close()
    return out


@pytest.fixture
def pair():
    with temp_db() as a, temp_db() as b:
        _run(a,
             "insert into sessions (id, tool, machine, session_id, content, metadata, embedding, started_at, usage) values "
             f"('{S1}','claude-code','m','s1',E'olá\\t\\\\N\\nlinha \"2\" 100%','{{\"b\":1,\"a\":[1.50,null]}}','{_vec(1)}',"
             "'2026-01-02 03:04:05.678901+00','{\"in\":1}')",
             f"insert into sessions (id, tool, machine, session_id, content) values ('{S2}','codex','m','s2','')",
             f"insert into session_chunks (session_fk, chunk_idx, char_start, char_end, embedding) values ('{S1}',0,0,3,'{_vec(2)}')",
             f"insert into facts (id, fact, kind, embedding, confidence) values ('{F2}','novo','fact','{_vec(3)}',0.7)",
             f"insert into facts (id, fact, kind, superseded_by) values ('{F1}','velho','fact','{F2}')",
             "insert into profile_patterns (pattern, category, evidence) values ('p','c','[]')",
             "insert into ops_status (machine, payload) values ('m','{}')",
             f"insert into config_items (id, kind, name, files, hash, source_machine) values ('{I1}','skill','n','{{}}','h','m')",
             f"insert into config_assignments (item_id, machine, status) values ('{I1}','m','approved')",
             f"insert into skill_promotions (fact_id, status) values ('{F1}','approved')")
        yield a, b


def _clean(report):
    return all(not (r.missing or r.extra or r.different) for r in report.values())


def test_copies_every_table_with_all_types(pair):
    import pg_copy
    from store.schema import TABLE_ORDER
    a, b = pair
    rep = pg_copy.copy(a, b)
    assert list(rep) == list(TABLE_ORDER)
    assert {t: r.read for t, r in rep.items()} == {"sessions": 2, "session_chunks": 1, "facts": 2, "profile_patterns": 1,
                                                   "ops_status": 1, "config_items": 1, "config_assignments": 1,
                                                   "skill_promotions": 1}
    assert _clean(rep) and _clean(pg_copy.verify(a, b))
    q = "select content, embedding::text, content_tsv::text from sessions where session_id='s1'"
    assert _run(a, q) == _run(b, q)


def test_verify_sees_changed_missing_and_extra_rows(pair):
    import pg_copy
    a, b = pair
    pg_copy.copy(a, b)
    _run(b, "update sessions set content='outro' where session_id='s1'", "delete from ops_status",
         "insert into profile_patterns (pattern, category, evidence) values ('q','c','[]')")
    rep = pg_copy.verify(a, b)
    assert len(rep["sessions"].different) == 1
    assert len(rep["ops_status"].missing) == 1
    assert len(rep["profile_patterns"].extra) == 1


def test_reverse_copy_brings_updates_inserts_and_deletes(pair):
    import pg_copy
    a, b = pair
    pg_copy.copy(a, b)
    _run(b, "update sessions set content='cresceu' where session_id='s1'", "delete from sessions where session_id='s2'",
         "insert into ops_status (machine, payload) values ('novo','{}')")
    assert _clean(pg_copy.copy(b, a, replace=True))
    assert [list(r) for r in _run(a, "select session_id, content from sessions")] == [["s1", "cresceu"]]
    assert _run(a, "select count(*) from ops_status")[0][0] == 2


def test_refuses_to_overwrite_without_replace(pair):
    import pg_copy
    a, b = pair
    pg_copy.copy(a, b)
    with pytest.raises(SystemExit, match="--replace"):
        pg_copy.copy(a, b)


def test_mismatch_rolls_back(pair):
    import pg_copy
    a, b = pair
    _run(b, "create function estraga() returns trigger language plpgsql as "
            "$$ begin new.fact := new.fact || '!'; return new; end $$",
         "create trigger t before insert on facts for each row execute function estraga()",
         "insert into ops_status (machine, payload) values ('antigo','{}')")
    with pytest.raises(pg_copy.Mismatch, match="facts"):
        pg_copy.copy(a, b, replace=True)
    assert _run(b, "select machine from ops_status")[0][0] == "antigo"
    assert _run(b, "select count(*) from sessions")[0][0] == 0


def test_other_tables_are_not_touched(pair):
    import pg_copy
    a, b = pair
    _run(b, "create table outro_app (x int)", "insert into outro_app values (1)")
    pg_copy.copy(a, b)
    assert _run(b, "select count(*) from outro_app")[0][0] == 1


def test_different_columns_stop_the_copy(pair):
    import pg_copy
    a, b = pair
    _run(a, "alter table facts add column nova int")
    with pytest.raises(SystemExit, match="nova"):
        pg_copy.copy(a, b)


def test_swapped_direction_is_refused(pair):
    import pg_copy
    a, b = pair
    pg_copy.copy(a, b)
    _run(a, "insert into sessions (tool, machine, session_id, ended_at, content) values ('t','m','s3',now(),'depois')")
    with pytest.raises(SystemExit, match="mais recente"):
        pg_copy.copy(b, a, replace=True)
    assert _run(a, "select count(*) from sessions")[0][0] == 3
    assert _clean(pg_copy.copy(b, a, replace=True, discard_newer=True))
    assert _run(a, "select count(*) from sessions")[0][0] == 2


def test_the_server_backup_row_stays_where_it_is(pair):
    import pg_copy
    a, b = pair
    row = "insert into ops_status (machine, payload) values ('server-backup','{\"ok\": true}')"
    _run(b, row)
    assert _clean(pg_copy.copy(a, b)) and _clean(pg_copy.verify(a, b))        # nem conta como dado no destino
    assert _run(b, "select count(*) from ops_status where machine='server-backup'")[0][0] == 1
    assert _clean(pg_copy.copy(b, a, replace=True))
    assert _run(a, "select count(*) from ops_status where machine='server-backup'")[0][0] == 0
