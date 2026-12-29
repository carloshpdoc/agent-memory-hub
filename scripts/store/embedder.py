"""
agent-memory-hub — embeddings from a local llama-server running gte-small (EMBED_URL).

Same model and same cuts as the Supabase Edge Function (2000 chars, then 512 tokens, mean
pooling, normalized), so its vectors are interchangeable with the ones already stored.
Installed by scripts/install_embed_server.sh. Pure stdlib.
"""
import http.client
import json
import sys
import urllib.request

MAX_CHARS = 2000
MAX_TOKENS = 512
DIM = 384
BATCH = 16


class EmbedUnavailable(RuntimeError):
    """O servidor de embeddings não respondeu (ou respondeu algo que não serve)."""


def warn_text_only(error):
    print(f"aviso: busca só por texto ({error})", file=sys.stderr)


class LocalEmbedder:
    def __init__(self, url, timeout=60):
        self.url, self.timeout = url.rstrip("/"), timeout

    def _post(self, path, body):
        req = urllib.request.Request(self.url + path, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            return json.loads(urllib.request.urlopen(req, timeout=self.timeout).read())
        except (OSError, ValueError, http.client.HTTPException) as e:
            raise EmbedUnavailable(f"servidor de embeddings fora do ar em {self.url}: {e}; "
                                   "rode scripts/install_embed_server.sh") from e

    def _tokens(self, text):
        tokens = self._post("/tokenize", {"content": text[:MAX_CHARS], "add_special": True}).get("tokens")
        if tokens is None:
            raise EmbedUnavailable(f"{self.url}/tokenize não devolveu tokens (servidor errado?)")
        return tokens if len(tokens) <= MAX_TOKENS else tokens[:MAX_TOKENS - 1] + tokens[-1:]

    def embed_texts(self, texts):
        out = []
        for i in range(0, len(texts), BATCH):
            part = [self._tokens(t) for t in texts[i:i + BATCH]]
            data = sorted(self._post("/v1/embeddings", {"input": part}).get("data") or [], key=lambda d: d["index"])
            vecs = [d["embedding"] for d in data]
            if len(vecs) != len(part) or any(len(v) != DIM for v in vecs):
                raise EmbedUnavailable(f"{self.url} devolveu {len(vecs)} vetor(es) de {sorted({len(v) for v in vecs})} "
                                       f"dimensões; esperado {len(part)} de {DIM} (modelo errado?)")
            out += vecs
        return out

    def embed(self, text):
        return self.embed_texts([text])[0]
