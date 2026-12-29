"""
agent-memory-hub — backend for a self-hosted Postgres behind PostgREST (server/).

Same schema, same HTTP API and same queries as the Supabase backend; only the URL prefix and
the credentials differ (AMH_API_URL, AMH_API_KEY: a JWT with role=service_role), and the vectors come from the local
llama-server (EMBED_URL). Pure stdlib.
"""
import json

from . import config
from .embedder import EmbedUnavailable, LocalEmbedder
from .supabase import SupabaseStore


class PostgrestStore(SupabaseStore):
    name = "postgrest"
    rest_prefix = "/"

    def __init__(self, url=None, key=None):
        url = url if url is not None else config.get("AMH_API_URL")
        super().__init__(url=(url or "").rstrip("/"),
                         key=(key if key is not None else config.get("AMH_API_KEY")) or "", embed_key="")
        embed_url = config.get("EMBED_URL")
        self._embedder = LocalEmbedder(embed_url) if embed_url else None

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
