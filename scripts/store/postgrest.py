"""
agent-memory-hub — backend for a self-hosted Postgres behind PostgREST (server/).

Same schema, same HTTP API and same queries as the Supabase backend; only the URL prefix and
the credentials differ (AMH_API_URL, AMH_API_KEY: a JWT with role=service_role), and the vectors come from the local
llama-server (EMBED_URL) and the raw transcripts go to S3 (S3_*). Pure stdlib.
"""
import json

from . import config
from .embedder import EmbedUnavailable, LocalEmbedder
from .s3 import S3
from .supabase import SupabaseStore


SERVER_BACKUP = "server-backup"   # linha que server/backup-hub.sh grava em ops_status


class PostgrestStore(SupabaseStore):
    name = "postgrest"
    rest_prefix = "/"

    def __init__(self, url=None, key=None):
        url = url if url is not None else config.get("AMH_API_URL")
        super().__init__(url=(url or "").rstrip("/"),
                         key=(key if key is not None else config.get("AMH_API_KEY")) or "", embed_key="")
        embed_url = config.get("EMBED_URL")
        self._embedder = LocalEmbedder(embed_url) if embed_url else None
        self._s3 = S3(config.get("S3_BUCKET"), config.get("S3_REGION"),
                      config.get("S3_ACCESS_KEY"), config.get("S3_SECRET_KEY"))

    # ---- embeddings ------------------------------------------------------------------------
    @property
    def can_embed(self):
        return self._embedder is not None

    def embed_texts(self, texts):
        if self._embedder is None:
            raise EmbedUnavailable("EMBED_URL ausente no .env; rode scripts/install_embed_server.sh")
        return self._embedder.embed_texts(texts)

    def embed(self, text):
        return self.embed_texts([text])[0]

    def embed_pending_sessions(self, limit):
        """Vetor de até `limit` sessões sem embedding (o começo do content, como a Edge Function).
        Devolve {"embedded": n, "scanned": n}."""
        rows = self.rest(f"sessions?embedding=is.null&select=id,content&limit={limit}", timeout=60)
        vecs = self.embed_texts([r["content"] or "" for r in rows])
        for r, v in zip(rows, vecs):
            self.write(f"sessions?id=eq.{r['id']}", {"embedding": json.dumps(v)})
        return {"embedded": len(rows), "scanned": len(rows)}

    # ---- blobs: um bucket S3, com o "bucket" do hub como prefixo -----------------------------
    def put_blob(self, bucket, path, data, content_type="application/gzip", timeout=120):
        self._s3.put(f"{bucket}/{path}", data, content_type, timeout)

    def get_blob(self, bucket, path):
        return self._s3.get(f"{bucket}/{path}")

    def list_blobs(self, bucket):
        return {k[len(bucket) + 1:]: v for k, v in self._s3.list(f"{bucket}/").items()}

    # ---- operação --------------------------------------------------------------------------
    def ops_statuses(self):
        """Só as máquinas: a linha do backup do servidor é lida por server_backup()."""
        return [r for r in super().ops_statuses() if r["machine"] != SERVER_BACKUP]

    def server_backup(self):
        """O último backup do servidor ({updated_at, payload: {ok, bytes, error}}); None se nunca houve."""
        rows = self.rest(f"ops_status?machine=eq.{SERVER_BACKUP}&select=updated_at,payload")
        return rows[0] if rows else None
