#!/usr/bin/env python3
"""
agent-memory-hub — consultas de alto nível (recall, recent, facts, session).

Lê pelo store (scripts/store/) e reexporta os nomes de acesso de baixo nível que os
módulos ainda importam daqui. Consumido pelo console (scripts/memory.py), pelo MCP server
(scripts/mcp_server.py) e pelo dashboard. Pure stdlib.

Config (env ou ../.env): SUPABASE_URL, SUPABASE_SECRET_KEY, EMBED_KEY (p/ busca semântica).
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "hooks"))
sys.path.insert(0, HERE)
from recall_session import topic_key  # noqa: E402  (same topic rule as SessionStart recall)
from handoff import build_handoff  # noqa: E402
from store import config as _config, get_store  # noqa: E402  (onde a memória mora: store/)
from store.embedder import EmbedUnavailable, warn_text_only  # noqa: E402

# Nomes que o console, o MCP server e os scripts importam daqui. Todo acesso à memória é uma
# operação do store (scripts/store/); consulta nova vira operação lá, não string aqui.
ENV_PATH, ENV, load_env = _config.ENV_PATH, _config.ENV, _config.load_env
_S = get_store()
URL, KEY, EK = _S.url, _S.key, _S.can_embed   # EK: há busca semântica configurada
embed, best_chunks, match_facts, fact_machines = _S.embed, _S.best_chunks, _S.match_facts, _S.fact_machines


def _line(s, n=300):
    return " ".join((s or "").split())[:n]


# ---- consultas de alto nível (usadas pelo MCP server) ----------------------
OVERFETCH = 3   # candidatos por vaga: sobra pra colapsar prompts repetidos sem perder limit


def collapse_repeats(rows, limit):
    """Mantém a 1a (melhor ranqueada) sessão de cada tema, até `limit`. Um job agendado com
    o mesmo prompt gera dezenas de sessões quase iguais que, sem isso, lotavam o resultado."""
    seen, out = set(), []
    for r in rows:
        tk = topic_key(r)
        if tk and tk in seen:
            continue
        seen.add(tk)
        out.append(r)
        if len(out) >= limit:
            break
    return out


def _best_chunk_by_session(embedding, rows):
    """session pk (`id`) -> trecho que o vetor casou. É o que de fato bateu com a query;
    melhor que o head do `content`, que costuma ser boilerplate (caveat/AGENTS.md) idêntico
    entre sessões. `session_fk` do chunk referencia `sessions.id`."""
    pks = [r.get("id") for r in rows if r.get("id")]
    if not pks:
        return {}
    out = {}
    for c in _S.best_chunks(embedding, pks, per_session=1):
        fk = c.get("session_fk")
        if fk is not None and fk not in out:
            out[fk] = _line(c.get("text"))
    return out


def ranked_sessions(query, project=None, limit=8, embedding=None):
    """Linhas do hybrid_search com o trecho casado (best_chunks) e o summary, repetições
    colapsadas, até `limit`."""
    emb = embedding or embed(query)
    rows = _S.hybrid_search(query, emb, limit * OVERFETCH, project)
    summ = _S.summaries([r["session_id"] for r in rows if r.get("session_id")])
    chunk = _best_chunk_by_session(emb, rows)
    return collapse_repeats(
        [{**r, "summary": summ.get(r.get("session_id")), "chunk": chunk.get(r.get("id"))}
         for r in rows], limit)


def recall(query, project=None, limit=8):
    """Busca híbrida (semântica+keyword se houver embeddings; senão, ou com o servidor fora do ar, full-text). O `text` é o
    trecho que casou com a query (best_chunks); cai para summary e depois head do content."""
    if not query:
        return []
    rows = None
    if EK:
        try:
            rows = ranked_sessions(query, project, limit)
        except EmbedUnavailable as e:
            warn_text_only(e)
    if rows is not None:
        return [{"session_id": r.get("session_id"), "project": r.get("project"),
                 "score": round(r["score"], 3) if r.get("score") is not None else None,
                 "text": r.get("chunk") or _line(r.get("summary")) or _line(r.get("content"))}
                for r in rows]
    rows = _S.fts_sessions(query, project, limit * OVERFETCH)
    return [{"session_id": r.get("session_id"), "project": r.get("project"),
             "text": _line(r.get("summary") or r.get("content"))} for r in collapse_repeats(rows, limit)]


def recent(limit=10):
    rows = _S.recent_sessions(limit)
    return [{"session_id": r.get("session_id"), "project": r.get("project"),
             "tool": r.get("tool"), "started_at": r.get("started_at"),
             "text": _line(r.get("summary"), 200)} for r in rows]


def facts(project=None):
    rows = _S.facts_for_scope(project, 60)
    return [{"kind": r.get("kind"), "scope": r.get("scope") or "global",
             "fact": _line(r.get("fact"), 200)} for r in rows]


def handoff(project=None, exclude_tool=None):
    """Passagem de contexto: onde a última sessão (do projeto, se dado) parou. exclude_tool
    pula a ferramenta de quem pergunta, pra trazer o trabalho feito EM OUTRO lugar."""
    last = _S.last_activity(project, exclude_tool)
    return build_handoff(last) if last else None


def session(session_id):
    return _S.find_session(session_id)
