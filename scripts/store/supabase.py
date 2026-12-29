"""
agent-memory-hub — Supabase backend: PostgREST over HTTP, plus the embed Edge Function.

The only place that talks to Supabase. Modules are moved onto it one at a time (see
store/__init__.py); until then the low-level calls (rest/rest_all/count/rpc/write/embed)
are what memory_client re-exports. Pure stdlib.
"""
import json
import socket
import time
import uuid
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from . import config
from .schema import primary_key


USER_AGENT = "agent-memory-hub"   # o padrão do urllib é barrado por alguns proxies (Cloudflare)


class SupabaseStore:
    name = "supabase"
    rest_prefix = "/rest/v1/"

    def __init__(self, url=None, key=None, embed_key=None):
        self.url = url if url is not None else config.get("SUPABASE_URL")
        self.key = key if key is not None else config.get("SUPABASE_SECRET_KEY")
        self.embed_key = embed_key if embed_key is not None else config.get("EMBED_KEY")
        self.headers = {"apikey": self.key or "", "Authorization": f"Bearer {self.key or ''}",
                        "Content-Type": "application/json", "User-Agent": USER_AGENT}

    @property
    def configured(self):
        return bool(self.url and self.key)

    @property
    def can_embed(self):
        """Há busca semântica configurada (o serviço ainda pode estar fora do ar)."""
        return bool(self.embed_key)

    @property
    def rest_url(self):
        return f"{self.url}{self.rest_prefix}"

    # ---- PostgREST -----------------------------------------------------------------------
    def rest(self, path, timeout=20):
        req = urllib.request.Request(f"{self.rest_url}{path}", headers=self.headers)
        return json.loads(urllib.request.urlopen(req, timeout=timeout).read())

    def rest_all(self, path, page=1000, timeout=20):
        """rest() paginado: o PostgREST corta cada resposta em 1000 linhas (max-rows)."""
        rows, offset = [], 0
        sep = "&" if "?" in path else "?"
        while True:
            chunk = self.rest(f"{path}{sep}limit={page}&offset={offset}", timeout=timeout)
            rows += chunk
            if len(chunk) < page:
                return rows
            offset += page

    def count(self, path):
        """Total exato de linhas via Content-Range, sem baixar as linhas."""
        sep = "&" if "?" in path else "?"
        req = urllib.request.Request(f"{self.rest_url}{path}{sep}limit=1",
                                     headers={**self.headers, "Prefer": "count=exact"})
        with urllib.request.urlopen(req, timeout=20) as r:
            return int(r.headers["Content-Range"].rsplit("/", 1)[1])

    def rpc(self, name, body, timeout=30):
        req = urllib.request.Request(f"{self.rest_url}rpc/{name}",
                                     data=json.dumps(body).encode(), method="POST", headers=self.headers)
        return json.loads(urllib.request.urlopen(req, timeout=timeout).read())

    def parallel(self, calls, timeout=10):
        """Roda consultas independentes em paralelo (cada uma é um round-trip HTTPS de ~300 ms).
        calls: {nome: ("rest", path) | ("rpc", (função, corpo)) | None}. Devolve {nome: resultado};
        uma consulta que falha vira None, sem derrubar as outras."""
        def one(spec):
            kind, arg = spec
            return self.rpc(*arg, timeout=timeout) if kind == "rpc" else self.rest(arg, timeout=timeout)

        jobs = {k: v for k, v in calls.items() if v}
        out = {}
        with ThreadPoolExecutor(max_workers=max(1, len(jobs))) as pool:
            futures = {k: pool.submit(one, v) for k, v in jobs.items()}
            for k, f in futures.items():
                try:
                    out[k] = f.result()
                except Exception:
                    out[k] = None
        return out

    def write(self, path, body, method="PATCH", prefer="return=minimal"):
        data = json.dumps(body).encode() if body is not None else None   # DELETE vai sem corpo
        req = urllib.request.Request(f"{self.rest_url}{path}", data=data,
                                     method=method, headers={**self.headers, "Prefer": prefer})
        urllib.request.urlopen(req, timeout=20).read()

    def upsert(self, table, row, on_conflict, timeout=15):
        """Insere ou mescla pela(s) coluna(s) única(s) de on_conflict; devolve o status HTTP."""
        req = urllib.request.Request(
            f"{self.rest_url}{table}?on_conflict={on_conflict}", data=json.dumps(row).encode("utf-8"),
            method="POST", headers={**self.headers, "Prefer": "resolution=merge-duplicates,return=minimal"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status

    # ---- embeddings (Edge Function gte-small, 384 dims) ------------------------------------
    EMBED_BATCH = 2                          # textos por chamada: o free tier estoura CPU (546) com 4 x 1500 chars
    TRANSIENT = (429, 500, 502, 503, 504, 546)

    def _send(self, url, body, headers, method="POST", timeout=60, raw=None):
        """Uma requisição crua (os testes trocam só isto). raw: bytes enviados como estão."""
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        return urllib.request.urlopen(req, timeout=timeout).read()

    @property
    def _embed_headers(self):
        return {"x-embed-key": self.embed_key or "", "Content-Type": "application/json", "User-Agent": USER_AGENT}

    def embed_texts(self, texts, batch=EMBED_BATCH, max_fails=5):
        """Vetores de vários textos (modo `texts` da função). Corta o lote pela metade no limite
        de CPU (546), espera nos erros transitórios, desiste após max_fails seguidos."""
        out, i, fails = [], 0, 0
        while i < len(texts):
            part = texts[i:i + batch]
            try:
                res = json.loads(self._send(f"{self.url}/functions/v1/embed", {"texts": part}, self._embed_headers))
            except urllib.error.HTTPError as e:
                if e.code == 546 and batch > 1:
                    batch = max(1, batch // 2)
                    continue
                if e.code not in self.TRANSIENT or fails >= max_fails:
                    raise
                fails += 1
                time.sleep(min(2 ** fails, 30))
                continue
            except (urllib.error.URLError, socket.timeout, TimeoutError):
                if fails >= max_fails:
                    raise
                fails += 1
                time.sleep(min(2 ** fails, 30))
                continue
            embs = res.get("embeddings")
            if not isinstance(embs, list) or len(embs) != len(part):
                raise RuntimeError(f"embed function returned {res!r:.200}")
            out += embs
            i += len(part)
            fails = 0
        return out

    def embed_pending_sessions(self, limit):
        """Gera o vetor de até `limit` sessões sem embedding (feito pela própria função, modo
        `limit`). Devolve {"embedded": n, "scanned": n}; HTTPError sobe para quem tenta de novo."""
        return json.loads(self._send(f"{self.url}/functions/v1/embed", {"limit": limit}, self._embed_headers))

    def embed(self, text):
        req = urllib.request.Request(f"{self.url}/functions/v1/embed",
                                     data=json.dumps({"text": text}).encode(), method="POST",
                                     headers={"x-embed-key": self.embed_key or "",
                                              "Content-Type": "application/json"})
        return json.loads(urllib.request.urlopen(req, timeout=20).read())["embedding"]

    # ---- operações de domínio --------------------------------------------------------------
    RECALL_SESSION_FIELDS = "session_id,started_at,ended_at,machine,tool,project,summary"

    def recall_bundle(self, project):
        """O que o recall do SessionStart injeta, numa ida só (consultas em paralelo):
          proj     sessões recentes do projeto (6)         recent   recentes no geral (4)
          facts    fatos válidos do projeto + globais (12)  pending  padrões de perfil propostos (3)
          last     a última ATIVIDADE (ended_at) do projeto: decide se há passagem de contexto
        Só o resumo, nunca o content: sessões longas têm MBs. Chave que falhou vem None."""
        sel = f"select={self.RECALL_SESSION_FIELDS}"
        q = urllib.parse.quote(project) if project else None
        scope = f"or=(scope.eq.{q},scope.is.null)" if project else "scope=is.null"
        return self.parallel({
            "proj": ("rest", f"sessions?project=eq.{q}&order=started_at.desc&limit=6&{sel}") if project else None,
            "recent": ("rest", f"sessions?order=started_at.desc&limit=4&{sel}"),
            "facts": ("rest", f"facts?valid_until=is.null&{scope}&order=created_at.desc&limit=12"
                              "&select=fact,kind,scope,confidence,valid_from,code_check"),
            "pending": ("rest", "profile_patterns?status=eq.proposed&order=confidence.desc&limit=3"
                                "&select=pattern,confidence,evidence"),
            "last": ("rest", f"sessions?project=eq.{q}&order=ended_at.desc.nullslast&limit=1&{sel}")
                    if project else None,
        })

    def handoff_detail(self, session_id):
        """{"content": fim da conversa principal, "metadata": {...}} da sessão (handoff.py)."""
        res = self.parallel({
            "tail": ("rpc", ("session_main_tail", {"p_session_id": session_id})),
            "meta": ("rest", f"sessions?session_id=eq.{urllib.parse.quote(session_id)}&select=metadata"),
        })
        return {"content": res.get("tail") or "",
                "metadata": ((res.get("meta") or [{}])[0] or {}).get("metadata") or {}}

    def session_ids(self):
        """Todos os session_id já gravados (os adaptadores pulam o que já foi importado)."""
        return {r["session_id"] for r in self.rest_all("sessions?select=session_id") if r.get("session_id")}

    def upsert_session(self, row, timeout=25):   # acima do statement_timeout do banco (sql/17): o erro vem de lá
        """Grava a sessão (mesclando pela session_id: a captura regrava a cada turno)."""
        return self.upsert("sessions", row, "session_id", timeout)

    def put_ops_status(self, row, timeout=10):
        """Estado operacional da máquina (uma linha por máquina, painel do dashboard)."""
        return self.upsert("ops_status", row, "machine", timeout)

    # ---- fatos (extract_facts) -------------------------------------------------------------
    RESET_BATCH = 100   # ids por PATCH: um UPDATE só, filtrando o content de centenas de sessões, estoura o statement timeout

    def _ids(self, flt):
        return [r["id"] for r in self.rest_all(f"sessions?select=id&{flt}&order=id")]

    def reset_facts_extraction(self, mode, terms=()):
        """Recoloca sessões na fila de extração. mode 'all': as já extraídas; 'how-to': as cujo
        content contém algum dos termos. Em duas etapas (ids, depois PATCH por lotes de id) pra
        cada instrução caber no statement timeout. Devolve quantas."""
        if mode == "all":
            ids = self._ids("facts_extracted_at=not.is.null")
        else:
            ors = ",".join(f"content.ilike.*{urllib.parse.quote(t)}*" for t in terms)   # "passo a passo" tem espaço
            ids = self._ids(f"or=({ors})")
        for i in range(0, len(ids), self.RESET_BATCH):
            self.write(f"sessions?id=in.({','.join(ids[i:i + self.RESET_BATCH])})", {"facts_extracted_at": None})
        return len(ids)

    def project_keys(self):
        """Toda chave de projeto já vista nas sessões."""
        return {r["project"] for r in self.rest_all("sessions?project=not.is.null&select=project") if r.get("project")}

    def pending_fact_sessions(self, limit, exclude_ids=()):
        """Sessões ainda não extraídas, mais recentes primeiro (id, session_id, project, machine, content)."""
        skip = f"&id=not.in.({','.join(sorted(exclude_ids))})" if exclude_ids else ""
        return self.rest(f"sessions?facts_extracted_at=is.null{skip}&order=started_at.desc&limit={limit}"
                         "&select=id,session_id,project,machine,content", timeout=60)

    def match_facts(self, embedding, count, scope=None):
        """Fatos válidos mais próximos (com similarity), do scope e globais."""
        return self.rpc("match_facts", {"query_embedding": embedding, "match_count": count, "filter_scope": scope})

    def insert_fact(self, fact, kind, scope, source_session_id, machine, embedding):
        """Grava um fato novo; devolve o id (gerado aqui, igual em qualquer backend)."""
        fid = str(uuid.uuid4())
        self.write("facts", {"id": fid, "fact": fact, "kind": kind, "scope": scope,
                             "source_session_id": source_session_id, "machine": machine,
                             "embedding": json.dumps(embedding)}, method="POST")
        return fid

    def fact_machines(self, fact_ids):
        """{id: máquina de origem} dos fatos (match_facts não traz a máquina)."""
        if not fact_ids:
            return {}
        ids = ",".join(f'"{i}"' for i in fact_ids)
        return {r["id"]: r.get("machine") for r in self.rest(f"facts?select=id,machine&id=in.({ids})")}

    def invalidate_fact(self, fact_id, when, superseded_by=None):
        """Fato deixa de valer a partir de `when` (não apaga); superseded_by aponta o substituto."""
        body = {"valid_until": when, **({"superseded_by": superseded_by} if superseded_by else {})}
        self.write(f"facts?id=eq.{fact_id}", body)

    def supersede_fact(self, old_id, new_id, when):
        self.invalidate_fact(old_id, when, superseded_by=new_id)

    def find_fact_dupes(self, min_sim):
        """Pares de fatos válidos parecidos no mesmo scope (a_id, b_id, a_fact, b_fact, scope, similarity)."""
        return self.rpc("find_fact_dupes", {"min_sim": min_sim}, timeout=120)

    def stale_fact_candidates(self, kinds, older_than, limit):
        """Fatos válidos dos tipos perecíveis com valid_from antes de older_than (ISO), mais velhos primeiro."""
        return self.rest(f"facts?valid_until=is.null&kind=in.({','.join(kinds)})"
                         f"&valid_from=lt.{urllib.parse.quote(older_than)}&order=valid_from.asc&limit={limit}"
                         "&select=id,fact,kind,scope,valid_from")

    def valid_facts(self, limit=500):
        """Fatos válidos (fact, scope), por scope com os globais por último."""
        return self.rest(f"facts?select=fact,scope&valid_until=is.null&order=scope.nullslast&limit={limit}")

    def facts_created_since(self, since, limit=100):
        return self.rest(f"facts?select=fact,scope,created_at&created_at=gte.{urllib.parse.quote(since)}"
                         f"&valid_until=is.null&order=created_at.desc&limit={limit}")

    def sessions_since(self, since, limit=500):
        return self.rest(f"sessions?select=project,summary,started_at,tool,machine"
                         f"&started_at=gte.{urllib.parse.quote(since)}&order=started_at.desc&limit={limit}")

    # ---- perfil (synthesize_profile, enforce_rules, apply_profile_rules) ---------------------
    def profile_patterns(self, statuses, require_rule=False, limit=200):
        """Padrões com status em `statuses`, mais confiantes primeiro (todas as colunas usadas)."""
        rule = "&proposed_rule=not.is.null" if require_rule else ""
        return self.rest(f"profile_patterns?select=id,pattern,category,evidence,confidence,status,proposed_rule"
                         f"&status=in.({','.join(statuses)}){rule}&order=confidence.desc&limit={limit}")

    def delete_proposed_patterns(self):
        """Apaga os padrões ainda não revisados (a síntese é idempotente: reinsere a lista nova)."""
        self.write("profile_patterns?status=eq.proposed", None, method="DELETE")

    def insert_pattern(self, pattern, category, evidence, confidence, proposed_rule):
        self.write("profile_patterns", {"pattern": pattern, "category": category, "evidence": evidence,
                                        "confidence": confidence, "proposed_rule": proposed_rule}, method="POST")

    def mark_facts_extracted(self, session_pk, when):
        self.write(f"sessions?id=eq.{session_pk}", {"facts_extracted_at": when})

    # ---- chunks (embed_pending) ------------------------------------------------------------
    @property
    def _write_headers(self):
        return {**self.headers, "Prefer": "return=minimal"}

    def pending_chunk_sessions(self, limit):
        """Sessões cujo content mudou desde o último chunking: [{id, content, content_len}]."""
        return json.loads(self._send(f"{self.rest_url}rpc/sessions_pending_chunks", {"max_rows": limit},
                                     {**self.headers, "Prefer": "return=representation"}))

    def replace_chunks(self, session_pk, chunks, content_len):
        """Troca os chunks da sessão e registra o tamanho coberto. chunks: [(idx, start, end, vetor)].
        Apagar-e-inserir não é atômico, mas chunked_len vai por último: uma falha no meio deixa a
        sessão pendente, e a próxima rodada refaz."""
        self._send(f"{self.rest_url}session_chunks?session_fk=eq.{session_pk}", None,
                   self._write_headers, method="DELETE")
        if chunks:
            self._send(f"{self.rest_url}session_chunks", [
                {"session_fk": session_pk, "chunk_idx": i, "char_start": a, "char_end": b,
                 "embedding": json.dumps(e)} for i, a, b, e in chunks], self._write_headers)
        self._send(f"{self.rest_url}sessions?id=eq.{session_pk}", {"chunked_len": content_len},
                   self._write_headers, method="PATCH")

    # ---- busca -----------------------------------------------------------------------------
    def hybrid_search(self, query, embedding, count, project=None):
        """Sessões por relevância (full-text + vetor por chunk, fusão RRF), com o começo do content
        (2000 chars) e score/fts_rank/vec_rank. Mesma ordem do hybrid_search de sql/09."""
        return self.rpc("hybrid_search_head", {"query_text": query, "query_embedding": embedding,
                                               "match_count": count, "filter_project": project})

    def best_chunks(self, embedding, session_pks, per_session=2):
        """Os trechos de cada sessão mais próximos do vetor: [{session_fk, chunk_idx, text, dist}]."""
        return self.rpc("best_chunks", {"query_embedding": embedding, "p_ids": list(session_pks),
                                        "per_session": per_session})

    # ---- sync de configuração (config_sync, dashboard) -------------------------------------
    CONFIG_ITEM_FIELDS = "id,kind,name,hash,files,source_machine,updated_at,retired_at"

    def config_items(self, kinds=None, name_prefix=None):
        """Itens dos tipos dados (skill, hook, permission, mcp, guard; None = todos), com todas
        as colunas, por tipo e nome."""
        flt = f"&kind=in.({','.join(kinds)})" if kinds else ""
        flt += f"&name=like.{urllib.parse.quote(name_prefix)}*" if name_prefix else ""
        return self.rest_all(f"config_items?select={self.CONFIG_ITEM_FIELDS}{flt}&order=kind,name")

    def config_item(self, item_id):
        rows = self.rest(f"config_items?select={self.CONFIG_ITEM_FIELDS}&id=eq.{item_id}")
        return rows[0] if rows else None

    def all_assignments(self):
        """Todas as aprovações (item_id, machine, status, installed_hash, decided_at, note)."""
        return self.rest_all("config_assignments?select=item_id,machine,status,installed_hash,decided_at,note")

    def set_assignments(self, item_ids, target, **fields):
        """A mesma decisão para vários itens num alvo (aprovação em lote no dashboard)."""
        self.write("config_assignments?on_conflict=item_id,machine",
                   [{"item_id": i, "machine": target, **fields} for i in item_ids], method="POST",
                   prefer="resolution=merge-duplicates,return=minimal")

    def procedure_promotions(self):
        """{fact_id: status} das decisões de promoção a skill (sem linha = 'pending')."""
        return {r["fact_id"]: r["status"]
                for r in self.rest_all("skill_promotions?select=fact_id,status")}

    def set_promotions(self, fact_ids, status, decided_at=None):
        """Mesma decisão para vários procedures (aprovação em lote no dashboard)."""
        self.write("skill_promotions?on_conflict=fact_id",
                   [{"fact_id": f, "status": status, "decided_at": decided_at} for f in fact_ids],
                   method="POST", prefer="resolution=merge-duplicates,return=minimal")

    def assignments(self, target):
        """{item_id: {status, installed_hash, decided_at}} das aprovações de um alvo (host[:perfil])."""
        rows = self.rest_all("config_assignments?select=item_id,status,installed_hash,decided_at"
                             f"&machine=eq.{urllib.parse.quote(target)}")
        return {r["item_id"]: r for r in rows}

    def create_config_item(self, fields):
        """Novo item; devolve o id (gerado aqui, igual em qualquer backend)."""
        item_id = str(uuid.uuid4())
        self.write("config_items", {"id": item_id, **fields}, method="POST")
        return item_id

    def update_config_item(self, item_id, fields):
        self.write(f"config_items?id=eq.{item_id}", fields)

    def rejected_config_items(self, target, kinds):
        """[{id, kind, name}] dos itens rejeitados para um alvo — sem files (leve: vai no início de
        cada sessão lançada pelo amh)."""
        q = urllib.parse.quote(target, safe="")
        ids = [r["item_id"] for r in self.rest_all(
            f"config_assignments?select=item_id&machine=eq.{q}&status=eq.rejected")]
        out = []
        for i in range(0, len(ids), 100):
            out += self.rest(f"config_items?select=id,kind,name&kind=in.({','.join(kinds)})"
                             f"&id=in.({','.join(ids[i:i + 100])})")
        return out

    def update_config_item_if(self, item_id, expect_hash, fields):
        """Atualiza só se o hash ainda é o esperado (concorrência otimista). Devolve quantas linhas
        mudaram: 0 = alguém salvou antes."""
        path = f"config_items?id=eq.{item_id}&hash=eq.{urllib.parse.quote(expect_hash or '', safe='')}"
        req = urllib.request.Request(f"{self.rest_url}{path}", data=json.dumps(fields).encode(), method="PATCH",
                                     headers={**self.headers, "Prefer": "return=representation"})
        return len(json.loads(urllib.request.urlopen(req, timeout=20).read() or b"[]"))

    def set_assignment(self, item_id, target, **fields):
        """Cria ou mescla a aprovação/instalação de um item para um alvo."""
        self.write("config_assignments?on_conflict=item_id,machine",
                   {"item_id": item_id, "machine": target, **fields}, method="POST",
                   prefer="resolution=merge-duplicates,return=minimal")

    def reset_other_approvals(self, item_id, target, note):
        """O item mudou na origem: quem tinha aprovado (exceto o próprio alvo) volta a pendente."""
        self.write(f"config_assignments?item_id=eq.{item_id}&status=eq.approved"
                   f"&machine=neq.{urllib.parse.quote(target)}",
                   {"status": "pending", "decided_at": None, "note": note})

    # ---- genéricas (backup, migrações, backfills) ------------------------------------------
    def table_rows(self, table, fields="*", page=1000):
        """Todas as linhas de uma tabela, na ordem da chave (backup, migrações em lote, cópia entre
        backends). Linhas grandes (sessions com content): página menor, para cada resposta caber
        no tempo limite."""
        order = ",".join(primary_key(table))
        return self.rest_all(f"{table}?select={fields}&order={order}", page=page, timeout=120)

    def update_rows(self, table, ids, fields, batch=100):
        """Os mesmos campos em várias linhas, por lotes de id."""
        ids = list(ids)
        for i in range(0, len(ids), batch):
            self.write(f"{table}?id=in.({','.join(ids[i:i + batch])})", fields)

    def sessions_without_summary(self):
        return self.rest_all("sessions?summary=is.null&select=id,content")

    def update_session(self, session_pk, fields):
        self.write(f"sessions?id=eq.{session_pk}", fields)

    # ---- blobs (arquivo bruto de transcripts) -----------------------------------------------
    def put_blob(self, bucket, path, data, content_type="application/gzip", timeout=120):
        """Grava (ou substitui) um objeto no Storage privado do Supabase."""
        self._send(f"{self.url}/storage/v1/object/{bucket}/{urllib.parse.quote(path)}", None,
                   {**self.headers, "Content-Type": content_type, "x-upsert": "true"}, timeout=timeout,
                   raw=data)

    def get_blob(self, bucket, path):
        return self._send(f"{self.url}/storage/v1/object/{bucket}/{urllib.parse.quote(path)}", None, self.headers,
                          method="GET", timeout=120)

    def list_blobs(self, bucket, prefix="", page=1000):
        """{caminho: {"size", "updated"}} de tudo no bucket (a API lista uma pasta por vez)."""
        out, offset = {}, 0
        while True:
            rows = json.loads(self._send(f"{self.url}/storage/v1/object/list/{bucket}", {
                "prefix": prefix, "limit": page, "offset": offset, "sortBy": {"column": "name", "order": "asc"}},
                self.headers))
            for r in rows:
                if r.get("id") is None:          # pasta
                    out.update(self.list_blobs(bucket, f"{prefix}{r['name']}/", page))
                else:
                    out[prefix + r["name"]] = {"size": r["metadata"]["size"], "updated": r["updated_at"]}
            if not rows:             # página curta não é fim: o servidor pode ter um limite menor
                return out
            offset += len(rows)

    # ---- leituras de sessões e fatos (console, MCP, dashboard) -----------------------------
    def summaries(self, session_ids):
        """{session_id: summary}."""
        if not session_ids:
            return {}
        ids = ",".join(f'"{i}"' for i in session_ids)
        rows = self.rest(f"sessions?select=session_id,summary&session_id=in.({urllib.parse.quote(ids)})")
        return {r["session_id"]: r.get("summary") for r in rows}

    def fts_sessions(self, query, project=None, limit=8):
        """Busca só por texto (sem embeddings): session_id, project, machine, summary, content."""
        flt = f"&project=eq.{urllib.parse.quote(project)}" if project else ""
        return self.rest(f"sessions?select=session_id,project,machine,summary,content"
                         f"&content_tsv=wfts(simple).{urllib.parse.quote(query)}{flt}&limit={limit}")

    def recent_sessions(self, limit=10):
        """Mais recentes primeiro: session_id, started_at, machine, tool, project, summary."""
        return self.rest(f"sessions?select=session_id,started_at,machine,tool,project,summary"
                         f"&order=started_at.desc&limit={limit}")

    def facts_for_scope(self, project=None, limit=60):
        """Fatos válidos do projeto + globais (fact, kind, scope), por scope e tipo."""
        flt = f"&or=(scope.eq.{urllib.parse.quote(project)},scope.is.null)" if project else ""
        return self.rest(f"facts?select=fact,kind,scope&valid_until=is.null{flt}"
                         f"&order=scope.nullslast,kind&limit={limit}")

    def last_activity(self, project=None, exclude_tool=None, cwd=None, branch=None):
        """A sessão com a atividade mais recente (ended_at), com content e metadata; ou None.
        cwd filtra pela pasta da sessão: worktrees do mesmo repo dividem o project."""
        flt = f"&project=eq.{urllib.parse.quote(project)}" if project else ""
        flt += f"&metadata->>cwd=eq.{urllib.parse.quote(cwd, safe='')}" if cwd else ""
        flt += f"&metadata->git->>branch=eq.{urllib.parse.quote(branch, safe='')}" if branch else ""
        flt += f"&tool=neq.{urllib.parse.quote(exclude_tool)}" if exclude_tool else ""
        rows = self.rest(f"sessions?select=session_id,tool,machine,project,started_at,ended_at,summary,"
                         f"content,metadata{flt}&order=ended_at.desc.nullslast&limit=1")
        return rows[0] if rows else None

    def find_session(self, id_prefix):
        """A sessão cujo session_id começa com o prefixo (session_id, project, tool, machine,
        started_at, content); ou None."""
        rows = self.rest(f"sessions?select=session_id,project,tool,machine,started_at,content"
                         f"&session_id=like.{urllib.parse.quote(id_prefix)}*&limit=1")
        return rows[0] if rows else None

    # ---- console (mem) ---------------------------------------------------------------------
    def stats(self):
        """{"by_tool": {ferramenta: n sessões}, "facts": n fatos válidos}."""
        by_tool = {}
        for r in self.rest_all("sessions?select=tool"):
            by_tool[r.get("tool") or "?"] = by_tool.get(r.get("tool") or "?", 0) + 1
        return {"by_tool": by_tool, "facts": len(self.rest_all("facts?select=id&valid_until=is.null"))}

    def sessions_active_between(self, since, until=None, limit=300):
        """Sessões com última atividade (ended_at) em [since, until), mais antigas primeiro."""
        flt = f"ended_at=gte.{urllib.parse.quote(since)}"
        flt += f"&ended_at=lt.{urllib.parse.quote(until)}" if until else ""
        return self.rest(f"sessions?select=session_id,ended_at,project,tool,summary&{flt}"
                         f"&order=ended_at.asc&limit={limit}")

    def procedure_facts(self):
        """Fatos válidos do tipo procedure (id, fact, scope, source_session_id, valid_from), recentes primeiro."""
        return self.rest_all("facts?select=id,fact,scope,source_session_id,valid_from"
                             "&kind=eq.procedure&valid_until=is.null&order=valid_from.desc")

    def valid_fact_details(self):
        """Fatos válidos com proveniência (id, fact, kind, scope, confidence, valid_from,
        source_session_id), mais recentes primeiro."""
        return self.rest_all("facts?select=id,fact,kind,scope,confidence,valid_from,source_session_id"
                             "&valid_until=is.null&order=valid_from.desc")

    def pattern_ids(self):
        return [r["id"] for r in self.rest_all("profile_patterns?select=id")]

    def update_pattern(self, pattern_id, fields):
        self.write(f"profile_patterns?id=eq.{pattern_id}", fields)

    def session_ids_with_subagents(self):
        """session_ids cujo content tem o bloco de subagente anexado pela captura."""
        return {r["session_id"] for r in self.rest_all(
            "sessions?select=session_id&content=like.*" + urllib.parse.quote("--- subagent ") + "*")
            if r.get("session_id")}

    def pending_embed_count(self):
        """Sessões ainda sem vetor."""
        return self.count("sessions?embedding=is.null&select=id")

    def pending_fact_count(self):
        return self.count("sessions?facts_extracted_at=is.null&select=id")

    # ---- dashboard -------------------------------------------------------------------------
    def session_activity(self):
        """Uma linha leve por sessão (machine, tool, started_at, facts_extracted_at)."""
        return self.rest_all("sessions?select=machine,tool,started_at,facts_extracted_at")

    def ops_statuses(self):
        """Estado operacional por máquina (machine, updated_at, payload)."""
        return self.rest("ops_status?select=machine,updated_at,payload&order=machine")

    def valid_fact_count(self):
        return self.count("facts?select=id&valid_until=is.null")

    def pattern_count(self, status):
        return self.count(f"profile_patterns?select=id&status=eq.{status}")

    def list_sessions(self, query=None, project=None, machine=None, limit=50):
        """Mais recentes primeiro, com filtros opcionais (texto livre, projeto, máquina)."""
        path = (f"sessions?select=session_id,project,machine,tool,started_at,summary,facts_extracted_at"
                f"&order=started_at.desc&limit={limit}")
        if query:
            path += f"&content_tsv=wfts(simple).{urllib.parse.quote(query)}"
        if project:
            path += f"&project=eq.{urllib.parse.quote(project)}"
        if machine:
            path += f"&machine=eq.{urllib.parse.quote(machine)}"
        return self.rest(path)

    def session_detail(self, session_id):
        rows = self.rest("sessions?select=session_id,project,machine,tool,started_at,ended_at,"
                         f"summary,content,facts_extracted_at&session_id=eq.{urllib.parse.quote(session_id)}")
        return rows[0] if rows else None

    def facts_from_session(self, session_id):
        return self.rest(f"facts?select=id,fact,kind,confidence,valid_until"
                         f"&source_session_id=eq.{urllib.parse.quote(session_id)}")

    def all_patterns(self):
        return self.rest("profile_patterns?select=id,pattern,category,evidence,confidence,status,"
                         "proposed_rule,created_at,reviewed_at&order=status,confidence.desc")

    # ---- evals, custo, verificação, backfill de uso ----------------------------------------
    def summarized_sessions(self, project=None, limit=None):
        """Sessões com resumo (session_id, project, machine, summary). Com limit: as mais recentes;
        sem: o corpus inteiro, sem ordem (quem amostra ordena)."""
        flt = f"&project=eq.{urllib.parse.quote(project)}" if project else ""
        sel = "sessions?select=session_id,project,machine,summary&summary=not.is.null"
        if limit:
            return self.rest(f"{sel}&order=started_at.desc&limit={limit}{flt}")
        return self.rest_all(f"{sel}{flt}")

    def session_tail(self, session_id, chars=20000):
        """O fim da conversa principal (sem os blocos de subagente anexados)."""
        return self.rpc("session_main_tail", {"p_session_id": session_id, "p_chars": chars})

    def sessions_with_usage(self, since, project=None):
        """Sessões iniciadas desde `since`, com usage e o branch do git (amh cost)."""
        flt = f"&project=eq.{urllib.parse.quote(project)}" if project else ""
        return self.rest_all("sessions?select=session_id,project,tool,started_at,summary,usage,"
                             f"branch:metadata->git->>branch&started_at=gte.{urllib.parse.quote(since)}{flt}")

    def sessions_missing_usage(self, tools):
        """{session_id: tool} das sessões dessas ferramentas ainda sem usage."""
        rows = self.rest_all(f"sessions?select=session_id,tool&usage=is.null&tool=in.({','.join(tools)})")
        return {r["session_id"]: r["tool"] for r in rows}

    def sessions_without_git(self, tool):
        """Sessões da ferramenta sem metadata.git (session_id, metadata)."""
        return self.rest_all(f"sessions?select=session_id,metadata&tool=eq.{tool}&metadata->git=is.null")

    def update_session_by_id(self, session_id, fields):
        self.write(f"sessions?session_id=eq.{urllib.parse.quote(session_id)}", fields)

    def facts_for_code_check(self):
        """Fatos válidos (id, fact, scope, code_check) para conferir contra o código."""
        return self.rest_all("facts?select=id,fact,scope,code_check&valid_until=is.null")

    def set_fact_code_check(self, fact_id, check):
        self.write(f"facts?id=eq.{fact_id}", {"code_check": check})
